import os
import re
from html import unescape
from datetime import timezone as datetime_timezone
from email.utils import parsedate_to_datetime

import defusedxml.ElementTree as ElementTree
import requests
from defusedxml.common import DefusedXmlException
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.html import strip_tags

from vvp_app_server.cache_utils import cache_response

DEFAULT_FEED_URL = "https://volksverpetzer.podigee.io/feed/mp3"


def get_feed_url() -> str:
    """The podcast RSS feed URL, overridable via the PODCAST_FEED_URL env var
    (e.g. for the Mimikama deployment or a feed move).

    .strip() so a stray-whitespace env value falls back to the default rather
    than being fetched as a malformed URL.
    """
    return os.environ.get("PODCAST_FEED_URL", "").strip() or DEFAULT_FEED_URL


ITUNES_NS = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}"

# Podigee keeps single line breaks in the show notes as raw newlines inside a
# paragraph (e.g. one per link in the outro), which HTML would collapse into
# one line. Each such newline becomes a <br>, so a blank line stays a blank
# line. Newlines right after a closing block tag or right before a block tag
# only separate blocks and are kept exactly as they are.
_BLOCK_TAGS = r"(?:p|div|ul|ol|li|h[1-6]|blockquote|pre|table|tr|td|th|br|hr)"
_NEWLINES = re.compile(
    rf"(?P<before></{_BLOCK_TAGS}>|<{_BLOCK_TAGS}[^>]*>)?"
    r"(?P<breaks>[ \t]*(?:\r?\n[ \t]*)+)"
    rf"(?P<after></?{_BLOCK_TAGS}\b)?",
    re.IGNORECASE,
)


def _newlines_to_br(match: re.Match) -> str:
    if match.group("before") or match.group("after"):
        return match.group(0)
    return "<br>" * match.group("breaks").count("\n")


def _content_html(raw: str | None) -> str | None:
    """The full show notes (content:encoded) as HTML, or None if missing.

    <description> only holds Podigee's plain-text intro; the sources and
    links are only in content:encoded.
    """
    html = (raw or "").strip()
    if not html:
        return None
    return _NEWLINES.sub(_newlines_to_br, html)


# What marks a <description> as HTML rather than plain text: a closing tag
# (</p>, </a> ...) or a <br>, from a known tag list. An opening tag with
# attributes doesn't count, because plain text such as "a<b und c>d" reads
# exactly like one (<b> with the attributes "und" and "c"). Real show notes
# always close their paragraphs and links, so they are still recognized.
_TAGS = r"(?:p|br|a|strong|b|em|i|u|ul|ol|li|div|span|h[1-6]|blockquote)"
_HTML_TAG = re.compile(rf"</{_TAGS}\s*>|<br\s*/?>", re.IGNORECASE)
_LINE_BREAK = re.compile(r"<br\b[^>]*>", re.IGNORECASE)
_BLOCK_END = re.compile(r"</(?:p|div|li|h[1-6]|blockquote)>", re.IGNORECASE)
_BLANK_LINES = re.compile(r"\n[ \t]*\n(?:[ \t]*\n)+")


def _html_to_text(html: str) -> str:
    """Plain text for the feed card: <br> becomes a line break, a closing
    block tag a blank line, the other tags are dropped and entities decoded.
    """
    text = _LINE_BREAK.sub("\n", html)
    text = _BLOCK_END.sub("\n\n", text)
    text = unescape(strip_tags(text))
    return _BLANK_LINES.sub("\n\n", text).strip()


def _description_and_content(item) -> tuple[str, str | None]:
    """The plain-text intro and the HTML show notes of a feed item.

    Podigee has a plain-text <description> and the show notes in
    content:encoded. Spotify for Creators (anchor.fm, the Mimikama feed) has
    no content:encoded and puts the show notes as HTML into <description>;
    then that HTML is the show notes and its text the intro.
    """
    description = (item.findtext("description") or "").strip()
    content_html = _content_html(item.findtext(f"{CONTENT_NS}encoded"))
    if content_html is None and _HTML_TAG.search(description):
        return _html_to_text(description), _content_html(description)
    return description, content_html


def _parse_duration(raw: str | None) -> int | None:
    """Parse an itunes:duration value (plain seconds or [HH:]MM:SS) to seconds."""
    if not raw:
        return None
    try:
        parts = [int(part) for part in raw.split(":")]
    except ValueError:
        return None
    # Reject shapes itunes:duration doesn't define (more than H:M:S, negatives)
    # instead of folding them into a nonsense value.
    if len(parts) > 3 or any(part < 0 for part in parts):
        return None
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + part
    return seconds


def parse_podcast_feed(content: bytes) -> list[dict]:
    """Parse a podcast RSS feed (Podigee or Spotify for Creators) into a flat
    list of episode dicts."""
    root = ElementTree.fromstring(content)
    channel = root.find("channel")
    if channel is None:
        return []
    channel_image = channel.findtext("image/url")
    episodes = []
    for item in channel.findall("item"):
        enclosure = item.find("enclosure")
        audio_url = enclosure.get("url") if enclosure is not None else None
        # An episode without audio is useless to the app player
        if not audio_url:
            continue
        published_at = None
        pub_date = item.findtext("pubDate")
        if pub_date:
            try:
                parsed = parsedate_to_datetime(pub_date)
                # RFC 2822 "-0000" yields a naive datetime; emit it as UTC so
                # the app never interprets the timestamp as device-local time.
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=datetime_timezone.utc)
                published_at = parsed.isoformat()
            except (TypeError, ValueError):
                published_at = None
        description, content_html = _description_and_content(item)
        image = item.find(f"{ITUNES_NS}image")
        image_url = image.get("href") if image is not None else None
        episodes.append(
            {
                "id": (item.findtext("guid") or "").strip() or audio_url,
                "title": (item.findtext("title") or "").strip(),
                "description": description,
                "content_html": content_html,
                "published_at": published_at,
                "link": (item.findtext("link") or "").strip() or None,
                "audio_url": audio_url,
                "image_url": image_url or channel_image,
                "duration": _parse_duration(item.findtext(f"{ITUNES_NS}duration")),
            }
        )
    return episodes


# Constant cache key: the endpoint takes no parameters, so keying on the full
# path would let arbitrary query strings bypass the cache (and evict other
# entries from the shared cache) for no benefit.
@cache_response(lambda request, *args, **kwargs: "podcastFeed", 60 * 30)
def podcastFeed(request: HttpRequest):
    """Retrieve the Podigee podcast feed as JSON.

    Returns:
        JsonResponse: {"episodes": [...], "time": ...}
    """
    try:
        response = requests.get(get_feed_url(), timeout=15)
        response.raise_for_status()
        episodes = parse_podcast_feed(response.content)
    except (
        requests.exceptions.RequestException,
        ElementTree.ParseError,
        DefusedXmlException,
    ):
        # Controlled 502 instead of an uncaught 500: cache_response never
        # caches non-200s, so a transient Podigee outage is not replayed.
        return HttpResponse(status=502)
    return JsonResponse({"episodes": episodes, "time": timezone.now().isoformat()})
