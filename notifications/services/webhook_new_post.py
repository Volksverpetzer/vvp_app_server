import html
import json
import logging
import os
import time
from urllib.parse import urlparse

import requests
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils.crypto import constant_time_compare
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from django_q.tasks import (  # type: ignore[reportMissingTypeStubs]
    async_task,
    queue_size,
)

from notifications.helper import PUSH_BATCH_SIZE
from notifications.models import NotificationDevice

logger = logging.getLogger(__name__)

DEFAULT_SITE = "volksverpetzer.de"

# Waits before retrying to queue a batch. Short, because WordPress waits for the
# webhook during publishing.
SCHEDULE_RETRY_DELAYS_SECONDS = (1, 3)

# WordPress sites that may fire the new-post webhook. The source site is
# derived from the post permalink's domain (see _resolve_site). Each site has
# its own WP REST base (used to re-fetch the authoritative post) and the app
# name shown in the notification title.
SITES = {
    "volksverpetzer.de": {
        "wp_base": "https://volksverpetzer.de",
        "app_name": "Volksverpetzer",
    },
    "pruefpunkt.org": {
        "wp_base": "https://www.pruefpunkt.org",
        "app_name": "Prüfpunkt",
    },
    "mimikama.org": {
        "wp_base": "https://www.mimikama.org",
        "app_name": "Mimikama",
    },
}


# Android shows push images from the FCM payload when the app is closed or in
# the background, and silently drops them above roughly 1 MB. The full-size
# featured image is routinely 1.3-1.7 MB, so prefer a resized variant.
PUSH_IMAGE_SIZES = ("medium_large", "large")


def _resized_featured_image(post: dict) -> str | None:
    """Return a push-friendly resized featured image URL, or None.

    Reads the featured media embedded in the post response (`_embed`), so no
    extra request is needed; callers fall back to the post's og:image.
    """
    embedded = post.get("_embedded")
    media_list = (
        embedded.get("wp:featuredmedia") if isinstance(embedded, dict) else None
    )
    media = media_list[0] if isinstance(media_list, list) and media_list else None
    details = media.get("media_details") if isinstance(media, dict) else None
    sizes = details.get("sizes") if isinstance(details, dict) else None
    if not isinstance(sizes, dict):
        return None
    for name in PUSH_IMAGE_SIZES:
        size = sizes.get(name)
        url = size.get("source_url") if isinstance(size, dict) else None
        if isinstance(url, str) and url:
            return url
    return None


