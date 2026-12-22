import io
import logging
import os
import threading
import time
from datetime import datetime
from datetime import timezone as dt_timezone
from email.utils import parsedate_to_datetime
from typing import Optional

import requests
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from django_ratelimit.decorators import ratelimit  # type: ignore[reportMissingTypeStubs]

from vvp_app_server.cache_utils import cache_get, cache_set

# geopandas, pandas, matplotlib and shapely are imported inside map() only:
# this module is loaded by the URLconf in every process (Gunicorn and the
# qcluster worker), and those libraries add a lot of resident memory for a
# single, hourly-cached endpoint.

logger = logging.getLogger(__name__)

# Matplotlib isn't thread-safe (not even the Figure API) and Gunicorn serves
# requests on several threads, so map renders are serialized per process.
_MAP_RENDER_LOCK = threading.Lock()

# Cache TTLs: default short and fallback long
SHORT_CACHE_TTL = 60 * 5  # 5 minutes
LONG_CACHE_TTL = 60 * 60 * 24  # 1 day

# Plausible allows 600 Stats API calls per hour, so counts are served from the
# cache for this long before asking again. They are stored for much longer
# (STALE_CACHE_TTL) to have a value to serve while Plausible refuses.
FAVS_FRESH_FOR = 60 * 60  # 1 hour
STATS_FRESH_FOR = 60 * 30  # 30 minutes, more for older posts
STATS_NEW_POST_FRESH_FOR = 60 * 5  # 5 minutes, while counts still grow fast
STATS_NEW_POST_AGE = 60 * 60 * 24  # 1 day
STATS_MAX_FRESH_FOR = 60 * 60 * 24  # 1 day
REGIONS_FRESH_FOR = 60 * 60  # 1 hour, like the map
STALE_CACHE_TTL = 60 * 60 * 24 * 7  # 7 days

DEFAULT_SITE = "volksverpetzer.de"

PLAUSIBLE_QUERY_URL = "https://plausible.io/api/v2/query"
# After Plausible refuses or fails, calls pause for this long (or for its
# Retry-After, capped) so every app request doesn't wait on a broken upstream:
# cached counts are served meanwhile, uncached ones fail fast.
PLAUSIBLE_COOLDOWN = 60
PLAUSIBLE_MAX_COOLDOWN = 60 * 60
_plausible_blocked_until = 0.0
_plausible_lock = threading.Lock()


class PlausibleUnavailable(Exception):
    """Plausible failed or is cooling down; already logged by _plausible_query."""


def reset_plausible_cooldown() -> None:
    global _plausible_blocked_until
    with _plausible_lock:
        _plausible_blocked_until = 0.0


def _retry_after_seconds(retry_after: Optional[str]) -> Optional[float]:
    """Retry-After as seconds: delta-seconds or an HTTP-date, else None."""
    if not retry_after:
        return None
    try:
        return float(retry_after)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(retry_after)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt_timezone.utc)
    return when.timestamp() - time.time()


def _start_plausible_cooldown(retry_after: Optional[str]) -> float:
    global _plausible_blocked_until
    seconds = _retry_after_seconds(retry_after)
    if seconds is None:
        seconds = float(PLAUSIBLE_COOLDOWN)
    seconds = min(max(seconds, PLAUSIBLE_COOLDOWN), PLAUSIBLE_MAX_COOLDOWN)
    with _plausible_lock:
        _plausible_blocked_until = max(
            _plausible_blocked_until, time.monotonic() + seconds
        )
    return seconds


