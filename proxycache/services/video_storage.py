"""Copy Instagram Reel videos into the Bunny video storage zone.

The app plays Reels from our own pull zone instead of Meta's CDN, so the
server copies each Reel's MP4 there once. Everything is streamed: a Reel can
be tens of MB, more than a serverless container should hold in memory.
"""

import logging
import os
import threading
import time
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


def log_video_storage_status() -> None:
    """Log at startup whether Reels are copied, naming any missing setting
    (names only, never values). Without it a missing variable is silent:
    Reels just never get a video_url."""
    missing = [name for name in _ENV_VARS if not _env(name)]
    if missing:
        # INFO, not WARNING: off is the intended state on the Mimikama server.
        logger.info("Reel copying is off: %s not set", ", ".join(missing))
    else:
        logger.info("Reel copying is on")


def reel_path(account: str, post_id: str) -> str:
    """Storage path of a Reel's video, e.g. reels/pruefpunkt/179.mp4."""
    q_account = urllib.parse.quote(account, safe="")
    q_post_id = urllib.parse.quote(post_id, safe="")
    return f"reels/{q_account}/{q_post_id}.mp4"


def reel_public_url(path: str) -> str:
    """Public pull zone URL of a stored video."""
    return f"{_env('BUNNY_VIDEO_PUBLIC_URL').rstrip('/')}/{path}"


class _SizedBody:
    """An iterable upload body with a known length, so requests sends one
    plain Content-Length upload instead of a chunked one."""

    def __init__(self, chunks, length: int):
        self._chunks = chunks
        self._length = length

    def __len__(self) -> int:
        return self._length

    def __iter__(self):
        return iter(self._chunks)


def _upload_body(source, deadline: float | None):
    """The download as an upload body. Past the deadline (time.monotonic())
    the next chunk raises Timeout: the read timeouts are per read, so a
    slowly trickling download would otherwise have no end. With Meta's
    Content-Length the body has a length (and Bunny can tell a short one);
    without it, requests sends it chunked."""

    def chunks():
        for chunk in source.iter_content(CHUNK_SIZE):
            if deadline is not None and time.monotonic() > deadline:
                raise requests.exceptions.Timeout("Reel upload deadline passed")
            yield chunk

    length = source.headers.get("Content-Length")
    if isinstance(length, str) and length.isdigit():
        return _SizedBody(chunks(), int(length))
    return chunks()


def _cut_off(source) -> None:
    """Abort a download from another thread. close() alone doesn't wake a
    read blocked on the socket (on Linux), so shut the socket down first."""
    try:
        source.raw.shutdown()
    except (AttributeError, RuntimeError, ValueError, OSError):
        pass  # no live socket (already done or released): close() suffices
    source.close()


def upload_reel(source_url: str, path: str, deadline: float | None = None) -> bool:
    """Stream the video at source_url (Meta's signed link) into the storage
    zone at path, giving up once time.monotonic() passes deadline. Returns
    True only if both the download and the upload succeeded."""
    upload_url = (
        f"https://{_env('BUNNY_VIDEO_STORAGE_HOST')}/"
        f"{_env('BUNNY_VIDEO_STORAGE_ZONE')}/{path}"
    )
    download_timeout = (5.0, 30.0)
    if deadline is not None:
        # Until the headers arrive no watchdog runs, so the GET's own
        # timeouts must end by the deadline too.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.warning("Reel upload to %s skipped: deadline passed", path)
            return False
        download_timeout = (min(5.0, remaining), min(30.0, remaining))
    try:
        with requests.get(source_url, stream=True, timeout=download_timeout) as source:
            source.raise_for_status()
            # The deadline is only checked between chunks, and one stalled
            # read may block for the full 30 s read timeout. Cutting off the
            # download at the deadline ends such a read at once.
            watchdog = None
            if deadline is not None:
                watchdog = threading.Timer(
                    max(0.0, deadline - time.monotonic()), _cut_off, args=(source,)
                )
                watchdog.daemon = True
                watchdog.start()
            upload_timeout = (5.0, 30.0)
            if deadline is not None:
                # The deadline stops the body, but once it is sent the wait
                # for Bunny's answer is only bound by the read timeout: keep
                # it within the time that is left.
                remaining = max(0.1, deadline - time.monotonic())
                upload_timeout = (min(5.0, remaining), min(30.0, remaining))
            try:
                response = requests.put(
                    upload_url,
                    data=_upload_body(source, deadline),
                    headers={
                        "AccessKey": _env("BUNNY_VIDEO_STORAGE_KEY"),
                        "Content-Type": "video/mp4",
                    },
                    timeout=upload_timeout,
                )
            finally:
                if watchdog is not None:
                    watchdog.cancel()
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