def _resolve_site(permalink: str) -> str:
    """Map a post permalink's domain to a configured site key.

    Falls back to DEFAULT_SITE when the permalink is missing or its domain is
    not configured, preserving single-site behavior.
    """
    host = (urlparse(permalink).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host if host in SITES else DEFAULT_SITE


@csrf_exempt
@require_http_methods(["POST"])
def webhook_new_post(request: HttpRequest):
    """Send new notification.

    Args:
        request (django request): django POST request from wordpress webhook plugin

    Returns:
        JsonResponse (200): notification batches scheduled successfully
        HttpResponse (403): missing or invalid Bearer token
        JsonResponse (400): invalid JSON body or missing fields (post.post_name)
        HttpResponse (405): non-POST request (enforced by @require_http_methods)
        HttpResponse (503): upstream WordPress API error or post not found
    """
    auth_header = request.META.get("HTTP_AUTHORIZATION", "")
    parts = auth_header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return HttpResponse(status=403)
    token = parts[1].strip()
    bearer = os.environ.get("NOTIFICATION_BEARER")
    if not bearer or not constant_time_compare(token, bearer):
        return HttpResponse(status=403)

    try:
        data = json.loads(request.body)
    except ValueError as exc:
        logger.error("Invalid JSON payload: %s", exc)
        return JsonResponse({"error": "invalid JSON"}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({"error": "payload must be a JSON object"}, status=400)
    post_data = data.get("post")
    post_name = post_data.get("post_name") if isinstance(post_data, dict) else None
    if not isinstance(post_name, str) or not post_name.strip():
        return JsonResponse({"error": "missing post.post_name"}, status=400)
    slug = post_name.strip()
    permalink = data.get("post_permalink")
    site = _resolve_site(permalink if isinstance(permalink, str) else "")
    cfg = SITES[site]
    wpUrl = cfg["wp_base"]
    appName = cfg["app_name"]
    try:
        response = requests.get(
            wpUrl + "/wp-json/wp/v2/posts/",
            params={"slug": slug, "_embed": "wp:featuredmedia"},
            headers={"User-Agent": "VVP APP Server"},
            timeout=10,
        )
        response.raise_for_status()
        posts = response.json()
    except requests.exceptions.RequestException as exc:
        logger.error("WordPress API request failed: %s", exc)
        return HttpResponse(status=503, content="Upstream error")
    except ValueError as exc:
        logger.error("WordPress API returned non-JSON response: %s", exc)
        return HttpResponse(status=503, content="Upstream error")
    if not isinstance(posts, list) or len(posts) == 0:
        return HttpResponse(status=503, content="Post does not exist")
    post = posts[0]
    if not isinstance(post, dict):
        return HttpResponse(status=503, content="Upstream error")
    yoast = post.get("yoast_head_json")
    yoast = yoast if isinstance(yoast, dict) else {}
    og = yoast.get("og_image") or []
    image_url = (
        og[0].get("url")
        if isinstance(og, list) and og and isinstance(og[0], dict)
        else None
    )
    image_url = image_url if isinstance(image_url, str) else None
    image_url = _resized_featured_image(post) or image_url
    title_field = post.get("title")
    title = html.unescape(
        title_field.get("rendered", "") if isinstance(title_field, dict) else ""
    )
    logger.info(
        "webhook_new_post: slug=%s site=%s post_date=%s post_modified=%s "
        "featured_media=%s image_url=%s",
        slug,
        site,
        post.get("date"),
        post.get("modified"),
        post.get("featured_media"),
        image_url,
    )

    qs = NotificationDevice.objects.order_by("id")

    taxonomies = data.get("taxonomies")
    category_raw = taxonomies.get("category") if isinstance(taxonomies, dict) else None
    categories = category_raw if isinstance(category_raw, dict) else {}
    # Mimikama has a single article switch and no fact-check label, so its
    # posts are never treated as fact-checks (audience, channel and heading).
    isFactCheck = "faktencheck" in categories and site != "mimikama.org"
    # Audience: pruefpunkt posts go to devices opting into pruefpunkt; for
    # volksverpetzer keep the existing fact-check vs. new-post split. The title
    # label (Faktencheck/Beitrag) follows the category for both sites.
    if site == "pruefpunkt.org":
        qs = qs.filter(notification_new_pruefpunkt=True)
        channel_id = "new_pruefpunkt"
    elif isFactCheck:
        qs = qs.filter(notification_new_fact_check=True)
        channel_id = "new_fact_check"
    else:
        qs = qs.filter(notification_new_post=True)
        channel_id = "new_post"
    logger.debug("Queue size: %s", queue_size())
    # Load the list once. Reading it page by page would skip devices when the
    # worker deletes unregistered ones in between and the pages shift.
    all_devices = list(qs)
    link_raw = post.get("link")
    extra = {"url": link_raw.replace("\\/", "/") if isinstance(link_raw, str) else ""}
    image = image_url.replace("\\/", "/") if image_url else None
    for start in range(0, len(all_devices), PUSH_BATCH_SIZE):
        _schedule_batch(
            all_devices[start : start + PUSH_BATCH_SIZE],
            appName + (" | Faktencheck" if isFactCheck else " | Beitrag"),
            title,
            extra=extra,
            image=image,
            channel_id=channel_id,
        )

    return JsonResponse({"status": "ok"})


def _schedule_batch(devices: list[NotificationDevice], *args, **kwargs) -> None:
    """Queue one batch, retrying a short database problem."""
    for delay in (*SCHEDULE_RETRY_DELAYS_SECONDS, None):
        try:
            logger.info("scheduling notification batch")
            async_task(
                "notifications.helper.send_push_message_delayed",
                devices,
                *args,
                group="notifications",
                **kwargs,
            )
            return
        except Exception:
            if delay is None:
                logger.exception(
                    "Could not schedule a batch: %d device(s) will not get this push",
                    len(devices),
                )
                return
            logger.warning(
                "Scheduling a batch failed, retrying in %d s", delay, exc_info=True
            )
        time.sleep(delay)
