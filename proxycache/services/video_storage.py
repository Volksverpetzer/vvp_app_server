"""Copy Instagram Reel videos into the Bunny video storage zone.

The app plays Reels from our own pull zone instead of Meta's CDN, so the
server copies each Reel's MP4 there once. Everything is streamed: a Reel can
be tens of MB, more than a serverless container should hold in memory.
"""

import logging
import os
import urllib.parse

import requests

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1024 * 1024

_ENV_VARS = (
    "BUNNY_VIDEO_STORAGE_ZONE",
    "BUNNY_VIDEO_STORAGE_HOST",
    "BUNNY_VIDEO_STORAGE_KEY",
    "BUNNY_VIDEO_PUBLIC_URL",
)


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def video_storage_configured() -> bool:
    """Whether all Bunny video settings are set. Without them nothing is
    copied and no post gets a video_url (e.g. the Mimikama server)."""
    return all(_env(name) for name in _ENV_VARS)


def reel_path(account: str, post_id: str) -> str:
    """Storage path of a Reel's video, e.g. reels/pruefpunkt/179.mp4."""
    q_account = urllib.parse.quote(account, safe="")
    q_post_id = urllib.parse.quote(post_id, safe="")
    return f"reels/{q_account}/{q_post_id}.mp4"


def reel_public_url(path: str) -> str:
    """Public pull zone URL of a stored video."""
    return f"{_env('BUNNY_VIDEO_PUBLIC_URL').rstrip('/')}/{path}"


def upload_reel(source_url: str, path: str) -> bool:
    """Stream the video at source_url (Meta's signed link) into the storage
    zone at path. Returns True only if both the download and the upload
    succeeded."""
    upload_url = (
        f"https://{_env('BUNNY_VIDEO_STORAGE_HOST')}/"
        f"{_env('BUNNY_VIDEO_STORAGE_ZONE')}/{path}"
    )
    try:
        with requests.get(source_url, stream=True, timeout=(5, 30)) as source:
            source.raise_for_status()
            headers = {
                "AccessKey": _env("BUNNY_VIDEO_STORAGE_KEY"),
                "Content-Type": "video/mp4",
            }
            # With the length known, requests sends a plain upload instead of
            # a chunked one, and Bunny can reject a body that comes up short.
            length = source.headers.get("Content-Length")
            if isinstance(length, str) and length.isdigit():
                headers["Content-Length"] = length
            response = requests.put(
                upload_url,
                data=source.iter_content(CHUNK_SIZE),
                headers=headers,
                timeout=(5, 120),
            )
    except requests.RequestException as error:
        # Don't log the signed source URL or the access key.
        logger.warning("Reel upload to %s failed: %s", path, type(error).__name__)
        return False
    if not 200 <= response.status_code < 300:
        logger.warning(
            "Reel upload to %s failed: Bunny answered %s", path, response.status_code
        )
        return False
    return True