def _plausible_query(payload: dict) -> dict:
    """POST a Stats API v2 query and return the decoded JSON.

    Raises PlausibleUnavailable on any failure. Failures that aren't about this
    one query (quota or rate limit, auth, 5xx, network) start a cooldown during
    which calls fail at once instead of reaching Plausible.
    """
    if time.monotonic() < _plausible_blocked_until:
        raise PlausibleUnavailable("cooling down")
    headers = {"Authorization": f"Bearer {os.environ.get('PLAUSIBLE_TOKEN', '')}"}
    try:
        resp = requests.post(
            PLAUSIBLE_QUERY_URL, json=payload, headers=headers, timeout=10
        )
    except requests.RequestException as e:
        seconds = _start_plausible_cooldown(None)
        logger.warning("Plausible request failed (%s); pausing %.0f s", e, seconds)
        raise PlausibleUnavailable(str(e)) from e
    if resp.status_code != 200:
        body = (resp.text or "")[:200]
        if resp.status_code in (400, 404, 422):
            # Something about this query; other queries may still work.
            logger.warning("Plausible returned %s: %s", resp.status_code, body)
        else:
            seconds = _start_plausible_cooldown(resp.headers.get("Retry-After"))
            logger.warning(
                "Plausible returned %s: %s; pausing %.0f s",
                resp.status_code,
                body,
                seconds,
            )
        raise PlausibleUnavailable(f"status {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as e:  # requests' JSONDecodeError is a ValueError
        seconds = _start_plausible_cooldown(None)
        logger.warning(
            "Plausible returned invalid JSON: %s; pausing %.0f s",
            (resp.text or "")[:200],
            seconds,
        )
        raise PlausibleUnavailable("invalid JSON") from e
    return data


def _log_failure(view: str, error: Exception) -> None:
    # Plausible failures are logged once, by _plausible_query.
    if not isinstance(error, PlausibleUnavailable):
        logger.exception("Error in %s: %s", view, error)


# Event names that count as a page view. Plausible's own "pageview" (website,
# and the app from the release that renamed its event) plus the custom
# "pageviews" event older app versions send. Plausible's "pageviews" metric
# only counts "pageview" events, so /stats/ counts "events" filtered to both
# names instead -- otherwise every app read before the rename is missing.
PAGEVIEW_EVENTS = ["pageview", "pageviews"]

SITES = {
    "volksverpetzer.de": {"wp_base": "https://volksverpetzer.de"},
    "pruefpunkt.org": {"wp_base": "https://www.pruefpunkt.org"},
}


def _resolve_site(request: HttpRequest) -> tuple[str, JsonResponse | None]:
    site = request.GET.get("site", DEFAULT_SITE)
    if site not in SITES:
        return "", JsonResponse({"error": "invalid site"}, status=400)
    return site, None


def _fetched_at(entry: Optional[dict]) -> Optional[datetime]:
    """Read fetched_at from a cache entry as a timezone-aware datetime.

    Cache entries written before timezone.now() replaced datetime.now()
    (see #16) may still be sitting in the persistent cache with a naive
    fetched_at, which would raise TypeError when compared to timezone.now().
    """
    if not entry:
        return None
    ts = entry.get("fetched_at")
    if ts is not None and timezone.is_naive(ts):
        ts = timezone.make_aware(ts, timezone.get_current_timezone())
    return ts


def _count_cache_key(kind: str, site: str, path: str) -> str:
    """Cache key of a page's count.

    Built from the resolved site, not the query string: the app sends
    `?site=volksverpetzer.de` and the website sends nothing, and both should
    share one entry instead of asking Plausible twice.
    """
    return f"analytics:{kind}:{site}:{path}"


def _is_fresh(entry: Optional[dict], fresh_for: float) -> bool:
    """Whether a cache entry is recent enough to skip asking Plausible."""
    fetched_at = _fetched_at(entry)
    if fetched_at is None:
        return False
    return (timezone.now() - fetched_at).total_seconds() < fresh_for


# Population data for German states
REGION_MAPPING = {
    "NW": {"name": "Nordrh.-Westf.", "population": 17933000},
    "BY": {"name": "Bayern", "population": 13124000},
    "BW": {"name": "Baden-Württ.", "population": 11263000},
    "BE": {"name": "Berlin", "population": 3669500},
    "HE": {"name": "Hessen", "population": 6293000},
    "NI": {"name": "Niedersachsen", "population": 7993600},
    "HH": {"name": "Hamburg", "population": 1845200},
    "SN": {"name": "Sachsen", "population": 4077900},
    "RP": {"name": "Rheinl.-Pfalz", "population": 4093900},
    "SH": {"name": "Schlesw.-Holst.", "population": 2911000},
    "BB": {"name": "Brandenburg", "population": 2534000},
    "TH": {"name": "Thüringen", "population": 2100000},
    "ST": {"name": "Sachsen-Anh.", "population": 2173000},
    "MV": {"name": "Meckl.-Vorp.", "population": 1607000},
    "HB": {"name": "Bremen", "population": 680000},
    "SL": {"name": "Saarland", "population": 982000},
}

# What the region map and ranking count, chosen by the app's toggle via
# `?metric=`. Both count events in Germany over the last 7 days, per 100,000
# inhabitants. "views" is the default, so older app versions keep the same map.
REGION_METRICS = {
    "views": PAGEVIEW_EVENTS,
    "shares": ["Share"],
}
DEFAULT_REGION_METRIC = "views"


def _resolve_region_metric(request: HttpRequest) -> tuple[str, HttpResponse | None]:
    metric = request.GET.get("metric", DEFAULT_REGION_METRIC)
    if metric not in REGION_METRICS:
        return "", JsonResponse({"error": "invalid metric"}, status=400)
    return metric, None


def _fetch_region_counts(metric: str) -> dict[str, float]:
    """Events per 100,000 inhabitants for every state, keyed by "BE", "HH", ...

    Counts "events" filtered by name rather than the "pageviews" metric, so
    views also include the custom "pageviews" event older app versions send.
    States without any event get 0, so they still show on the map and in the
    ranking; Plausible's row for an unknown region is dropped.
    """
    payload = {
        "site_id": "volksverpetzer.de",
        "metrics": ["events"],
        "date_range": "7d",
        "dimensions": ["visit:region"],
        "filters": [
            ["is", "visit:country", ["DE"]],
            ["is", "event:name", REGION_METRICS[metric]],
        ],
    }
    counts = {key: 0 for key in REGION_MAPPING}
    for r in _plausible_query(payload).get("results", []):
        parts = str(r["dimensions"][0] or "").split("-")
        key = parts[1] if len(parts) > 1 else parts[0]
        if key in counts:
            counts[key] = r["metrics"][0]
    return {
        key: count / (REGION_MAPPING[key]["population"] / 10**5)
        for key, count in counts.items()
    }


@require_http_methods(["GET"])
def shares(request: HttpRequest, path: Optional[str] = None) -> HttpResponse:
    # Ensure path is properly handled
    if path == "":
        path = None

    site, err = _resolve_site(request)
    if err:
        return err
    cache_key = _count_cache_key("shares", site, path or "")
    entry = cache_get(cache_key)
    cached_data = entry.get("data") if entry else None
    # serve cache if fresh
    if _is_fresh(entry, SHORT_CACHE_TTL):
        return JsonResponse(cached_data)
    # live fetch
    payload = {
        "site_id": site,
        "metrics": ["events"],
        "date_range": "all" if path else "7d",
        "filters": [["is", "event:name", ["Share"]]],
    }
    if path:
        clean_path = path.lstrip("/")
        payload["filters"].append(["is", "event:page", ["/" + clean_path]])
    try:
        data = _plausible_query(payload).get("results", [])
        result = {"events": data[0]["metrics"][0] if data else 0}
        cache_set(
            cache_key, {"data": result, "fetched_at": timezone.now()}, STALE_CACHE_TTL
        )
        return JsonResponse(result)
    except Exception as e:
        _log_failure("shares", e)
        if cached_data is not None:
            return JsonResponse(cached_data)
        return HttpResponse(status=502)


@require_http_methods(["GET"])
def links(request: HttpRequest, remaining: str) -> HttpResponse:
    site, err = _resolve_site(request)
    if err:
        return err
    cache_key = "analytics:links:" + request.get_full_path()
    entry = cache_get(cache_key)
    cached_data = entry.get("data") if entry else None
    fetched_at = _fetched_at(entry)
    # serve cache if fresh
    if fetched_at and (timezone.now() - fetched_at).total_seconds() < SHORT_CACHE_TTL:
        return JsonResponse(cached_data)
    # live fetch
    page = f"/{remaining}/"
    try:
        # Plausible v2 breakdown by outbound URL
        payload = {
            "site_id": site,
            "metrics": ["events"],
            "dimensions": ["event:props:url"],
            "date_range": "all",
            "filters": [
                ["is", "event:page", [page]],
                ["is", "event:name", ["Outbound Link: Click"]],
            ],
        }
        raw = _plausible_query(payload).get("results", [])
        links = [
            {
                "visitors": item.get("metrics")[0],
                "url": item.get("dimensions")[0],
            }
            for item in raw
            if int(item.get("metrics")[0]) > 2
        ]
        result = {"links": links}
        cache_set(
            cache_key,
            {"data": result, "fetched_at": timezone.now()},
            SHORT_CACHE_TTL,
        )
        return JsonResponse(result)
    except Exception as e:
        _log_failure("links", e)
        if cached_data is not None:
            cache_set(
                cache_key,
                {"data": cached_data, "fetched_at": fetched_at},
                LONG_CACHE_TTL,
            )
            return JsonResponse(cached_data)
        return HttpResponse(status=502)


@require_http_methods(["GET"])
@ratelimit(key="ip", rate="5/m", method=["GET"], block=True)
@ratelimit(key="ip", rate="30/h", method=["GET"], block=True)
def map(request: HttpRequest):
    metric, err = _resolve_region_metric(request)
    if err:
        return err
    # One key per metric, not the query string: other parameters (the app's
    # `week` cache buster, spurious ones) would otherwise create separate
    # cache entries and defeat the DoS mitigation entirely.
    cache_key = f"analytics:map:{metric}"
    entry = cache_get(cache_key)

    if entry:
        return HttpResponse(entry["data"], content_type="image/png")

    # Counts first: while Plausible is paused this fails at once, without
    # downloading the GeoJSON or loading the heavy libraries below.
    try:
        normalized = _fetch_region_counts(metric)
    except Exception as e:
        _log_failure("map", e)
        return HttpResponse(status=502)

    import geopandas as gpd
    import matplotlib.colors as mcolors
    import pandas as pd
    from matplotlib.figure import Figure
    from shapely import LineString, MultiLineString

    url = "https://raw.githubusercontent.com/isellsoap/deutschlandGeoJSON/refs/heads/main/2_bundeslaender/4_niedrig.geo.json"

    try:
        geo_resp = requests.get(url, timeout=15)
        geo_resp.raise_for_status()
        germany = gpd.read_file(io.BytesIO(geo_resp.content))
        processed_data = [
            {"region": key, "normalized": value} for key, value in normalized.items()
        ]

        data = pd.DataFrame(processed_data)
        germany["id"] = germany["id"].astype(str).str.split("-").str[1]
        germany = germany.merge(data, left_on="id", right_on="region", how="left")

        # Quartiles of the per-capita values. Ranked first, so ties (several
        # states with 0 shares) still give four groups of equal size instead
        # of fewer groups whose colors no longer match the app's legend.
        germany["quartile"] = pd.qcut(
            germany["normalized"].rank(method="first"),
            4,
            labels=False,
            duplicates="drop",
        )

        # Highest quartile first. Must match `regionMapColors` in
        # @volksverpetzer/design-tokens (vvp_design_system
        # packages/tokens/tokens/region-map.json) and the app's legend.
        colors = ["#DB2685", "#EE8FBE", "#3893C0", "#1B7194"]
        colors.reverse()
        cmap = mcolors.ListedColormap(colors)
        # Only the drawing is serialized: the upstream fetches above run
        # concurrently, so a slow upstream can't hold the lock.
        with _MAP_RENDER_LOCK:
            # Another thread may have rendered it while this one waited.
            entry = cache_get(cache_key)
            if entry:
                return HttpResponse(entry["data"], content_type="image/png")
            # Figure directly, not pyplot: pyplot keeps global current-figure state.
            fig = Figure(figsize=(10, 10))
            ax = fig.subplots()
            ax.set_facecolor("black")
            fig.set_facecolor("#1b7194")
            ax.axis("off")
            boundary = germany.union_all().buffer(0.03).simplify(0.03).boundary
            if isinstance(boundary, LineString):
                lines = [boundary]
            elif isinstance(boundary, MultiLineString):
                lines = list(boundary.geoms)
            else:
                lines = []
            lines.sort(key=lambda line: line.length, reverse=True)
            for line in lines[:1]:
                ax.plot(*line.xy, color="white", linewidth=18, zorder=2)
            germany.plot(
                column="quartile",
                cmap=cmap,
                linewidth=0.5,
                ax=ax,
                edgecolor="white",
                zorder=3,
            )
            img_io = io.BytesIO()
            fig.savefig(
                img_io,
                format="png",
                bbox_inches="tight",
                pad_inches=0,
                facecolor=fig.get_facecolor(),
            )
            img_io.seek(0)
            img_data = img_io.getvalue()
            # Inside the lock, so a waiting thread's re-check finds it.
            cache_set(cache_key, {"data": img_data}, 60 * 60)  # 1 hour

        return HttpResponse(img_data, content_type="image/png")
    except Exception as e:
        _log_failure("map", e)
        return HttpResponse(status=502)


@require_http_methods(["GET"])
def script(request: HttpRequest, extension: str = "js") -> HttpResponse:
    """Proxy /js/script.js, caching plausible.io script"""
    resp = requests.get(
        f"https://plausible.io/js/plausible.{extension}",
        timeout=10,
    )
    response = HttpResponse(
        resp.content,
        content_type=resp.headers.get("Content-Type", "application/javascript"),
    )
    response["Cache-Control"] = "public, s-maxage=600000"
    return response


def get_post_age(page: str, site: str = DEFAULT_SITE) -> Optional[float]:
    """Seconds since the post was published, or None if WordPress can't tell."""
    if site not in SITES:
        logger.error("get_post_age called with unknown site: %s", site)
        return None
    try:
        slug = page.strip("/").split("/")[-1]
        wp_base = SITES[site]["wp_base"]
        wpresp = requests.get(
            f"{wp_base}/wp-json/wp/v2/posts?slug={slug}",
            headers={"User-Agent": "vvp_app_server"},
            timeout=10,
        )
        # Check if response is valid before attempting to parse JSON
        if wpresp.status_code != 200:
            logger.warning(
                f"WordPress API returned status code {wpresp.status_code} "
                f"for slug {slug}"
            )
            return None

        # Check if response content is not empty
        if not wpresp.text.strip():
            logger.warning(f"WordPress API returned empty response for slug {slug}")
            return None

        # Now try to parse JSON with proper error handling
        try:
            wpdata = wpresp.json()
            if wpdata and isinstance(wpdata, list) and len(wpdata) > 0:
                date = wpdata[0]["date_gmt"]
                # WordPress' date_gmt is naive ISO 8601 in UTC.
                published = datetime.fromisoformat(date)
                if published.tzinfo is None:
                    published = published.replace(tzinfo=dt_timezone.utc)
                return time.time() - published.timestamp()
            else:
                logger.warning(
                    f"WordPress API returned empty data array for slug {slug}"
                )
        except requests.exceptions.JSONDecodeError as json_err:
            logger.error(
                f"JSON decode error for response: {wpresp.text[:100]}... (truncated)"
            )
            raise json_err
    except Exception as e:
        logger.exception("Error in get_post_age: %s", e)
    return None


def _stats_fresh_for(post_age: Optional[float]) -> float:
    """How long a view count is served from the cache, by the post's age."""
    if post_age is None:
        return STATS_FRESH_FOR
    if post_age < STATS_NEW_POST_AGE:
        return STATS_NEW_POST_FRESH_FOR
    return min(STATS_FRESH_FOR + post_age / 50, STATS_MAX_FRESH_FOR)


@require_http_methods(["GET"])
def stats(request: HttpRequest, remaining: str) -> JsonResponse | HttpResponse:
    """Endpoint /stats/<category>/<slug>/, refreshed less often for older posts"""
    site, err = _resolve_site(request)
    if err:
        return err
    page = f"/{remaining}/"
    cache_key = _count_cache_key("stats", site, page)
    entry = cache_get(cache_key)
    cached = entry.get("data") if entry else None
    if entry and _is_fresh(entry, entry.get("fresh_for", STATS_FRESH_FOR)):
        return JsonResponse(cached)
    payload = {
        "site_id": site,
        "metrics": ["events"],
        "date_range": "all",
        "filters": [
            ["is", "event:page", [page]],
            ["is", "event:name", PAGEVIEW_EVENTS],
        ],
    }
    try:
        results = _plausible_query(payload).get("results", [])
        pageviews = results[0]["metrics"][0] if results else 0
        result = {"pageviews": pageviews}
        # Only after Plausible answered: it's a WordPress request, and the
        # freshness is all it's needed for.
        fresh_for = _stats_fresh_for(get_post_age(page, site))
        cache_set(
            cache_key,
            {"data": result, "fetched_at": timezone.now(), "fresh_for": fresh_for},
            STALE_CACHE_TTL,
        )
        return JsonResponse(result)
    except Exception as e:
        _log_failure("stats", e)
        if cached is not None:
            return JsonResponse(cached)
        return HttpResponse(status=502)


@require_http_methods(["GET"])
def faves(request: HttpRequest, remaining: str) -> JsonResponse | HttpResponse:
    """Endpoint /favs/<category>/<slug>/ for Fav events"""
    site, err = _resolve_site(request)
    if err:
        return err
    page = f"/{remaining}/"
    cache_key = _count_cache_key("faves", site, page)
    entry = cache_get(cache_key)
    cached = entry.get("data") if entry else None
    if _is_fresh(entry, FAVS_FRESH_FOR):
        return JsonResponse(cached)
    payload = {
        "site_id": site,
        "metrics": ["events"],
        "date_range": "all",
        "filters": [["is", "event:name", ["favorite"]], ["is", "event:page", [page]]],
    }
    try:
        results = _plausible_query(payload).get("results", [])
        events = results[0]["metrics"][0] if results else 0
        result = {"events": events}
        cache_set(
            cache_key, {"data": result, "fetched_at": timezone.now()}, STALE_CACHE_TTL
        )
        return JsonResponse(result)
    except Exception as e:
        _log_failure("faves", e)
        if cached is not None:
            return JsonResponse(cached)
        return HttpResponse(status=502)


def _regions_response(csv: str) -> HttpResponse:
    response = HttpResponse(csv, content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="region-stats.csv"'
    return response


@require_http_methods(["GET"])
def regions(request: HttpRequest) -> JsonResponse | HttpResponse:
    """Endpoint /proxy/regions returning CSV"""
    metric, err = _resolve_region_metric(request)
    if err:
        return err
    # One key per metric, like /map, so spurious parameters can't add entries.
    cache_key = f"analytics:regions:{metric}"
    entry = cache_get(cache_key)
    cached = entry.get("data") if entry else None
    if cached is not None and _is_fresh(entry, REGIONS_FRESH_FOR):
        return _regions_response(cached)
    try:
        result = convert_to_csv(_fetch_region_counts(metric))
        cache_set(
            cache_key, {"data": result, "fetched_at": timezone.now()}, STALE_CACHE_TTL
        )
        return _regions_response(result)
    except Exception as e:
        _log_failure("regions", e)
        if cached is not None:
            return _regions_response(cached)
        return HttpResponse(status=502)


def convert_to_csv(normalized: dict[str, float]) -> str:
    # The value column keeps its old name, "pageviews", so older app versions
    # can still read it; it holds whichever metric was asked for.
    headers = ["region", "name", "pageviews"]
    rows = [
        f"DE.{key},{REGION_MAPPING[key]['name']},{value}"
        for key, value in normalized.items()
    ]
    return "\n".join([",".join(headers)] + rows)
