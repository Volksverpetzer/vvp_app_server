import json
import time
from functools import wraps
from typing import Any, Callable, Optional

from django.core.cache import caches
from django.http import HttpRequest, JsonResponse

# Two-layer cache: fast in-memory and persistent DB
default_cache = caches["default"]
persistent_cache = caches["persistent"]

# The DB copy is stored as {_EXPIRES_AT: <unix time or None>, "value": ...},
# so a value read back from the DB (after a restart, or in a worker that
# didn't write it) is kept in memory only for the time it has left. Without
# it, memory would keep the value for its own default timeout (one day).
_EXPIRES_AT = "__cache_utils_expires_at__"
_ENVELOPE_KEYS = frozenset({_EXPIRES_AT, "value"})


def _now() -> float:
    return time.time()


def _is_envelope(stored: Any) -> bool:
    # Match the exact shape cache_set writes, so a cached dict that merely
    # contains the marker key is never unwrapped by mistake.
    return (
        isinstance(stored, dict)
        and stored.keys() == _ENVELOPE_KEYS
        and (stored[_EXPIRES_AT] is None or isinstance(stored[_EXPIRES_AT], float))
    )


def cache_get(key: str, default: Any = None) -> Any:
    val = default_cache.get(key)
    if val is not None:
        return val
    stored = persistent_cache.get(key)
    if stored is None:
        return default
    if not _is_envelope(stored):
        # Written before the expiry was stored: the remaining TTL is unknown,
        # so don't copy it into memory (that could outlive the DB entry).
        # It is read from the DB until it expires there.
        return stored
    val = stored["value"]
    expires_at = stored[_EXPIRES_AT]
    if expires_at is None:
        memory_timeout = None  # stored without a timeout: never expires
    else:
        memory_timeout = expires_at - _now()
        if memory_timeout <= 0:
            return default
    # add, not set: Gunicorn serves requests on several threads, and another
    # one may have stored a newer value via cache_set since the DB read above.
    # LocMemCache.add is atomic and keeps that newer value.
    if not default_cache.add(key, val, memory_timeout):
        newer = default_cache.get(key)
        if newer is not None:
            return newer
    return val


def cache_set(key: str, value: Any, timeout: Optional[int] = None) -> None:
    expires_at = None if timeout is None else _now() + timeout
    default_cache.set(key, value, timeout)
    persistent_cache.set(key, {_EXPIRES_AT: expires_at, "value": value}, timeout)


def cache_response(key_fn: Callable[..., str], timeout: int):
    """
    Decorator for view functions that caches JSON responses.
    key_fn: a function(request, *args, **kwargs) -> cache key.
    timeout: TTL in seconds or a callable that returns TTL.
    """

    def decorator(view_func: Callable[..., JsonResponse]):
        @wraps(view_func)
        def _wrapped(request: HttpRequest, *args: Any, **kwargs: Any):
            key = key_fn(request, *args, **kwargs)
            data = cache_get(key)
            if data is not None:
                # safe=False: cached bodies may be lists (views using
                # JsonResponse(..., safe=False)), not only dicts
                resp = JsonResponse(data, safe=False)
                # edge cache: public GET with TTL
                ttl = (
                    timeout(request, *args, **kwargs) if callable(timeout) else timeout
                )
                resp["Cache-Control"] = f"public, max-age={ttl}"
                return resp
            response = view_func(request, *args, **kwargs)
            # don't cache errors: cached bodies are replayed as 200 responses
            if response.status_code != 200:
                return response
            try:
                body = json.loads(response.content)
            except Exception:
                return response
            # upstream errors are returned as 200 with an {"error": ...} body
            # (e.g. invalidated Instagram tokens); never cache those
            if isinstance(body, dict) and "error" in body:
                return response
            # Determine dynamic timeout if callable
            actual_timeout = (
                timeout(request, *args, **kwargs) if callable(timeout) else timeout
            )
            cache_set(key, body, actual_timeout)
            # set edge cache header on fresh response
            if isinstance(response, JsonResponse):
                response["Cache-Control"] = f"public, max-age={actual_timeout}"
            return response

        return _wrapped

    return decorator
