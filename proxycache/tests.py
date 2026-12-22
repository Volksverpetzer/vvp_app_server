import os
import time
import urllib.parse
from datetime import timedelta
from unittest.mock import ANY, MagicMock, patch

import requests

from django.db import IntegrityError, transaction

from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from proxycache.helper import (
    fully_unquote,
    generate_token,
    generate_token_with_context,
    replace_media_urls,
    replace_media_urls_for_posts,
)
from proxycache.services.analytics import reset_plausible_cooldown
from proxycache.models import InstaToken, MirroredReel, ReelCopyFailure, TiktokToken

# Create your tests here.


class ProxyTest(TestCase):
    c = Client(enforce_csrf_checks=True)

    def setUp(self):
        self.c = Client(enforce_csrf_checks=True)

    @patch("proxycache.services.insta_feed.refreshInstaToken")
    @patch("proxycache.services.insta_feed.requests.get")
    def test_insta(self, mock_get, mock_refresh):
        mock_get.return_value.json.return_value = {"data": []}
        mock_refresh.return_value = ("dummy_token", 3600)  # nosec
        InstaToken.objects.create(
            token="dummy_token",
            expires_in=3600,  # nosec
        )
        response = self.c.get("/proxy/instaFeed")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_get.call_args[1]["params"]["access_token"], "dummy_token")
        response2 = self.c.get("/proxy/instaFeed")
        self.assertEqual(response.json(), response2.json())

    @patch("proxycache.services.insta_feed.refreshInstaToken")
    @patch("proxycache.services.insta_feed.requests.get")
    def test_insta_account_param_uses_account_token(self, mock_get, mock_refresh):
        mock_get.return_value.json.return_value = {"data": []}
        mock_refresh.return_value = ("dummy_token", 3600)  # nosec
        InstaToken.objects.create(
            token="vvp_token",
            expires_in=3600,  # nosec
        )
        InstaToken.objects.create(
            token="pp_token",  # nosec
            expires_in=3600,
            account="pruefpunkt",
        )
        response = self.c.get("/proxy/instaFeed?account=pruefpunkt")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_get.call_args[1]["params"]["access_token"], "pp_token")

    def test_cache_response_skips_error_bodies(self):
        # An upstream that returns a 200 body containing an "error" key (e.g.
        # Bluesky) must not be cached and replayed. Tested at the cache layer
        # directly, independent of any view's status-code handling.
        from django.http import JsonResponse

        from vvp_app_server.cache_utils import cache_response

        calls = {"n": 0}

        @cache_response(lambda request, *a, **k: request.get_full_path(), 600)
        def view(request):
            calls["n"] += 1
            return JsonResponse({"error": {"code": 190}})

        req = RequestFactory().get("/dummy-error-cache-test")
        view(req)
        view(req)
        # error body not cached: the wrapped view is re-invoked each time
        self.assertEqual(calls["n"], 2)

    def test_insta_invalid_account(self):
        response = self.c.get("/proxy/instaFeed?account=unknown")
        self.assertEqual(response.status_code, 400)
        # error responses must not be cached and replayed as 200
        response2 = self.c.get("/proxy/instaFeed?account=unknown")
        self.assertEqual(response2.status_code, 400)

    @patch("proxycache.services.insta_feed.refreshInstaToken")
    @patch("proxycache.services.insta_feed.requests.get")
    def test_insta_upstream_error_returns_502(self, mock_get, mock_refresh):
        # upstream keeps returning an error even after the token retry
        mock_get.return_value.json.return_value = {"error": {"code": 190}}
        mock_refresh.return_value = ("new_token", 3600)  # nosec
        response = self.c.get("/proxy/instaFeed?case=upstream-error")
        self.assertEqual(response.status_code, 502)
        # the retry refreshed the token once
        self.assertEqual(mock_get.call_count, 2)

    @patch("proxycache.services.insta_feed.refreshInstaToken")
    @patch("proxycache.services.insta_feed.requests.get")
    def test_insta_by_id_upstream_error_returns_502(self, mock_get, mock_refresh):
        mock_get.return_value.json.return_value = {"error": {"code": 190}}
        mock_refresh.return_value = ("new_token", 3600)  # nosec
        response = self.c.get("/proxy/instaById/999?case=upstream-error")
        self.assertEqual(response.status_code, 502)

    @patch("proxycache.services.insta_feed.refreshInstaToken")
    @patch("proxycache.services.insta_feed.requests.get")
    def test_insta_by_id_account_param(self, mock_get, mock_refresh):
        mock_get.return_value.json.return_value = {"media_type": "IMAGE"}
        mock_refresh.return_value = ("dummy_token", 3600)  # nosec
        InstaToken.objects.create(
            token="pp_token",  # nosec
            expires_in=3600,
            account="pruefpunkt",
        )
        response = self.c.get("/proxy/instaById/123?account=pruefpunkt")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_get.call_args[1]["params"]["access_token"], "pp_token")

    @patch("proxycache.services.insta_feed.refreshInstaToken")
    def test_initialize_token_updates_existing_row(self, mock_refresh):
        from proxycache.services.insta_feed import initializeToken

        mock_refresh.return_value = ("first_token", 3600)  # nosec
        initializeToken()
        mock_refresh.return_value = ("second_token", 3600)  # nosec
        initializeToken()
        tokens = InstaToken.objects.filter(account="volksverpetzer")
        self.assertEqual(tokens.count(), 1)
        self.assertEqual(tokens.get().token, "second_token")
        # other accounts get their own row
        initializeToken("pruefpunkt")
        self.assertEqual(InstaToken.objects.count(), 2)

    @patch("proxycache.services.insta_feed.requests.get")
    def test_insta_env_token_fallback_per_account(self, mock_get):
        mock_get.return_value.json.return_value = {"data": []}
        with patch.dict(
            os.environ,
            {
                "INSTAGRAM_ACCESS_TOKEN": "vvp_env_token",
                "INSTAGRAM_ACCESS_TOKEN_PRUEFPUNKT": "pp_env_token",
            },
        ):
            response = self.c.get("/proxy/instaFeed?account=volksverpetzer")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                mock_get.call_args[1]["params"]["access_token"], "vvp_env_token"
            )

            response = self.c.get("/proxy/instaFeed?account=pruefpunkt&cachebust=env")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                mock_get.call_args[1]["params"]["access_token"], "pp_env_token"
            )

    @patch("proxycache.services.insta_feed.requests.get")
    def test_insta_mimikama_account_uses_mimikama_env_token(self, mock_get):
        mock_get.return_value.json.return_value = {"data": []}
        with patch.dict(os.environ, {"INSTAGRAM_ACCESS_TOKEN_MIMIKAMA": "mm_env"}):
            response = self.c.get("/proxy/instaFeed?account=mimikama_org")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_get.call_args[1]["params"]["access_token"], "mm_env")

    @patch("proxycache.services.insta_feed.refreshInstaToken")
    def test_get_token_partial_refresh_falls_back_to_env(self, mock_refresh):
        from proxycache.services.insta_feed import getToken

        # expired stored token
        InstaToken.objects.create(token="stale_token", expires_in=0)  # nosec
        # refresh returns a token but no expires_in
        mock_refresh.return_value = ("half_refreshed", None)  # nosec
        with patch.dict(os.environ, {"INSTAGRAM_ACCESS_TOKEN": "env_token"}):
            self.assertEqual(getToken(), "env_token")
        # the stored row was not corrupted by the partial refresh result
        self.assertEqual(InstaToken.objects.get().token, "stale_token")

    def test_tiktok(self):
        # mock tiktok API request
        with patch("proxycache.services.tiktok_feed.requests.post") as mock_post:
            mock_post.return_value.json.return_value = {"data": []}

        # mock tiktok token in DB
        TiktokToken.objects.create(
            token="dummy_token",
            expires_in=3600,  # nosec
        )

        response = self.c.get("/tiktok/tiktokFeed")
        # check if the response is 200 OK.
        self.assertEqual(response.status_code, 200)
        response2 = self.c.get("/tiktok/tiktokFeed")
        self.assertEqual(response.json(), response2.json())

    def test_resolve_media_url_missing_params(self):
        response = self.c.get("/proxy/media_url")
        self.assertEqual(response.status_code, 400)

    def test_resolve_media_url_invalid_hash(self):
        orig = "http://example.com/img.png"
        encoded = urllib.parse.quote(orig)
        response = self.c.get(f"/proxy/media_url?hash=wrong&url={encoded}")
        self.assertEqual(response.status_code, 403)

    def test_resolve_media_url_success(self):
        orig = "http://example.com/img.png"
        encoded = urllib.parse.quote(orig)
        expected_hash = generate_token(orig)
        fake_content = b"binarydata"
        fake_ct = "image/png"
        with patch("proxycache.services.resolve_media_url.requests.get") as mock_get:
            mock_get.return_value.content = fake_content
            mock_get.return_value.headers = {"Content-Type": fake_ct}
            response = self.c.get(
                f"/proxy/media_url?hash={expected_hash}&url={encoded}"
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, fake_content)
        self.assertEqual(response["Content-Type"], fake_ct)

    def test_generate_token_helper(self):
        with override_settings(SECRET_KEY="dummy_secret"):  # nosec
            token = generate_token("http://example.com")
            import hashlib
            import hmac

            expected = hmac.new(
                b"dummy_secret", b"http://example.com", hashlib.sha256
            ).hexdigest()
            self.assertEqual(token, expected)

    def test_fully_unquote(self):
        # double-encoded url
        encoded = urllib.parse.quote(urllib.parse.quote("a b"))
        result = fully_unquote(encoded)
        self.assertEqual(result, "a b")

    def test_replace_media_urls(self):
        rf = RequestFactory()
        request = rf.get("/")
        base = request.build_absolute_uri(reverse("media_url"))
        # secure base with https as replace_media_urls enforces
        secure_base = base.replace("http://", "https://")
        orig = "http://example.com/img.png"
        data = {
            "media_url": orig,
            "nested": [
                {"media_url": orig},
                "keep",
            ],
            "other": "value",
        }
        new = replace_media_urls(data, request)
        # Check top-level
        self.assertTrue(new["media_url"].startswith(secure_base))
        # token matches generate_token
        token = generate_token(orig)
        self.assertIn(f"hash={token}", new["media_url"])
        # Check nested list
        self.assertTrue(new["nested"][0]["media_url"].startswith(secure_base))
        # Other values unchanged
        self.assertEqual(new["other"], "value")

    def test_replace_media_urls_thumbnail(self):
        rf = RequestFactory()
        request = rf.get("/")
        secure_base = request.build_absolute_uri(reverse("media_url")).replace(
            "http://", "https://"
        )
        orig = "http://example.com/thumb.jpg"
        data = {"thumbnail_url": orig, "media_url": orig}
        new = replace_media_urls(data, request)
        token = generate_token(orig)
        self.assertTrue(new["thumbnail_url"].startswith(secure_base))
        self.assertIn(f"hash={token}", new["thumbnail_url"])
        self.assertTrue(new["media_url"].startswith(secure_base))

    def test_replace_media_urls_for_posts_binds_post_context(self):
        rf = RequestFactory()
        request = rf.get("/")
        orig = "http://example.com/img.png"
        posts = [{"id": "123", "media_url": orig}]

        new_posts = replace_media_urls_for_posts(posts, request, "volksverpetzer")

        new_url = new_posts[0]["media_url"]
        self.assertIn("post_id=123", new_url)
        self.assertIn("account=volksverpetzer", new_url)
        self.assertNotIn("child_id=", new_url)
        expected_hash = generate_token_with_context(orig, "123", "", "volksverpetzer")
        self.assertIn(f"hash={expected_hash}", new_url)
        # a plain generate_token(orig) hash must NOT verify this link —
        # otherwise the post_id/account context wouldn't actually be bound.
        self.assertNotIn(f"hash={generate_token(orig)}", new_url)

    def test_replace_media_urls_for_posts_carousel_children_get_own_child_id(self):
        rf = RequestFactory()
        request = rf.get("/")
        child_orig = "http://example.com/slide2.jpg"
        posts = [
            {
                "id": "123",
                "media_type": "CAROUSEL_ALBUM",
                "children": {
                    "data": [{"id": "c1"}, {"id": "c2", "media_url": child_orig}]
                },
            }
        ]

        new_posts = replace_media_urls_for_posts(posts, request, "pruefpunkt")

        children = new_posts[0]["children"]["data"]
        self.assertNotIn("media_url", children[0])  # no media_url in, none out
        new_url = children[1]["media_url"]
        self.assertIn("post_id=123", new_url)
        self.assertIn("child_id=c2", new_url)
        self.assertIn("account=pruefpunkt", new_url)
        expected_hash = generate_token_with_context(
            child_orig, "123", "c2", "pruefpunkt"
        )
        self.assertIn(f"hash={expected_hash}", new_url)

    def test_replace_media_urls_for_posts_missing_id_falls_back_to_plain_token(self):
        rf = RequestFactory()
        request = rf.get("/")
        orig = "http://example.com/img.png"
        posts = [{"media_url": orig}]  # no 'id'

        new_posts = replace_media_urls_for_posts(posts, request, "volksverpetzer")

        new_url = new_posts[0]["media_url"]
        self.assertNotIn("post_id=", new_url)
        self.assertIn(f"hash={generate_token(orig)}", new_url)

    def test_resolve_media_url_with_context_verifies_and_serves(self):
        orig = "http://example.com/img.png"
        encoded = urllib.parse.quote(orig, safe="")
        token = generate_token_with_context(orig, "123", "", "volksverpetzer")
        with patch("proxycache.services.resolve_media_url.requests.get") as mock_get:
            mock_get.return_value.content = b"binarydata"
            mock_get.return_value.headers = {"Content-Type": "image/png"}
            mock_get.return_value.raise_for_status = lambda: None
            response = self.c.get(
                f"/proxy/media_url?hash={token}&url={encoded}"
                "&post_id=123&account=volksverpetzer"
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"binarydata")

    def test_resolve_media_url_with_context_wrong_hash_is_forbidden(self):
        # A context link's hash must be verified with generate_token_with_context,
        # not the plain generate_token(url) used for links without post_id.
        orig = "http://example.com/img.png"
        encoded = urllib.parse.quote(orig, safe="")
        wrong_token = generate_token(orig)
        response = self.c.get(
            f"/proxy/media_url?hash={wrong_token}&url={encoded}"
            "&post_id=123&account=volksverpetzer"
        )
        self.assertEqual(response.status_code, 403)

    def test_resolve_media_url_falls_back_to_fresh_url_on_expired_link(self):
        # Primary fetch fails (expired signed URL); the proxy should re-fetch
        # the post from Instagram and retry once with the fresh media_url.
        #
        # insta_feed.py and resolve_media_url.py both `import requests`, so
        # they share the exact same module object — patching "...requests.get"
        # via either module's path patches the same attribute for both.
        # Nesting two separate patches of it (one per module path) doesn't
        # give two independent mocks; the inner one silently clobbers the
        # outer one for the whole call. One mock, dispatching on the shape
        # of the call, is what's actually needed here.
        stale = "http://example.com/expired-fallback-succeeds.png"
        fresh = "http://example.com/fresh.png"
        encoded_stale = urllib.parse.quote(stale, safe="")
        token = generate_token_with_context(stale, "123", "", "volksverpetzer")

        InstaToken.objects.create(token="tok", expires_in=3600)  # nosec

        calls = []

        def fake_get(*args, **kwargs):
            calls.append((args, kwargs))
            resp = MagicMock()
            if "params" in kwargs:
                # fetch_fresh_media_url's call to the Instagram Graph API
                resp.json.return_value = {"media_url": fresh}
                return resp
            url = args[0] if args else kwargs.get("url")
            if url == stale:
                resp.raise_for_status.side_effect = requests.exceptions.HTTPError("410")
            else:
                resp.raise_for_status = lambda: None
                resp.content = b"freshbytes"
                resp.headers = {"Content-Type": "image/png"}
            return resp

        with patch(
            "proxycache.services.resolve_media_url.requests.get",
            side_effect=fake_get,
        ):
            response = self.c.get(
                f"/proxy/media_url?hash={token}&url={encoded_stale}"
                "&post_id=123&account=volksverpetzer"
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"freshbytes")
        # stale attempt, Instagram lookup, fresh retry
        self.assertEqual(len(calls), 3)
        self.assertIn("params", calls[1][1])  # the Instagram call is the middle one

    def test_resolve_media_url_returns_400_when_fallback_also_fails(self):
        orig = "http://example.com/expired-fallback-fails.png"
        encoded = urllib.parse.quote(orig, safe="")
        token = generate_token_with_context(orig, "123", "", "volksverpetzer")

        InstaToken.objects.create(token="tok", expires_in=3600)  # nosec

        def fake_get(*args, **kwargs):
            resp = MagicMock()
            if "params" in kwargs:
                # Instagram itself can't produce a fresh URL either (e.g. the
                # post was deleted)
                resp.json.return_value = {"error": {"code": 100}}
            else:
                resp.raise_for_status.side_effect = requests.exceptions.HTTPError("410")
            return resp

        with patch(
            "proxycache.services.resolve_media_url.requests.get",
            side_effect=fake_get,
        ):
            response = self.c.get(
                f"/proxy/media_url?hash={token}&url={encoded}"
                "&post_id=123&account=volksverpetzer"
            )
        self.assertEqual(response.status_code, 400)

    def test_resolve_media_url_no_post_id_skips_fallback_on_failure(self):
        # Plain (no post_id) links behave exactly as before this feature —
        # a single failed fetch is a 400, no Instagram call is attempted.
        orig = "http://example.com/no-post-id-context.png"
        encoded = urllib.parse.quote(orig, safe="")
        token = generate_token(orig)
        calls = []

        def fake_get(*args, **kwargs):
            calls.append((args, kwargs))
            resp = MagicMock()
            resp.raise_for_status.side_effect = requests.exceptions.HTTPError("410")
            return resp

        with patch(
            "proxycache.services.resolve_media_url.requests.get",
            side_effect=fake_get,
        ):
            response = self.c.get(f"/proxy/media_url?hash={token}&url={encoded}")
        self.assertEqual(response.status_code, 400)
        # only the single primary fetch attempt — no post_id, so no Instagram
        # call from fetch_fresh_media_url either
        self.assertEqual(len(calls), 1)

    def _instagram_url(self, oe: int) -> str:
        return f"https://scontent.cdninstagram.com/v/a.jpg?_nc_ht=x&oe={oe:X}"

    def test_resolve_media_url_expired_plain_link_is_gone(self):
        # Plain link whose Instagram expiry (oe=, hex) is in the past: 410
        # without any fetch, cacheable for a while by the CDN.
        orig = self._instagram_url(int(time.time()) - 86400)
        token = generate_token(orig)
        encoded = urllib.parse.quote(orig, safe="")
        with patch("proxycache.services.resolve_media_url.requests.get") as mock_get:
            response = self.c.get(f"/proxy/media_url?hash={token}&url={encoded}")
        self.assertEqual(response.status_code, 410)
        mock_get.assert_not_called()
        self.assertIn("max-age=3600", response["Cache-Control"])
        self.assertIn("public", response["Cache-Control"])

    def test_resolve_media_url_unexpired_plain_link_is_fetched(self):
        orig = self._instagram_url(int(time.time()) + 86400)
        token = generate_token(orig)
        encoded = urllib.parse.quote(orig, safe="")
        with patch("proxycache.services.resolve_media_url.requests.get") as mock_get:
            mock_get.return_value.content = b"img"
            mock_get.return_value.headers = {"Content-Type": "image/jpeg"}
            response = self.c.get(f"/proxy/media_url?hash={token}&url={encoded}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"img")

    def test_resolve_media_url_expired_link_with_post_id_still_refreshes(self):
        # Links with post context keep the fresh-URL retry even when expired.
        orig = self._instagram_url(int(time.time()) - 86400)
        token = generate_token_with_context(orig, "123", "", "volksverpetzer")
        encoded = urllib.parse.quote(orig, safe="")
        with (
            patch("proxycache.services.resolve_media_url.requests.get") as mock_get,
            patch(
                "proxycache.services.resolve_media_url.fetch_fresh_media_url",
                return_value=None,
            ) as mock_fresh,
        ):
            mock_get.return_value.raise_for_status.side_effect = (
                requests.exceptions.HTTPError("403")
            )
            response = self.c.get(
                f"/proxy/media_url?hash={token}&url={encoded}"
                "&post_id=123&account=volksverpetzer"
            )
        self.assertEqual(response.status_code, 400)
        mock_fresh.assert_called_once_with("123", "", "volksverpetzer")

    def test_resolve_media_url_expired_plain_link_with_wrong_hash_is_forbidden(self):
        orig = self._instagram_url(int(time.time()) - 86400)
        encoded = urllib.parse.quote(orig, safe="")
        response = self.c.get(f"/proxy/media_url?hash=wrong&url={encoded}")
        self.assertEqual(response.status_code, 403)

    def test_resolve_media_url_expired_oe_on_other_host_is_fetched(self):
        # oe= only means Instagram's expiry on Instagram's CDN hosts.
        orig = f"https://example.com/image.jpg?oe={int(time.time()) - 86400:X}"
        token = generate_token(orig)
        encoded = urllib.parse.quote(orig, safe="")
        with patch("proxycache.services.resolve_media_url.requests.get") as mock_get:
            mock_get.return_value.content = b"img"
            mock_get.return_value.headers = {"Content-Type": "image/jpeg"}
            response = self.c.get(f"/proxy/media_url?hash={token}&url={encoded}")
        self.assertEqual(response.status_code, 200)
        mock_get.assert_called_once()

    def test_resolve_media_url_unparsable_plain_link_is_not_a_server_error(self):
        # urlsplit() raises on an unmatched "[" in the host; a signed link like
        # that must fall through to the normal fetch (and its 400), not a 500.
        orig = "https://[broken.cdninstagram.com/a.jpg?oe=1"
        token = generate_token(orig)
        encoded = urllib.parse.quote(orig, safe="")
        with patch("proxycache.services.resolve_media_url.requests.get") as mock_get:
            mock_get.return_value.raise_for_status.side_effect = (
                requests.exceptions.InvalidURL("bad")
            )
            response = self.c.get(f"/proxy/media_url?hash={token}&url={encoded}")
        self.assertEqual(response.status_code, 400)

    def test_fetch_fresh_media_url_picks_matching_child(self):
        from proxycache.services.insta_feed import fetch_fresh_media_url

        InstaToken.objects.create(token="tok", expires_in=3600)  # nosec
        with patch("proxycache.services.insta_feed.requests.get") as mock_get:
            mock_get.return_value.json.return_value = {
                "children": {
                    "data": [
                        {"id": "c1", "media_url": "http://example.com/1.jpg"},
                        {"id": "c2", "media_url": "http://example.com/2.jpg"},
                    ]
                }
            }
            result = fetch_fresh_media_url("123", "c2", "volksverpetzer")
        self.assertEqual(result, "http://example.com/2.jpg")

    def test_fetch_fresh_media_url_unknown_account_returns_none(self):
        from proxycache.services.insta_feed import fetch_fresh_media_url

        result = fetch_fresh_media_url("123", "", "not-a-real-account")
        self.assertIsNone(result)

    def test_fetch_fresh_media_url_upstream_error_returns_none(self):
        from proxycache.services.insta_feed import fetch_fresh_media_url

        InstaToken.objects.create(token="tok", expires_in=3600)  # nosec
        with patch("proxycache.services.insta_feed.requests.get") as mock_get:
            mock_get.return_value.json.return_value = {"error": {"code": 100}}
            result = fetch_fresh_media_url("123", "", "volksverpetzer")
        self.assertIsNone(result)

    def test_resolve_media_url_with_percent_encoded_url(self):
        # A raw URL that itself contains percent-encoded characters (%2F).
        # replace_media_urls encodes this with quote(safe=""), so the query param
        # carries %252F. Django decodes once back to %2F. The HMAC must be computed
        # against that Django-decoded value (i.e. the original raw URL) both at
        # signing and at verification time.
        orig = "http://example.com/path%2Fmore.png"
        encoded = urllib.parse.quote(orig, safe="")
        expected_hash = generate_token(orig)
        fake_content = b"imgdata"
        with patch("proxycache.services.resolve_media_url.requests.get") as mock_get:
            mock_get.return_value.content = fake_content
            mock_get.return_value.headers = {"Content-Type": "image/png"}
            mock_get.return_value.raise_for_status = lambda: None
            response = self.c.get(
                f"/proxy/media_url?hash={expected_hash}&url={encoded}"
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, fake_content)
        # Assert the upstream fetch used the original percent-encoded URL,
        # not a further-decoded variant (e.g. %2F must not become /).
        mock_get.assert_called_once_with(orig, timeout=10)

    def test_generate_token_double_vs_single_encoded_differ(self):
        # %252F and %2F must produce different HMACs — the old fully_unquote
        # decoded both recursively to "/" and collapsed them to the same token.
        token_double = generate_token("http://example.com/path%252Fmore")
        token_single = generate_token("http://example.com/path%2Fmore")
        self.assertNotEqual(token_double, token_single)

    def test_generate_token_decoded_vs_encoded_differ(self):
        # %2F and its decoded form "/" must produce different HMACs. Without this
        # guarantee an attacker could take a signed token for cdn.example/@host/path
        # and submit cdn.example%2F@host/path — which Python's requests library
        # treats as a different authority — and the HMAC would still verify.
        token_decoded = generate_token("http://cdn.example/@host/path")
        token_encoded = generate_token("http://cdn.example%2F@host/path")
        self.assertNotEqual(token_decoded, token_encoded)

    def test_youtube_api(self):
        # mock youtube API request and ensure filtering and player injection
        with patch.dict(os.environ, {"YT_ACCESS_TOKEN": "dummy_token"}):  # nosec
            with patch("proxycache.services.youtube_api.build") as mock_build:
                mock_youtube = MagicMock()
                mock_build.return_value = mock_youtube
                # mock search.list().execute()
                mock_search = mock_youtube.search.return_value
                mock_search.list.return_value.execute.return_value = {
                    "items": [{"id": {"videoId": "v1"}}, {"id": {}}]
                }
                # mock videos.list().execute()
                mock_videos = mock_youtube.videos.return_value
                mock_videos.list.return_value.execute.return_value = {
                    "items": [
                        {
                            "snippet": {"description": "desc"},
                            "contentDetails": {"duration": "PT5M12S"},
                        },
                        {
                            "snippet": {"description": "regular-length short-tagged"},
                            "contentDetails": {"duration": "PT45S"},
                        },
                        {"snippet": {"description": "no duration"}},
                        {},
                    ]
                }
                # call endpoint
                response = self.c.get("/proxy/ytAPI")
                self.assertEqual(response.status_code, 200)
                data = response.json()
                self.assertIn("items", data)
                items = data["items"]
                self.assertEqual(len(items), 1)
                video = items[0]
                self.assertIn("player", video)
                self.assertEqual(video["player"]["width"], 854)
                self.assertEqual(video["player"]["height"], 480)
                # view counts come from the `statistics` part
                requested_part = mock_videos.list.call_args[1]["part"]
                self.assertIn("statistics", requested_part.split(","))
                # cached response same
                response2 = self.c.get("/proxy/ytAPI")
                self.assertEqual(data, response2.json())

    def test_youtube_channel_id_defaults_and_env_override(self):
        def run(env, bust, unset_channel=False):
            # patch.dict snapshots os.environ and restores it on exit, so both
            # the injected keys and the pop below are undone afterwards — no
            # cross-test pollution even if the real env sets YT_CHANNEL_ID.
            with patch.dict(os.environ, env):  # nosec
                if unset_channel:
                    os.environ.pop("YT_CHANNEL_ID", None)
                with patch("proxycache.services.youtube_api.build") as mock_build:
                    mock_youtube = MagicMock()
                    mock_build.return_value = mock_youtube
                    mock_youtube.search.return_value.list.return_value.execute.return_value = {  # noqa: E501
                        "items": []
                    }
                    # Unique query string keeps each call off the shared cache.
                    self.c.get(f"/proxy/ytAPI?cachebust={bust}")
                    return mock_youtube.search.return_value.list.call_args[1][
                        "channelId"
                    ]

        default_channel = "UC9qdoYTVU413M6EvqDRZDtA"
        # Default channel when unset
        self.assertEqual(
            run({"YT_ACCESS_TOKEN": "dummy"}, "default", unset_channel=True),  # nosec
            default_channel,
        )
        # Env override wins
        self.assertEqual(
            run({"YT_ACCESS_TOKEN": "dummy", "YT_CHANNEL_ID": "UC_custom"}, "custom"),  # nosec
            "UC_custom",
        )
        # Whitespace-only value falls back to the default instead of being sent
        # to the API as a malformed channel id
        self.assertEqual(
            run({"YT_ACCESS_TOKEN": "dummy", "YT_CHANNEL_ID": "   "}, "ws"),  # nosec
            default_channel,
        )


class AnalyticsSiteTests(TestCase):
    def setUp(self):
        reset_plausible_cooldown()
        self.client = Client()

    def _mock_plausible(self, mock_post, value=42):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "results": [{"metrics": [value], "dimensions": []}]
        }
        mock_post.return_value = mock_resp

    def _mock_wp(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = [{"date_gmt": "2024-01-01T00:00:00"}]
        mock_get.return_value = mock_resp

    # --- shares ---

    @patch.dict(os.environ, {"PLAUSIBLE_TOKEN": "test"})  # nosec
    @patch("proxycache.services.analytics.requests.post")
    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    def test_shares_no_site_defaults_to_vvp(self, _cg, _cs, mock_post):
        self._mock_plausible(mock_post)
        response = self.client.get(reverse("shares_base"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_post.call_args[1]["json"]["site_id"], "volksverpetzer.de")

    @patch.dict(os.environ, {"PLAUSIBLE_TOKEN": "test"})  # nosec
    @patch("proxycache.services.analytics.requests.post")
    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    def test_shares_pruefpunkt_site(self, _cg, _cs, mock_post):
        self._mock_plausible(mock_post)
        response = self.client.get(reverse("shares_base") + "?site=pruefpunkt.org")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_post.call_args[1]["json"]["site_id"], "pruefpunkt.org")

    @patch.dict(os.environ, {"PLAUSIBLE_TOKEN": "test"})  # nosec
    def test_shares_invalid_site_returns_400(self):
        response = self.client.get(reverse("shares_base") + "?site=evil.com")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": "invalid site"})

    # --- stats ---

    @patch.dict(os.environ, {"PLAUSIBLE_TOKEN": "test"})  # nosec
    @patch("proxycache.services.analytics.requests.post")
    @patch("proxycache.services.analytics.requests.get")
    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    def test_stats_no_site_defaults_to_vvp(self, _cg, _cs, mock_get, mock_post):
        self._mock_plausible(mock_post)
        self._mock_wp(mock_get)
        response = self.client.get(reverse("stats", args=["slug"]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_post.call_args[1]["json"]["site_id"], "volksverpetzer.de")
        self.assertIn("volksverpetzer.de", mock_get.call_args[0][0])

    @patch.dict(os.environ, {"PLAUSIBLE_TOKEN": "test"})  # nosec
    @patch("proxycache.services.analytics.requests.post")
    @patch("proxycache.services.analytics.requests.get")
    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    def test_stats_pruefpunkt_site(self, _cg, _cs, mock_get, mock_post):
        self._mock_plausible(mock_post)
        self._mock_wp(mock_get)
        response = self.client.get(
            reverse("stats", args=["slug"]) + "?site=pruefpunkt.org"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_post.call_args[1]["json"]["site_id"], "pruefpunkt.org")
        self.assertIn("pruefpunkt.org", mock_get.call_args[0][0])

    @patch.dict(os.environ, {"PLAUSIBLE_TOKEN": "test"})  # nosec
    @patch("proxycache.services.analytics.requests.post")
    @patch("proxycache.services.analytics.requests.get")
    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    def test_stats_counts_website_and_app_pageview_events(
        self, _cg, _cs, mock_get, mock_post
    ):
        # The app sent its page views as a custom "pageviews" event before it
        # switched to Plausible's own "pageview"; both must be counted, which
        # the "pageviews" metric (only "pageview" events) wouldn't do.
        self._mock_plausible(mock_post, value=1234)
        self._mock_wp(mock_get)
        response = self.client.get(reverse("stats", args=["aktuelles/slug"]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"pageviews": 1234})
        payload = mock_post.call_args[1]["json"]
        self.assertEqual(payload["metrics"], ["events"])
        self.assertEqual(
            payload["filters"],
            [
                ["is", "event:page", ["/aktuelles/slug/"]],
                ["is", "event:name", ["pageview", "pageviews"]],
            ],
        )

    @patch.dict(os.environ, {"PLAUSIBLE_TOKEN": "test"})  # nosec
    def test_stats_invalid_site_returns_400(self):
        response = self.client.get(reverse("stats", args=["slug"]) + "?site=evil.com")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": "invalid site"})

    # --- faves ---

    @patch.dict(os.environ, {"PLAUSIBLE_TOKEN": "test"})  # nosec
    @patch("proxycache.services.analytics.requests.post")
    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    def test_faves_no_site_defaults_to_vvp(self, _cg, _cs, mock_post):
        self._mock_plausible(mock_post)
        response = self.client.get(reverse("favs", args=["slug"]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_post.call_args[1]["json"]["site_id"], "volksverpetzer.de")

    @patch.dict(os.environ, {"PLAUSIBLE_TOKEN": "test"})  # nosec
    @patch("proxycache.services.analytics.requests.post")
    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    def test_faves_pruefpunkt_site(self, _cg, _cs, mock_post):
        self._mock_plausible(mock_post)
        response = self.client.get(
            reverse("favs", args=["slug"]) + "?site=pruefpunkt.org"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_post.call_args[1]["json"]["site_id"], "pruefpunkt.org")

    @patch.dict(os.environ, {"PLAUSIBLE_TOKEN": "test"})  # nosec
    def test_faves_invalid_site_returns_400(self):
        response = self.client.get(reverse("favs", args=["slug"]) + "?site=evil.com")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": "invalid site"})


class AnalyticsLinksTest(TestCase, Client):
    def setUp(self):
        reset_plausible_cooldown()
        # use real PLAUSIBLE_TOKEN from environment
        self.client = Client()

    @patch("proxycache.services.analytics.cache_get", return_value=None)
    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.requests.post")
    def test_links_view_returns_links(
        self, mock_post: MagicMock, mock_cache_set: MagicMock, mock_cache_get: MagicMock
    ):
        # mock Plausible API response
        category = "foo"
        slug = "bar"
        page = f"/{category}/{slug}/"
        fake_results = [{"metrics": [5], "dimensions": [page]}]
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"results": fake_results}
        mock_post.return_value = mock_resp

        url = reverse("links", args=[f"{category}/{slug}"])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        # result should map dimensions to url
        expected = {"links": [{"visitors": 5, "url": page}]}
        self.assertEqual(response.json(), expected)
        # no site param defaults to the primary site
        self.assertEqual(mock_post.call_args[1]["json"]["site_id"], "volksverpetzer.de")

    @patch("proxycache.services.analytics.cache_get", return_value=None)
    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.requests.post")
    def test_links_view_pruefpunkt_site(
        self, mock_post: MagicMock, mock_cache_set: MagicMock, mock_cache_get: MagicMock
    ):
        page = "/foo/bar/"
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "results": [{"metrics": [5], "dimensions": [page]}]
        }
        mock_post.return_value = mock_resp

        url = reverse("links", args=["foo/bar"]) + "?site=pruefpunkt.org"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_post.call_args[1]["json"]["site_id"], "pruefpunkt.org")

    @patch.dict(os.environ, {"PLAUSIBLE_TOKEN": "test"})  # nosec
    def test_links_view_invalid_site_returns_400(self):
        url = reverse("links", args=["foo/bar"]) + "?site=evil.com"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": "invalid site"})


class AnalyticsMapTest(TestCase):
    def setUp(self):
        reset_plausible_cooldown()
        self.client = Client()

    @patch("proxycache.services.analytics.cache_get")
    @override_settings(RATELIMIT_ENABLE=False)
    def test_map_cache_hit_skips_computation(self, mock_cache_get):
        fake_img = b"\x89PNG\r\n\x1a\n"
        mock_cache_get.return_value = {"data": fake_img}
        response = self.client.get(reverse("map"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, fake_img)
        self.assertEqual(response["Content-Type"], "image/png")

    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get")
    @patch("proxycache.services.analytics.requests.post")
    @patch("proxycache.services.analytics.requests.get")
    @override_settings(RATELIMIT_ENABLE=False)
    def test_map_render_waits_for_lock_and_reuses_fresh_image(
        self, mock_get, mock_post, mock_cache_get, mock_cache_set
    ):
        import json
        import threading

        from proxycache.services import analytics

        square = [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]
        mock_get.return_value = MagicMock(
            content=json.dumps(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {"id": "DE-BE"},
                            "geometry": {"type": "Polygon", "coordinates": square},
                        }
                    ],
                }
            ).encode()
        )
        mock_post.return_value = MagicMock(
            status_code=200,
            json=lambda: {"results": [{"dimensions": ["DE-BE"], "metrics": [10]}]},
        )
        fresh = b"\x89PNG rendered by another thread"
        # Miss before the lock; inside the lock another thread has cached it.
        mock_cache_get.side_effect = [None, {"data": fresh}]

        responses = []
        with patch("matplotlib.figure.Figure") as figure:
            with analytics._MAP_RENDER_LOCK:  # another thread is rendering
                worker = threading.Thread(
                    target=lambda: responses.append(self.client.get(reverse("map")))
                )
                worker.start()
                worker.join(timeout=2)
                # Upstream fetches ran, but the render waits for the lock.
                self.assertTrue(worker.is_alive())
                self.assertTrue(mock_post.called)
            worker.join(timeout=10)

        self.assertFalse(worker.is_alive())
        self.assertEqual(responses[0].status_code, 200)
        self.assertEqual(responses[0].content, fresh)
        figure.assert_not_called()
        mock_cache_set.assert_not_called()

    @patch("proxycache.services.analytics.cache_get")
    def test_map_rate_limit_blocks_after_five_requests(self, mock_cache_get):
        fake_img = b"\x89PNG\r\n\x1a\n"
        mock_cache_get.return_value = {"data": fake_img}
        for _ in range(5):
            r = self.client.get(reverse("map"))
            self.assertEqual(r.status_code, 200)
        blocked = self.client.get(reverse("map"))
        self.assertEqual(blocked.status_code, 429)

    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    @patch("proxycache.services.analytics.requests.post")
    @patch("proxycache.services.analytics.requests.get")
    @override_settings(RATELIMIT_ENABLE=False)
    def test_map_renders_quartiles_in_palette_order(
        self, mock_get, mock_post, _mock_cache_get, _mock_cache_set
    ):
        """Render the real PNG and check each quartile's color.

        Four side-by-side squares stand in for the states, ordered from the
        lowest to the highest per-capita pageviews, so reading the middle row
        left to right must give the palette from bottom to top quartile. The
        top quartile (#DB2685) must stay distinguishable from the second
        (#EE8FBE).
        """
        import io
        import json

        from PIL import Image
        from proxycache.services.analytics import REGION_MAPPING

        # Lowest to highest normalized pageviews (per 100k inhabitants).
        regions = ["NW", "BY", "BW", "BE"]
        features = [
            {
                "type": "Feature",
                "properties": {"id": f"DE-{code}"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[i, 0], [i + 1, 0], [i + 1, 1], [i, 1], [i, 0]]],
                },
            }
            for i, code in enumerate(regions)
        ]
        geo_resp = MagicMock(
            content=json.dumps(
                {"type": "FeatureCollection", "features": features}
            ).encode()
        )
        mock_get.return_value = geo_resp
        mock_post.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "results": [
                    {
                        "dimensions": [f"DE-{code}"],
                        "metrics": [
                            (rank + 1) * 10 * REGION_MAPPING[code]["population"] / 10**5
                        ],
                    }
                    for rank, code in enumerate(regions)
                ]
            },
        )

        response = self.client.get(reverse("map"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")

        palette = {
            (0x1B, 0x71, 0x94): "#1B7194",
            (0x38, 0x93, 0xC0): "#3893C0",
            (0xDB, 0x26, 0x85): "#DB2685",
            (0xEE, 0x8F, 0xBE): "#EE8FBE",
        }
        image = Image.open(io.BytesIO(response.content)).convert("RGB")
        y = image.height // 2
        seen: list[str] = []
        for x in range(image.width):
            color = palette.get(image.getpixel((x, y)))  # type: ignore[arg-type]
            if color and (not seen or seen[-1] != color):
                seen.append(color)
        # The background shares the bottom quartile's color, so it can show
        # up at either edge; drop it there before comparing.
        while seen and seen[-1] == "#1B7194":
            seen.pop()
        self.assertEqual(seen[-3:], ["#3893C0", "#EE8FBE", "#DB2685"])
        self.assertIn("#1B7194", seen[:-3])

    @patch("proxycache.services.analytics.cache_get")
    @override_settings(RATELIMIT_ENABLE=False)
    def test_map_caches_each_metric_under_its_own_key(self, mock_cache_get):
        mock_cache_get.return_value = {"data": b"\x89PNG"}
        self.client.get(reverse("map") + "?week=1")
        self.client.get(reverse("map") + "?metric=shares&week=2")
        self.assertEqual(
            [c.args[0] for c in mock_cache_get.call_args_list],
            ["analytics:map:views", "analytics:map:shares"],
        )

    @override_settings(RATELIMIT_ENABLE=False)
    def test_map_rejects_unknown_metric(self):
        response = self.client.get(reverse("map") + "?metric=foo")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": "invalid metric"})


class AnalyticsRegionsTest(TestCase):
    def setUp(self):
        reset_plausible_cooldown()
        self.client = Client()

    def _plausible(self, results):
        return MagicMock(status_code=200, json=lambda: {"results": results})

    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    @patch("proxycache.services.analytics.requests.post")
    def test_views_are_the_default_and_count_both_pageview_events(
        self, mock_post, _mock_cache_get, _mock_cache_set
    ):
        mock_post.return_value = self._plausible(
            [{"dimensions": ["DE-HB"], "metrics": [68]}]
        )
        response = self.client.get(reverse("regions"))
        self.assertEqual(response.status_code, 200)
        payload = mock_post.call_args.kwargs["json"]
        self.assertEqual(payload["metrics"], ["events"])
        self.assertIn(
            ["is", "event:name", ["pageview", "pageviews"]], payload["filters"]
        )
        rows = response.content.decode().split("\n")
        self.assertEqual(rows[0], "region,name,pageviews")
        self.assertIn("DE.HB,Bremen,10.0", rows)

    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    @patch("proxycache.services.analytics.requests.post")
    def test_shares_list_every_state_and_drop_unknown_region(
        self, mock_post, _mock_cache_get, mock_cache_set
    ):
        from proxycache.services.analytics import REGION_MAPPING

        mock_post.return_value = self._plausible(
            [
                {"dimensions": ["DE-HE"], "metrics": [107]},
                {"dimensions": [None], "metrics": [3]},
            ]
        )
        response = self.client.get(reverse("regions") + "?metric=shares")
        self.assertEqual(response.status_code, 200)
        payload = mock_post.call_args.kwargs["json"]
        self.assertIn(["is", "event:name", ["Share"]], payload["filters"])
        rows = response.content.decode().split("\n")[1:]
        # All 16 states, the ones without shares at 0, no unknown-region row.
        self.assertEqual(len(rows), len(REGION_MAPPING))
        self.assertTrue(all(row.startswith("DE.") for row in rows))
        self.assertIn("DE.SL,Saarland,0.0", rows)
        self.assertEqual(mock_cache_set.call_args.args[0], "analytics:regions:shares")

    def test_regions_rejects_unknown_metric(self):
        response = self.client.get(reverse("regions") + "?metric=foo")
        self.assertEqual(response.status_code, 400)

    @patch("proxycache.services.analytics.cache_get")
    @patch("proxycache.services.analytics.requests.post")
    def test_regions_serves_cache_when_plausible_fails(self, mock_post, mock_cache_get):
        mock_cache_get.return_value = {"data": "region,name,pageviews\nDE.BE,Berlin,1"}
        mock_post.return_value = MagicMock(status_code=500)
        response = self.client.get(reverse("regions") + "?metric=shares")
        self.assertEqual(response.status_code, 200)
        self.assertIn("DE.BE,Berlin,1", response.content.decode())


class PlausibleFailureTest(TestCase):
    """A refused or broken Plausible pauses calls instead of being hit per request."""

    def setUp(self):
        self.client = Client()
        reset_plausible_cooldown()
        self.addCleanup(reset_plausible_cooldown)

    @staticmethod
    def _resp(status, headers=None, results=None):
        return MagicMock(
            status_code=status,
            headers=headers or {},
            text='{"error": "quota"}',
            json=lambda: {"results": results or []},
        )

    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    @patch("proxycache.services.analytics.requests.post")
    def test_refusal_is_logged_with_status_and_pauses_all_endpoints(
        self, mock_post, _cg, _cs
    ):
        mock_post.return_value = self._resp(402)
        with self.assertLogs("proxycache.services.analytics", "WARNING") as logs:
            first = self.client.get(reverse("shares", args=["foo/bar/"]))
        self.assertEqual(first.status_code, 502)
        self.assertIn("402", logs.output[0])
        self.assertIn("quota", logs.output[0])
        self.assertEqual(mock_post.call_count, 1)

        # Other Plausible endpoints don't call it while the pause lasts.
        self.assertEqual(
            self.client.get(reverse("links", args=["foo/bar"])).status_code, 502
        )
        self.assertEqual(
            self.client.get(reverse("favs", args=["foo/bar"])).status_code, 502
        )
        self.assertEqual(mock_post.call_count, 1)

    @patch("proxycache.services.analytics.requests.get")
    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get")
    @patch("proxycache.services.analytics.requests.post")
    def test_cached_counts_are_served_during_the_pause(
        self, mock_post, mock_cache_get, _cs, mock_wp
    ):
        mock_post.side_effect = requests.ConnectionError("down")
        mock_cache_get.return_value = {"data": {"pageviews": 7}, "fetched_at": None}
        for _ in range(3):
            response = self.client.get(reverse("stats", args=["foo/bar"]))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"pageviews": 7})
        self.assertEqual(mock_post.call_count, 1)
        # No WordPress lookup either: its result only sets the TTL.
        mock_wp.assert_not_called()

    @patch("proxycache.services.analytics.time.monotonic")
    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    @patch("proxycache.services.analytics.requests.post")
    def test_pause_follows_retry_after_then_calls_again(
        self, mock_post, _cg, _cs, mock_now
    ):
        mock_now.return_value = 1000.0
        mock_post.return_value = self._resp(429, {"Retry-After": "120"})
        with self.assertLogs("proxycache.services.analytics", "WARNING"):
            self.client.get(reverse("favs", args=["a"]))
        mock_now.return_value = 1000.0 + 119
        self.client.get(reverse("favs", args=["a"]))
        self.assertEqual(mock_post.call_count, 1)

        mock_post.return_value = self._resp(200, results=[{"metrics": [3]}])
        mock_now.return_value = 1000.0 + 121
        response = self.client.get(reverse("favs", args=["a"]))
        self.assertEqual(response.json(), {"events": 3})
        self.assertEqual(mock_post.call_count, 2)

    @patch("proxycache.services.analytics.time.time", return_value=1_704_067_200.0)
    @patch("proxycache.services.analytics.time.monotonic")
    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    @patch("proxycache.services.analytics.requests.post")
    def test_pause_follows_retry_after_http_date(
        self, mock_post, _cg, _cs, mock_now, _wall
    ):
        # 1_704_067_200 is Mon, 01 Jan 2024 00:00:00 GMT; asked to wait 20 min.
        mock_now.return_value = 1000.0
        mock_post.return_value = self._resp(
            429, {"Retry-After": "Mon, 01 Jan 2024 00:20:00 GMT"}
        )
        with self.assertLogs("proxycache.services.analytics", "WARNING") as logs:
            self.client.get(reverse("favs", args=["a"]))
        self.assertIn("pausing 1200 s", logs.output[0])
        mock_now.return_value = 1000.0 + 1199
        self.client.get(reverse("favs", args=["a"]))
        self.assertEqual(mock_post.call_count, 1)

    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    @patch("proxycache.services.analytics.requests.post")
    def test_invalid_json_pauses_without_traceback(self, mock_post, _cg, _cs):
        broken = MagicMock(status_code=200, headers={}, text="<html>oops")
        broken.json.side_effect = requests.exceptions.JSONDecodeError("x", "", 0)
        mock_post.return_value = broken
        with self.assertLogs("proxycache.services.analytics", "WARNING") as logs:
            first = self.client.get(reverse("favs", args=["a"]))
            self.client.get(reverse("favs", args=["b"]))
        self.assertEqual(first.status_code, 502)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("invalid JSON", logs.output[0])
        self.assertIsNone(logs.records[0].exc_info)
        self.assertEqual(mock_post.call_count, 1)

    @override_settings(RATELIMIT_ENABLE=False)
    @patch("proxycache.services.analytics.requests.get")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    @patch("proxycache.services.analytics.requests.post")
    def test_map_skips_geojson_download_when_plausible_fails(
        self, mock_post, _cg, mock_get
    ):
        mock_post.return_value = self._resp(503)
        with self.assertLogs("proxycache.services.analytics", "WARNING"):
            response = self.client.get(reverse("map"))
        self.assertEqual(response.status_code, 502)
        mock_get.assert_not_called()

    @patch("proxycache.services.analytics.cache_set")
    @patch("proxycache.services.analytics.cache_get", return_value=None)
    @patch("proxycache.services.analytics.requests.post")
    def test_bad_query_does_not_pause_other_queries(self, mock_post, _cg, _cs):
        mock_post.return_value = self._resp(400)
        with self.assertLogs("proxycache.services.analytics", "WARNING"):
            self.client.get(reverse("favs", args=["a"]))
        mock_post.return_value = self._resp(200, results=[{"metrics": [5]}])
        response = self.client.get(reverse("favs", args=["b"]))
        self.assertEqual(response.json(), {"events": 5})
        self.assertEqual(mock_post.call_count, 2)


class CachedCountsTest(TestCase):
    """Counts come from the cache while fresh, and outlive a Plausible outage.

    Uses the real two-layer cache; only the HTTP calls are mocked.
    """

    HOUR = 60 * 60

    def setUp(self):
        self.client = Client()
        self._clear_caches()
        self.addCleanup(self._clear_caches)
        reset_plausible_cooldown()
        self.addCleanup(reset_plausible_cooldown)
        post = patch("proxycache.services.analytics.requests.post")
        self.plausible = post.start()
        self.addCleanup(post.stop)
        # Age of the post in WordPress, which decides how long /stats/ is fresh.
        age = patch("proxycache.services.analytics.get_post_age", return_value=None)
        self.post_age = age.start()
        self.addCleanup(age.stop)

    @staticmethod
    def _clear_caches():
        from django.core.cache import caches

        caches["default"].clear()
        caches["persistent"].clear()

    def _plausible_answers(self, value):
        self.plausible.return_value = MagicMock(
            status_code=200, json=lambda: {"results": [{"metrics": [value]}]}
        )

    def _plausible_refuses(self):
        self.plausible.return_value = MagicMock(
            status_code=429, headers={}, text="limit is 600 per hour"
        )

    def _get(self, name, age=0):
        """GET a count as if the request had been made `age` seconds ago."""
        past = time.time() - age
        past_dt = timezone.now() - timedelta(seconds=age)
        with (
            patch("time.time", return_value=past),
            patch("django.utils.timezone.now", return_value=past_dt),
        ):
            return self.client.get(reverse(name, args=["analyse/foo"]))

    def _assert_fresh_for(self, name, seconds):
        self._plausible_answers(3)
        self._get(name, age=seconds - 60)
        self._plausible_answers(4)
        self.assertEqual(list(self._get(name).json().values()), [3])
        self.assertEqual(self.plausible.call_count, 1)

    def _assert_refreshed_after(self, name, seconds):
        self._plausible_answers(3)
        self._get(name, age=seconds + 60)
        self._plausible_answers(4)
        self.assertEqual(list(self._get(name).json().values()), [4])

    def test_favs_are_served_from_cache_for_an_hour(self):
        self._assert_fresh_for("favs", self.HOUR)

    def test_favs_are_refreshed_after_an_hour(self):
        self._assert_refreshed_after("favs", self.HOUR)

    def test_stats_are_served_from_cache_for_half_an_hour(self):
        self._assert_fresh_for("stats", self.HOUR // 2)

    def test_stats_are_refreshed_after_half_an_hour(self):
        self._assert_refreshed_after("stats", self.HOUR // 2)

    def test_stats_of_older_posts_stay_fresh_longer(self):
        self.post_age.return_value = 100 * self.HOUR
        self._assert_fresh_for("stats", 2 * self.HOUR + self.HOUR // 2)

    def test_stats_of_very_old_posts_are_refreshed_daily(self):
        self.post_age.return_value = 365 * 24 * self.HOUR
        self._assert_refreshed_after("stats", 24 * self.HOUR)

    def test_stats_of_posts_from_today_are_refreshed_after_five_minutes(self):
        self.post_age.return_value = 2 * self.HOUR
        self._assert_refreshed_after("stats", 5 * 60)

    def test_stats_of_posts_from_today_are_cached_for_five_minutes(self):
        self.post_age.return_value = 2 * self.HOUR
        self._assert_fresh_for("stats", 5 * 60)

    def test_app_and_website_share_one_cached_count(self):
        # The app sends ?site=volksverpetzer.de, the website sends nothing.
        self._plausible_answers(3)
        for name in ("favs", "stats", "shares"):
            with self.subTest(name):
                self.plausible.reset_mock()
                url = reverse(name, args=["analyse/foo"])
                self.client.get(url)
                self.client.get(url + "?site=volksverpetzer.de")
                self.assertEqual(self.plausible.call_count, 1)

    def test_sites_do_not_share_cached_counts(self):
        for name in ("favs", "stats", "shares"):
            with self.subTest(name):
                url = reverse(name, args=["analyse/foo"])
                self._plausible_answers(3)
                self.client.get(url)
                self._plausible_answers(4)
                other = self.client.get(url + "?site=pruefpunkt.org")
                self.assertEqual(list(other.json().values()), [4])

    def test_shares_with_and_without_trailing_slash_stay_separate(self):
        # Plausible records the path verbatim, so these are different pages.
        self._plausible_answers(3)
        self.client.get("/proxy/shares/25-folge-24")
        self._plausible_answers(4)
        other = self.client.get("/proxy/shares/25-folge-24/")
        self.assertEqual(other.json(), {"events": 4})

    def _regions(self, age=0):
        past = time.time() - age
        past_dt = timezone.now() - timedelta(seconds=age)
        with (
            patch("time.time", return_value=past),
            patch("django.utils.timezone.now", return_value=past_dt),
        ):
            return self.client.get(reverse("regions"))

    def _regions_answer(self, value):
        self.plausible.return_value = MagicMock(
            status_code=200,
            json=lambda: {"results": [{"dimensions": ["DE-HB"], "metrics": [value]}]},
        )

    def test_regions_are_served_from_cache_for_an_hour(self):
        self._regions_answer(68)
        first = self._regions(age=self.HOUR - 60)
        self._regions_answer(136)
        response = self._regions()
        self.assertEqual(response.content, first.content)
        self.assertEqual(response["Content-Type"], "text/csv")
        self.assertEqual(self.plausible.call_count, 1)

    def test_regions_are_refreshed_after_an_hour(self):
        self._regions_answer(68)
        self._regions(age=self.HOUR + 60)
        self._regions_answer(136)
        self.assertIn("DE.HB,Bremen,20.0", self._regions().content.decode())

    def test_old_regions_are_served_while_plausible_refuses(self):
        self._regions_answer(68)
        self._regions(age=6 * 24 * self.HOUR)
        self._plausible_refuses()
        with self.assertLogs("proxycache.services.analytics", "WARNING"):
            response = self._regions()
        self.assertEqual(response.status_code, 200)
        self.assertIn("DE.HB,Bremen,10.0", response.content.decode())

    def test_old_counts_are_served_while_plausible_refuses(self):
        for name in ("favs", "stats", "shares"):
            with self.subTest(name):
                reset_plausible_cooldown()
                self._plausible_answers(3)
                self._get(name, age=6 * 24 * self.HOUR)
                self._plausible_refuses()
                with self.assertLogs("proxycache.services.analytics", "WARNING"):
                    response = self._get(name)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(list(response.json().values()), [3])


class CacheUtilsTest(TestCase):
    def test_persistent_cache_keeps_more_than_django_default_of_300(self):
        from django.core.cache import caches

        persistent = caches["persistent"]
        persistent.clear()
        self.addCleanup(persistent.clear)
        for i in range(302):
            persistent.set(f"count:{i:03}", i)
        self.assertEqual(persistent.get("count:000"), 0)

    def test_cache_get_warms_memory_from_persistent(self):
        from django.core.cache import caches
        from vvp_app_server.cache_utils import cache_get

        from vvp_app_server.cache_utils import cache_set

        key = "test_warm_up_key"
        cache_set(key, {"x": 1}, 60)
        caches["default"].delete(key)
        result = cache_get(key)
        self.assertEqual(result, {"x": 1})
        self.assertEqual(caches["default"].get(key), {"x": 1})

    def _memory_timeout_after_restart(self, stored_at, read_at, timeout):
        """Store at `stored_at`, drop the in-memory copy (a container restart)
        and read at `read_at`; returns (value, timeout given to memory)."""
        from django.core.cache import caches
        from vvp_app_server import cache_utils

        key = "test_ttl_key"
        caches["default"].delete(key)
        caches["persistent"].delete(key)
        with patch.object(cache_utils, "_now", return_value=stored_at):
            cache_utils.cache_set(key, {"x": 1}, timeout)
        caches["default"].delete(key)
        with (
            patch.object(cache_utils, "_now", return_value=read_at),
            patch.object(
                cache_utils.default_cache, "add", wraps=cache_utils.default_cache.add
            ) as memory_set,
        ):
            value = cache_utils.cache_get(key)
        timeout_used = memory_set.call_args.args[2] if memory_set.called else "unset"
        return value, timeout_used

    def test_cache_get_keeps_remaining_ttl_after_restart(self):
        # Stored for 30 minutes, read again 20 minutes later from the DB: the
        # in-memory copy may only live the 10 minutes that are left, not the
        # in-memory cache's default of one day.
        value, memory_timeout = self._memory_timeout_after_restart(
            1000.0, 1000.0 + 20 * 60, 30 * 60
        )
        self.assertEqual(value, {"x": 1})
        self.assertAlmostEqual(memory_timeout, 10 * 60)

    def test_cache_get_treats_expired_entry_as_missing(self):
        value, memory_timeout = self._memory_timeout_after_restart(
            1000.0, 1000.0 + 31 * 60, 30 * 60
        )
        self.assertIsNone(value)
        self.assertEqual(memory_timeout, "unset")

    def test_cache_get_entry_without_timeout_never_expires(self):
        value, memory_timeout = self._memory_timeout_after_restart(
            1000.0, 99999.0, None
        )
        self.assertEqual(value, {"x": 1})
        self.assertIsNone(memory_timeout)

    def test_cache_get_entry_from_before_the_expiry_was_stored(self):
        from django.core.cache import caches
        from vvp_app_server import cache_utils

        # Entries written before this change hold the bare value, so their
        # remaining TTL is unknown: they are served from the DB (where they
        # expire on time) and never copied into memory.
        key = "test_legacy_key"
        caches["default"].delete(key)
        caches["persistent"].set(key, {"x": 1}, 60 * 60)
        with patch.object(
            cache_utils.default_cache, "add", wraps=cache_utils.default_cache.add
        ) as memory_set:
            self.assertEqual(cache_utils.cache_get(key), {"x": 1})
        memory_set.assert_not_called()
        self.assertIsNone(caches["default"].get(key))

    def test_cache_get_does_not_unwrap_dict_that_only_contains_marker(self):
        from django.core.cache import caches
        from vvp_app_server import cache_utils

        # A legacy value that happens to contain the marker key, with or
        # without a "value" key, is returned as-is instead of unwrapped.
        for legacy in (
            {cache_utils._EXPIRES_AT: 123.0},
            {cache_utils._EXPIRES_AT: 123.0, "value": 1, "other": 2},
            {cache_utils._EXPIRES_AT: "soon", "value": 1},
        ):
            with self.subTest(legacy=legacy):
                key = "test_marker_key"
                caches["default"].delete(key)
                caches["persistent"].set(key, legacy, 60)
                self.assertEqual(cache_utils.cache_get(key), legacy)

    def test_cache_get_read_through_keeps_newer_value_from_another_thread(self):
        from django.core.cache import caches
        from vvp_app_server import cache_utils

        # Thread A misses memory and reads the old DB entry; meanwhile thread
        # B stores a newer value. A must not put the old value back in memory.
        key = "test_race_key"
        caches["default"].delete(key)
        cache_utils.cache_set(key, {"v": "old"}, 60 * 60)
        caches["default"].delete(key)

        real_db_get = cache_utils.persistent_cache.get

        def db_get_then_other_thread_writes(*args, **kwargs):
            stored = real_db_get(*args, **kwargs)
            cache_utils.cache_set(key, {"v": "new"}, 60 * 60)  # thread B
            return stored

        with patch.object(
            cache_utils.persistent_cache,
            "get",
            side_effect=db_get_then_other_thread_writes,
        ):
            self.assertEqual(cache_utils.cache_get(key), {"v": "new"})
        self.assertEqual(caches["default"].get(key), {"v": "new"})

    def test_cache_response_replays_list_body(self):
        import json

        from django.http import JsonResponse
        from django.test import RequestFactory
        from vvp_app_server.cache_utils import cache_response

        calls = []

        @cache_response(lambda req: "list_body_key", 60)
        def list_view(request):
            calls.append(1)
            return JsonResponse([1, 2], safe=False)

        rf = RequestFactory()
        response = list_view(rf.get("/"))
        self.assertEqual(json.loads(response.content), [1, 2])
        # second call is served from the cache and must not crash on the
        # non-dict body
        response2 = list_view(rf.get("/"))
        self.assertEqual(response2.status_code, 200)
        self.assertEqual(json.loads(response2.content), [1, 2])
        self.assertEqual(len(calls), 1)

    def test_cache_response_non_json_passes_through(self):
        from django.http import HttpResponse
        from django.test import RequestFactory
        from vvp_app_server.cache_utils import cache_response

        @cache_response(lambda req: "non_json_key", 60)
        def binary_view(request):
            return HttpResponse(b"\x89PNG", content_type="image/png")

        rf = RequestFactory()
        request = rf.get("/")
        response = binary_view(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"\x89PNG")


class TiktokHelperTest(TestCase):
    @patch("proxycache.services.tiktok_feed.requests.post")
    @patch.dict(
        os.environ,
        {
            "TIKTOK_CLIENT_KEY": "k",
            "TIKTOK_CLIENT_SECRET": "s",
            "TIKTOK_REFRESH_TOKEN": "rt",
        },
    )
    def test_refresh_tiktok_token_from_env(self, mock_post):
        mock_post.return_value.json.return_value = {
            "access_token": "acc",
            "refresh_token": "ref",
            "expires_in": 3600,
        }
        from proxycache.services.tiktok_feed import refreshTiktokToken

        access, refresh, expires = refreshTiktokToken()
        self.assertEqual(access, "acc")
        self.assertEqual(refresh, "ref")
        self.assertEqual(expires, 3600)

    @patch("proxycache.services.tiktok_feed.requests.post")
    @patch.dict(os.environ, {"TIKTOK_CLIENT_KEY": "k", "TIKTOK_CLIENT_SECRET": "s"})
    def test_get_tiktok_token_creates_record_when_none_exists(self, mock_post):
        mock_post.return_value.json.return_value = {
            "access_token": "new_acc",
            "refresh_token": "new_ref",
            "expires_in": 3600,
        }
        from proxycache.models import TiktokToken
        from proxycache.services.tiktok_feed import getTiktokToken

        TiktokToken.objects.all().delete()
        with patch.dict(os.environ, {"TIKTOK_REFRESH_TOKEN": "rt"}):
            token = getTiktokToken()
        self.assertEqual(token, "new_acc")
        self.assertTrue(TiktokToken.objects.exists())

    @patch("proxycache.services.tiktok_feed.requests.post")
    @patch.dict(os.environ, {"TIKTOK_CLIENT_KEY": "k", "TIKTOK_CLIENT_SECRET": "s"})
    def test_get_tiktok_token_refreshes_expired_token(self, mock_post):
        from datetime import timedelta
        from django.utils.timezone import now
        from proxycache.models import TiktokToken
        from proxycache.services.tiktok_feed import getTiktokToken

        TiktokToken.objects.all().delete()
        TiktokToken.objects.create(
            token="old_token", refresh_token="old_ref", expires_in=1
        )
        # auto_now ignores date in create(); use update() to set it in the past
        TiktokToken.objects.update(date=now() - timedelta(seconds=60))
        mock_post.return_value.json.return_value = {
            "access_token": "refreshed",
            "refresh_token": "new_ref",
            "expires_in": 3600,
        }
        token = getTiktokToken()
        self.assertEqual(token, "refreshed")


class BlueskyFeedAccountTest(TestCase):
    def setUp(self):
        self.client = Client()

    @patch("proxycache.services.bluesky_feed.Client")
    def test_default_account_uses_vvp_env(self, mock_client_cls):
        mock_client = MagicMock()
        mock_client_cls.return_value = mock_client
        mock_client.com.atproto.identity.resolve_handle.return_value = MagicMock(
            did="did:vvp"
        )
        mock_client.app.bsky.feed.get_author_feed.return_value = MagicMock(
            feed=[], cursor=None
        )
        with patch.dict(
            os.environ, {"BSKY_HANDLE": "vvp.bsky.social", "BSKY_PWD": "vvp_pass"}
        ):  # nosec
            response = self.client.get("/proxy/blueskyFeed")
        self.assertEqual(response.status_code, 200)
        mock_client.login.assert_called_once_with("vvp.bsky.social", "vvp_pass")

    @patch("proxycache.services.bluesky_feed.Client")
    def test_pruefpunkt_account_uses_pruefpunkt_env(self, mock_client_cls):
        mock_client = MagicMock()
        mock_client_cls.return_value = mock_client
        mock_client.com.atproto.identity.resolve_handle.return_value = MagicMock(
            did="did:pp"
        )
        mock_client.app.bsky.feed.get_author_feed.return_value = MagicMock(
            feed=[], cursor=None
        )
        with patch.dict(
            os.environ,
            {
                "BSKY_HANDLE_PRUEFPUNKT": "pp.bsky.social",
                "BSKY_PWD_PRUEFPUNKT": "pp_pass",
            },
        ):  # nosec
            response = self.client.get(
                "/proxy/blueskyFeed?account=pruefpunkt&cachebust=pp"
            )
        self.assertEqual(response.status_code, 200)
        mock_client.login.assert_called_once_with("pp.bsky.social", "pp_pass")

    @patch("proxycache.services.bluesky_feed.Client")
    def test_bot_account_uses_bot_env(self, mock_client_cls):
        mock_client = MagicMock()
        mock_client_cls.return_value = mock_client
        mock_client.com.atproto.identity.resolve_handle.return_value = MagicMock(
            did="did:bot"
        )
        mock_client.app.bsky.feed.get_author_feed.return_value = MagicMock(
            feed=[], cursor=None
        )
        with patch.dict(
            os.environ,
            {"BSKY_BOT_HANDLE": "bot.bsky.social", "BSKY_BOT_PWD": "bot_pass"},
        ):  # nosec
            response = self.client.get("/proxy/blueskyFeed?account=bot&cachebust=bot")
        self.assertEqual(response.status_code, 200)
        mock_client.login.assert_called_once_with("bot.bsky.social", "bot_pass")

    def test_invalid_account_returns_400(self):
        response = self.client.get("/proxy/blueskyFeed?account=unknown&cachebust=inv")
        self.assertEqual(response.status_code, 400)


PODCAST_FEED_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:content="http://purl.org/rss/1.0/modules/content/" version="2.0">
  <channel>
    <title>Volksverpetzer - der Podcast</title>
    <image>
      <url>https://example.com/channel.png</url>
    </image>
    <item>
      <title>Folge 24: Testfolge</title>
      <description>Beschreibung der Folge.
</description>
      <pubDate>Fri, 26 Jun 2026 04:00:00 +0000</pubDate>
      <link>https://volksverpetzer.podigee.io/25-folge-24</link>
      <guid isPermaLink="false">abc123</guid>
      <content:encoded>
        <![CDATA[
<p>Beschreibung der Folge.</p>
<p>Quellen: <a href="https://example.com/quelle">https://example.com/quelle</a></p>
<p>Outro
Spenden: <a href="https://example.com/spenden">https://example.com/spenden</a>
App: <a href="https://example.com/app">https://example.com/app</a></p>]]>
      </content:encoded>
      <itunes:image href="https://example.com/episode.png"/>
      <enclosure url="https://audio.example.com/ep24.mp3" type="audio/mpeg" length="1"/>
      <itunes:duration>3539</itunes:duration>
    </item>
    <item>
      <title>Folge ohne Audio</title>
      <guid>no-audio</guid>
    </item>
    <item>
      <title>Folge mit HH:MM:SS Dauer</title>
      <guid>hms</guid>
      <enclosure url="https://audio.example.com/ep23.mp3" type="audio/mpeg" length="1"/>
      <itunes:duration>01:02:03</itunes:duration>
    </item>
  </channel>
</rss>
"""


class PodcastFeedTest(TestCase):
    c = Client(enforce_csrf_checks=True)

    def setUp(self):
        # The endpoint uses a constant cache key, so cached responses would
        # leak between tests without an explicit clear.
        from django.core.cache import cache

        cache.clear()

    def test_parse_podcast_feed(self):
        from proxycache.services.podcast_feed import parse_podcast_feed

        episodes = parse_podcast_feed(PODCAST_FEED_XML)
        # Episode without an enclosure is dropped
        self.assertEqual(len(episodes), 2)
        first = episodes[0]
        self.assertEqual(first["id"], "abc123")
        self.assertEqual(first["title"], "Folge 24: Testfolge")
        self.assertEqual(first["description"], "Beschreibung der Folge.")
        # Full show notes from content:encoded; newlines inside a paragraph
        # become <br>, the ones between blocks are kept as they are.
        self.assertEqual(
            first["content_html"],
            "<p>Beschreibung der Folge.</p>\n"
            '<p>Quellen: <a href="https://example.com/quelle">'
            "https://example.com/quelle</a></p>\n"
            "<p>Outro<br>"
            'Spenden: <a href="https://example.com/spenden">'
            "https://example.com/spenden</a><br>"
            'App: <a href="https://example.com/app">'
            "https://example.com/app</a></p>",
        )
        self.assertEqual(first["published_at"], "2026-06-26T04:00:00+00:00")
        self.assertEqual(first["link"], "https://volksverpetzer.podigee.io/25-folge-24")
        self.assertEqual(first["audio_url"], "https://audio.example.com/ep24.mp3")
        self.assertEqual(first["image_url"], "https://example.com/episode.png")
        self.assertEqual(first["duration"], 3539)
        # HH:MM:SS duration and channel image fallback
        second = episodes[1]
        self.assertEqual(second["duration"], 3723)
        self.assertEqual(second["image_url"], "https://example.com/channel.png")
        # No content:encoded: the app falls back to the plain description
        self.assertIsNone(second["content_html"])

    def test_content_html_keeps_blank_lines(self):
        from proxycache.services.podcast_feed import _content_html

        # Between blocks the whitespace is left exactly as it is
        self.assertEqual(_content_html("<p>a</p>\n\n<p>b</p>"), "<p>a</p>\n\n<p>b</p>")
        # Inside a paragraph each newline is one <br>, so a blank line stays
        self.assertEqual(_content_html("<p>a\n\nb\r\nc</p>"), "<p>a<br><br>b<br>c</p>")
        # A newline after an inline tag is inside the paragraph too
        self.assertEqual(
            _content_html('<p><a href="x">x</a>\nApp</p>'),
            '<p><a href="x">x</a><br>App</p>',
        )
        self.assertIsNone(_content_html("  \n "))
        self.assertIsNone(_content_html(None))

    def test_parse_html_description_without_content_encoded(self):
        from proxycache.services.podcast_feed import parse_podcast_feed

        # Spotify for Creators (anchor.fm, the Mimikama feed) has no
        # content:encoded and puts the show notes as HTML into <description>.
        xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" version="2.0">
  <channel>
    <item>
      <title>#54 Tommentar der Woche</title>
      <description><![CDATA[<p>Erwin &amp; der ORF.</p><p>Newsletter<br><a href="https://example.com/nl">https://example.com/nl</a></p><p></p>
]]></description>
      <guid>anchor-1</guid>
      <enclosure url="https://audio.example.com/ep54.mp3" type="audio/mpeg" length="1"/>
    </item>
  </channel>
</rss>
"""
        episode = parse_podcast_feed(xml)[0]
        # The HTML becomes the show notes for the episode screen ...
        self.assertEqual(
            episode["content_html"],
            '<p>Erwin &amp; der ORF.</p><p>Newsletter<br><a href="https://example.com/nl">'
            "https://example.com/nl</a></p><p></p>",
        )
        # ... and the card gets the same text without tags or entities.
        self.assertEqual(
            episode["description"],
            "Erwin & der ORF.\n\nNewsletter\nhttps://example.com/nl",
        )

    def test_html_to_text_line_breaks(self):
        from proxycache.services.podcast_feed import _html_to_text

        # Every form of <br>, attributes included, becomes a line break
        self.assertEqual(
            _html_to_text('<p>a<br>b<br/>c<br />d<BR class="x">e</p>'),
            "a\nb\nc\nd\ne",
        )

    def test_plain_description_with_angle_bracket_is_left_alone(self):
        from proxycache.services.podcast_feed import parse_podcast_feed

        # Without content:encoded the description is checked for HTML; plain
        # text with "<" and ">" in it (here "<b und c>", which looks like a
        # <b> tag with attributes) must stay plain text.
        xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <item>
      <title>Folge</title>
      <description>Preis &lt; 5 Euro, a&lt;b und c&gt;d.</description>
      <enclosure url="https://audio.example.com/ep.mp3" type="audio/mpeg" length="1"/>
    </item>
  </channel>
</rss>
"""
        episode = parse_podcast_feed(xml)[0]
        self.assertEqual(episode["description"], "Preis < 5 Euro, a<b und c>d.")
        self.assertIsNone(episode["content_html"])

    def test_html_detection(self):
        from proxycache.services.podcast_feed import _HTML_TAG

        for html in ("<p>a</p>", "a<br>b", "a<br/>b", "a<br />b", '<a href="x">x</a>'):
            self.assertIsNotNone(_HTML_TAG.search(html), html)
        for text in ("a<b und c>d", "a < b", "<p und q>", "x<i"):
            self.assertIsNone(_HTML_TAG.search(text), text)

    def test_parse_naive_pubdate_is_treated_as_utc(self):
        from proxycache.services.podcast_feed import parse_podcast_feed

        # RFC 2822 "-0000" produces a naive datetime in parsedate_to_datetime;
        # the parser must emit it with an explicit UTC offset so the app never
        # interprets it as device-local time.
        xml = PODCAST_FEED_XML.replace(b"+0000", b"-0000")
        episodes = parse_podcast_feed(xml)
        self.assertEqual(episodes[0]["published_at"], "2026-06-26T04:00:00+00:00")

    def test_parse_duration_rejects_garbage(self):
        from proxycache.services.podcast_feed import _parse_duration

        self.assertEqual(_parse_duration("3539"), 3539)
        self.assertEqual(_parse_duration("01:02:03"), 3723)
        self.assertIsNone(_parse_duration("-5"))
        self.assertIsNone(_parse_duration("1:2:3:4"))
        self.assertIsNone(_parse_duration("abc"))
        self.assertIsNone(_parse_duration(""))
        self.assertIsNone(_parse_duration(None))

    @patch("proxycache.services.podcast_feed.requests.get")
    def test_podcast_feed_endpoint(self, mock_get):
        mock_get.return_value.content = PODCAST_FEED_XML
        response = self.c.get("/proxy/podcastFeed")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(len(body["episodes"]), 2)
        self.assertEqual(body["episodes"][0]["id"], "abc123")
        mock_get.assert_called_once()
        self.assertEqual(
            mock_get.call_args[0][0], "https://volksverpetzer.podigee.io/feed/mp3"
        )
        self.assertIn("timeout", mock_get.call_args[1])

    @patch("proxycache.services.podcast_feed.requests.get")
    def test_podcast_feed_url_env_override(self, mock_get):
        mock_get.return_value.content = PODCAST_FEED_XML
        with patch.dict(
            os.environ, {"PODCAST_FEED_URL": "https://example.com/other-feed"}
        ):
            response = self.c.get("/proxy/podcastFeed")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_get.call_args[0][0], "https://example.com/other-feed")

    def test_get_feed_url_whitespace_falls_back_to_default(self):
        from proxycache.services.podcast_feed import DEFAULT_FEED_URL, get_feed_url

        with patch.dict(os.environ, {"PODCAST_FEED_URL": "   "}):
            self.assertEqual(get_feed_url(), DEFAULT_FEED_URL)
        with patch.dict(os.environ, {"PODCAST_FEED_URL": ""}):
            self.assertEqual(get_feed_url(), DEFAULT_FEED_URL)

    @patch("proxycache.services.podcast_feed.requests.get")
    def test_podcast_feed_is_cached_and_ignores_query_strings(self, mock_get):
        mock_get.return_value.content = PODCAST_FEED_XML
        first = self.c.get("/proxy/podcastFeed")
        second = self.c.get("/proxy/podcastFeed?bust=1")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json(), second.json())
        # Constant cache key: a query string must not bypass the cache
        mock_get.assert_called_once()

    @patch("proxycache.services.podcast_feed.requests.get")
    def test_podcast_feed_upstream_error_returns_502(self, mock_get):
        mock_get.side_effect = requests.exceptions.ConnectionError("down")
        response = self.c.get("/proxy/podcastFeed")
        self.assertEqual(response.status_code, 502)

    @patch("proxycache.services.podcast_feed.requests.get")
    def test_podcast_feed_malformed_xml_returns_502(self, mock_get):
        mock_get.return_value.content = b"<html>Podigee error page</html><oops"
        response = self.c.get("/proxy/podcastFeed")
        self.assertEqual(response.status_code, 502)

    @patch("proxycache.services.podcast_feed.requests.get")
    def test_podcast_feed_error_is_not_cached(self, mock_get):
        mock_get.side_effect = requests.exceptions.ConnectionError("down")
        self.assertEqual(self.c.get("/proxy/podcastFeed").status_code, 502)
        # Upstream recovers: the next request must fetch fresh data instead of
        # replaying the failure.
        mock_get.side_effect = None
        mock_get.return_value.content = PODCAST_FEED_XML
        response = self.c.get("/proxy/podcastFeed")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["episodes"]), 2)


class AnalyticsLazyImportTest(TestCase):
    @patch("proxycache.services.analytics.time.time", return_value=1_704_067_200.0)
    @patch("proxycache.services.analytics.requests.get")
    def test_get_post_age_parses_wordpress_date_gmt_as_utc(self, mock_get, _now):
        from proxycache.services.analytics import get_post_age

        # 1_704_067_200 is 2024-01-01T00:00:00Z; published 5000 s earlier.
        for date_gmt in (
            "2023-12-31T22:36:40",  # WordPress: naive, in UTC
            "2023-12-31T22:36:40Z",
            "2023-12-31T23:36:40+01:00",
        ):
            with self.subTest(date_gmt=date_gmt):
                mock_get.return_value = MagicMock(
                    status_code=200,
                    text="[...]",
                    json=lambda d=date_gmt: [{"date_gmt": d}],
                )
                self.assertEqual(get_post_age("/some-post/"), 5000)

    def test_url_loading_does_not_import_heavy_libraries(self):
        # Every process (Gunicorn and the qcluster worker) loads the URLconf;
        # geopandas/pandas/matplotlib must only load when /map renders.
        import subprocess  # nosec B404
        import sys

        code = (
            "import os, sys, django;"
            "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'vvp_app_server.settings');"
            "django.setup();"
            "from django.urls import get_resolver; get_resolver().url_patterns;"
            "heavy = ('geopandas', 'pandas', 'matplotlib', 'shapely');"
            "print('heavy=' + ','.join(m for m in heavy if m in sys.modules))"
        )
        result = subprocess.run(  # nosec B603
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=True,
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        )
        self.assertEqual(result.stdout.strip().splitlines()[-1], "heavy=")


class MirroredReelTest(TestCase):
    def test_mirrored_reel_unique_per_account(self):
        MirroredReel.objects.create(
            account="volksverpetzer", post_id="1", path="reels/volksverpetzer/1.mp4"
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            MirroredReel.objects.create(account="volksverpetzer", post_id="1", path="x")
        MirroredReel.objects.create(
            account="pruefpunkt", post_id="1", path="reels/pruefpunkt/1.mp4"
        )
        self.assertEqual(MirroredReel.objects.count(), 2)


VIDEO_ENV = {
    "BUNNY_VIDEO_STORAGE_ZONE": "vvp-video",
    "BUNNY_VIDEO_STORAGE_HOST": "storage.bunnycdn.com",
    "BUNNY_VIDEO_STORAGE_KEY": "test-key",  # nosec B105
    "BUNNY_VIDEO_PUBLIC_URL": "https://vvp-video.b-cdn.net",
}


class VideoStorageTest(TestCase):
    def test_configured_false_when_any_env_missing(self):
        from proxycache.services import video_storage

        for missing in VIDEO_ENV:
            env = {**VIDEO_ENV, missing: " "}
            with patch.dict(os.environ, env):
                self.assertFalse(video_storage.video_storage_configured(), missing)

    def test_configured_true_when_all_set(self):
        from proxycache.services import video_storage

        with patch.dict(os.environ, VIDEO_ENV):
            self.assertTrue(video_storage.video_storage_configured())

    def test_status_log_says_on_when_all_set(self):
        from proxycache.services import video_storage

        with patch.dict(os.environ, VIDEO_ENV):
            with self.assertLogs("proxycache.services.video_storage", "INFO") as logs:
                video_storage.log_video_storage_status()
        self.assertEqual(len(logs.output), 1)
        self.assertIn("Reel copying is on", logs.output[0])
        self.assertNotIn(VIDEO_ENV["BUNNY_VIDEO_STORAGE_KEY"], logs.output[0])

    def test_status_log_names_missing_vars_without_values(self):
        from proxycache.services import video_storage

        env = {
            **VIDEO_ENV,
            "BUNNY_VIDEO_STORAGE_HOST": " ",
            "BUNNY_VIDEO_PUBLIC_URL": "",
        }
        with patch.dict(os.environ, env):
            with self.assertLogs("proxycache.services.video_storage", "INFO") as logs:
                video_storage.log_video_storage_status()
        self.assertEqual(len(logs.output), 1)
        line = logs.output[0]
        self.assertIn("Reel copying is off", line)
        self.assertIn("BUNNY_VIDEO_STORAGE_HOST", line)
        self.assertIn("BUNNY_VIDEO_PUBLIC_URL", line)
        self.assertNotIn("BUNNY_VIDEO_STORAGE_ZONE", line)
        self.assertNotIn(VIDEO_ENV["BUNNY_VIDEO_STORAGE_KEY"], line)

    def test_app_ready_logs_status(self):
        from django.apps import apps

        with patch(
            "proxycache.services.video_storage.log_video_storage_status"
        ) as log_status:
            apps.get_app_config("proxycache").ready()
        log_status.assert_called_once_with()

    def test_reel_path_and_url(self):
        from proxycache.services import video_storage

        path = video_storage.reel_path("pruefpunkt", "179")
        self.assertEqual(path, "reels/pruefpunkt/179.mp4")
        with patch.dict(os.environ, VIDEO_ENV):
            self.assertEqual(
                video_storage.reel_public_url(path),
                "https://vvp-video.b-cdn.net/reels/pruefpunkt/179.mp4",
            )

    @patch("proxycache.services.video_storage.requests")
    def test_upload_streams_to_bunny(self, mock_requests):
        from proxycache.services import video_storage

        mock_requests.RequestException = requests.RequestException
        source = mock_requests.get.return_value.__enter__.return_value
        source.iter_content.return_value = iter([b"a", b"b"])
        mock_requests.put.return_value.status_code = 201
        with patch.dict(os.environ, VIDEO_ENV):
            ok = video_storage.upload_reel(
                "https://scontent.cdninstagram.com/v.mp4?oe=1",
                "reels/pruefpunkt/179.mp4",
            )
        self.assertTrue(ok)
        self.assertTrue(mock_requests.get.call_args.kwargs["stream"])
        put = mock_requests.put.call_args
        self.assertEqual(
            put.args[0],
            "https://storage.bunnycdn.com/vvp-video/reels/pruefpunkt/179.mp4",
        )
        self.assertEqual(put.kwargs["headers"]["AccessKey"], "test-key")
        self.assertNotIsInstance(put.kwargs["data"], bytes)

    @patch("proxycache.services.video_storage.requests")
    def test_upload_returns_false_on_source_error(self, mock_requests):
        from proxycache.services import video_storage

        mock_requests.RequestException = requests.RequestException
        mock_requests.get.side_effect = requests.ConnectionError("boom")
        with patch.dict(os.environ, VIDEO_ENV):
            self.assertFalse(video_storage.upload_reel("https://x/v.mp4", "p.mp4"))
        mock_requests.put.assert_not_called()

    @patch("proxycache.services.video_storage.requests")
    def test_upload_returns_false_on_bunny_5xx(self, mock_requests):
        from proxycache.services import video_storage

        mock_requests.RequestException = requests.RequestException
        source = mock_requests.get.return_value.__enter__.return_value
        source.iter_content.return_value = iter([b"a"])
        mock_requests.put.return_value.status_code = 503
        with patch.dict(os.environ, VIDEO_ENV):
            self.assertFalse(video_storage.upload_reel("https://x/v.mp4", "p.mp4"))


def _reel(post_id: str, media_type: str = "VIDEO") -> dict:
    return {
        "id": post_id,
        "media_type": media_type,
        "media_url": f"https://scontent.cdninstagram.com/{post_id}.mp4?oe=1",
        "thumbnail_url": f"https://scontent.cdninstagram.com/{post_id}.jpg",
    }


@patch("proxycache.services.insta_feed.video_storage_configured", return_value=True)
@patch("proxycache.services.insta_feed.upload_reel")
@patch.dict(os.environ, VIDEO_ENV)
class AttachReelVideoUrlsTest(TestCase):
    def setUp(self):
        # instaFeed/instaById cache responses in both layers (cache_response).
        from django.core.cache import caches

        caches["default"].clear()
        caches["persistent"].clear()

    def _attach(self, posts):
        from proxycache.services.insta_feed import attach_reel_video_urls

        return attach_reel_video_urls(posts, "volksverpetzer")

    def test_attach_skips_when_not_configured(self, mock_upload, mock_configured):
        mock_configured.return_value = False
        posts = self._attach([_reel("10")])
        self.assertNotIn("video_url", posts[0])
        mock_upload.assert_not_called()

    def test_attach_uses_existing_record(self, mock_upload, _configured):
        MirroredReel.objects.create(
            account="volksverpetzer", post_id="10", path="reels/volksverpetzer/10.mp4"
        )
        posts = self._attach([_reel("10")])
        self.assertEqual(
            posts[0]["video_url"],
            "https://vvp-video.b-cdn.net/reels/volksverpetzer/10.mp4",
        )
        mock_upload.assert_not_called()

    def test_attach_uploads_new_reel_and_records_it(self, mock_upload, _configured):
        mock_upload.return_value = True
        posts = self._attach([_reel("11")])
        mock_upload.assert_called_once_with(
            "https://scontent.cdninstagram.com/11.mp4?oe=1",
            "reels/volksverpetzer/11.mp4",
            deadline=ANY,
        )
        self.assertTrue(
            MirroredReel.objects.filter(account="volksverpetzer", post_id="11").exists()
        )
        self.assertEqual(
            posts[0]["video_url"],
            "https://vvp-video.b-cdn.net/reels/volksverpetzer/11.mp4",
        )

    def test_attach_failed_upload_leaves_no_url(self, mock_upload, _configured):
        mock_upload.return_value = False
        posts = self._attach([_reel("12")])
        self.assertNotIn("video_url", posts[0])
        self.assertFalse(MirroredReel.objects.exists())

    def test_attach_caps_uploads_per_request(self, mock_upload, _configured):
        mock_upload.return_value = True
        posts = self._attach([_reel(str(i)) for i in range(5)])
        self.assertEqual(mock_upload.call_count, 3)
        self.assertEqual(sum("video_url" in p for p in posts), 3)

    def test_attach_ignores_images(self, mock_upload, _configured):
        posts = self._attach([_reel("1", "IMAGE"), _reel("2", "CAROUSEL_ALBUM")])
        mock_upload.assert_not_called()
        self.assertFalse(any("video_url" in p for p in posts))

    @patch("proxycache.services.insta_feed.refreshInstaToken")
    @patch("proxycache.services.insta_feed.requests.get")
    def test_insta_feed_adds_video_url_before_proxying(
        self, mock_get, mock_refresh, mock_upload, _configured
    ):
        mock_upload.return_value = True
        mock_get.return_value.json.return_value = {"data": [_reel("13")]}
        mock_refresh.return_value = ("dummy_token", 3600)  # nosec
        InstaToken.objects.create(token="dummy_token", expires_in=3600)  # nosec
        response = Client().get("/proxy/instaFeed")
        self.assertEqual(response.status_code, 200)
        post = response.json()["data"][0]
        self.assertEqual(
            post["video_url"],
            "https://vvp-video.b-cdn.net/reels/volksverpetzer/13.mp4",
        )
        self.assertIn("/proxy/media_url", post["media_url"])
        self.assertEqual(
            mock_upload.call_args.args[0],
            "https://scontent.cdninstagram.com/13.mp4?oe=1",
        )

    @patch("proxycache.services.insta_feed.refreshInstaToken")
    @patch("proxycache.services.insta_feed.requests.get")
    def test_insta_by_id_adds_video_url(
        self, mock_get, mock_refresh, mock_upload, _configured
    ):
        MirroredReel.objects.create(
            account="volksverpetzer", post_id="14", path="reels/volksverpetzer/14.mp4"
        )
        mock_get.return_value.json.return_value = _reel("14")
        mock_refresh.return_value = ("dummy_token", 3600)  # nosec
        InstaToken.objects.create(token="dummy_token", expires_in=3600)  # nosec
        response = Client().get("/proxy/instaById/14")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["video_url"],
            "https://vvp-video.b-cdn.net/reels/volksverpetzer/14.mp4",
        )

    def test_attach_failed_upload_is_recorded(self, mock_upload, _configured):
        mock_upload.return_value = False
        self._attach([_reel("20")])
        self._attach([_reel("20")])
        # The second build waits instead of trying again.
        self.assertEqual(mock_upload.call_count, 1)
        failure = ReelCopyFailure.objects.get(account="volksverpetzer", post_id="20")
        self.assertEqual(failure.failures, 1)

    def test_attach_retries_after_backoff(self, mock_upload, _configured):
        from django.utils.timezone import now

        ReelCopyFailure.objects.create(
            account="volksverpetzer",
            post_id="21",
            failures=2,
            last_failed_at=now() - timedelta(minutes=21),
        )
        mock_upload.return_value = False
        self._attach([_reel("21")])
        mock_upload.assert_called_once()
        self.assertEqual(ReelCopyFailure.objects.get(post_id="21").failures, 3)

    def test_attach_waiting_reel_takes_no_upload_slot(self, mock_upload, _configured):
        from django.utils.timezone import now

        ReelCopyFailure.objects.create(
            account="volksverpetzer", post_id="0", failures=1, last_failed_at=now()
        )
        mock_upload.return_value = True
        posts = self._attach([_reel(str(i)) for i in range(4)])
        self.assertEqual(
            [upload.args[1] for upload in mock_upload.call_args_list],
            [f"reels/volksverpetzer/{i}.mp4" for i in (1, 2, 3)],
        )
        self.assertNotIn("video_url", posts[0])

    def test_attach_success_clears_failures(self, mock_upload, _configured):
        from django.utils.timezone import now

        ReelCopyFailure.objects.create(
            account="volksverpetzer",
            post_id="22",
            failures=1,
            last_failed_at=now() - timedelta(hours=1),
        )
        mock_upload.return_value = True
        posts = self._attach([_reel("22")])
        self.assertIn("video_url", posts[0])
        self.assertFalse(ReelCopyFailure.objects.exists())

    def test_attach_survives_db_error_after_upload(self, mock_upload, _configured):
        from django.db import DatabaseError

        mock_upload.return_value = True
        with patch(
            "proxycache.services.insta_feed.MirroredReel.objects.create",
            side_effect=DatabaseError("connection lost"),
        ):
            with self.assertLogs("proxycache.services.insta_feed", "ERROR"):
                posts = self._attach([_reel("23")])
        self.assertEqual(
            posts[0]["video_url"],
            "https://vvp-video.b-cdn.net/reels/volksverpetzer/23.mp4",
        )

    def test_attach_survives_db_error_recording_failure(self, mock_upload, _configured):
        from django.db import DatabaseError

        mock_upload.return_value = False
        with patch(
            "proxycache.services.insta_feed.ReelCopyFailure.objects.create",
            side_effect=DatabaseError("connection lost"),
        ):
            with self.assertLogs("proxycache.services.insta_feed", "ERROR"):
                posts = self._attach([_reel("24")])
        self.assertNotIn("video_url", posts[0])

    @patch("proxycache.services.insta_feed.refreshInstaToken")
    @patch("proxycache.services.insta_feed.requests.get")
    def test_insta_by_id_copies_with_short_deadline(
        self, mock_get, mock_refresh, mock_upload, _configured
    ):
        from proxycache.services.insta_feed import REEL_BY_ID_DEADLINE_SECONDS

        mock_upload.return_value = False
        mock_get.return_value.json.return_value = _reel("25")
        mock_refresh.return_value = ("dummy_token", 3600)  # nosec
        InstaToken.objects.create(token="dummy_token", expires_in=3600)  # nosec
        before = time.monotonic()
        response = Client().get("/proxy/instaById/25")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("video_url", response.json())
        deadline = mock_upload.call_args.kwargs["deadline"]
        self.assertLessEqual(deadline, time.monotonic() + REEL_BY_ID_DEADLINE_SECONDS)
        self.assertGreaterEqual(deadline, before + REEL_BY_ID_DEADLINE_SECONDS)
        # It failed before the deadline: a real failure, so it counts.
        self.assertEqual(ReelCopyFailure.objects.get(post_id="25").failures, 1)

    @patch("proxycache.services.insta_feed.time.monotonic")
    def test_attach_can_skip_recording_deadline_aborts(
        self, mock_monotonic, mock_upload, _configured
    ):
        from proxycache.services.insta_feed import attach_reel_video_urls

        mock_upload.return_value = False
        # Start, time budget check, check after the failed upload: past the
        # 8 s deadline, so the upload was cut off there.
        mock_monotonic.side_effect = [0, 0, 9]
        attach_reel_video_urls(
            [_reel("26")],
            "volksverpetzer",
            deadline_seconds=8,
            record_deadline_aborts=False,
        )
        mock_upload.assert_called_once()
        self.assertFalse(ReelCopyFailure.objects.exists())

    def test_attach_drops_failures_of_copied_reels(self, mock_upload, _configured):
        from django.utils.timezone import now

        MirroredReel.objects.create(
            account="volksverpetzer", post_id="28", path="reels/volksverpetzer/28.mp4"
        )
        ReelCopyFailure.objects.create(
            account="volksverpetzer", post_id="28", failures=2, last_failed_at=now()
        )
        posts = self._attach([_reel("28")])
        self.assertIn("video_url", posts[0])
        self.assertFalse(ReelCopyFailure.objects.exists())
        mock_upload.assert_not_called()

    def test_attach_survives_db_error_reading_failures(self, mock_upload, _configured):
        from django.db import DatabaseError

        mock_upload.return_value = True
        with patch(
            "proxycache.services.insta_feed.ReelCopyFailure.objects.filter",
            side_effect=DatabaseError("connection lost"),
        ):
            with self.assertLogs("proxycache.services.insta_feed", "ERROR"):
                posts = self._attach([_reel("27")])
        self.assertIn("video_url", posts[0])

    def test_reel_retry_delay_doubles_up_to_max(self, _upload, _configured):
        from proxycache.services.insta_feed import (
            REEL_RETRY_MAX,
            reel_retry_delay,
        )

        self.assertEqual(reel_retry_delay(0), timedelta(0))
        self.assertEqual(reel_retry_delay(1), timedelta(minutes=10))
        self.assertEqual(reel_retry_delay(3), timedelta(minutes=40))
        self.assertEqual(reel_retry_delay(1000), REEL_RETRY_MAX)


class ReelUploadLimitsTest(TestCase):
    def _prepared(self, body):
        return requests.Request(
            "PUT", "https://storage.bunnycdn.com/z/p.mp4", data=body
        ).prepare()

    def test_upload_body_with_known_length_is_not_chunked(self):
        from proxycache.services.video_storage import _upload_body

        source = MagicMock()
        source.headers = {"Content-Length": "4"}
        source.iter_content.return_value = iter([b"ab", b"cd"])
        prepared = self._prepared(_upload_body(source, deadline=None))
        self.assertEqual(prepared.headers.get("Content-Length"), "4")
        self.assertNotIn("Transfer-Encoding", prepared.headers)
        self.assertEqual(b"".join(prepared.body), b"abcd")

    def test_upload_body_without_length_is_chunked(self):
        from proxycache.services.video_storage import _upload_body

        source = MagicMock()
        source.headers = {}
        source.iter_content.return_value = iter([b"ab"])
        prepared = self._prepared(_upload_body(source, deadline=None))
        self.assertEqual(prepared.headers.get("Transfer-Encoding"), "chunked")
        self.assertNotIn("Content-Length", prepared.headers)

    @patch("proxycache.services.video_storage.time.monotonic")
    @patch("proxycache.services.video_storage.requests.put")
    @patch("proxycache.services.video_storage.requests.get")
    def test_upload_aborts_past_deadline(self, mock_get, mock_put, mock_monotonic):
        from proxycache.services import video_storage

        source = mock_get.return_value.__enter__.return_value
        source.headers = {}
        source.iter_content.return_value = iter([b"a", b"b", b"c"])
        # Before the download, watchdog, upload timeouts, first chunk.
        mock_monotonic.side_effect = [10, 99, 99, 99]

        def consume(*_args, **kwargs):
            list(kwargs["data"])
            return MagicMock(status_code=201)

        mock_put.side_effect = consume
        with patch.dict(os.environ, VIDEO_ENV):
            ok = video_storage.upload_reel("https://x/v.mp4", "p.mp4", deadline=50)
        self.assertFalse(ok)

    @patch("proxycache.services.video_storage.requests.put")
    @patch("proxycache.services.video_storage.requests.get")
    def test_download_timeouts_are_capped_by_deadline(self, mock_get, mock_put):
        """Before the headers arrive no watchdog runs yet, so the GET's own
        timeouts must not outlast the deadline."""
        from proxycache.services import video_storage

        source = mock_get.return_value.__enter__.return_value
        source.headers = {}
        source.iter_content.return_value = iter([b"a"])
        mock_put.return_value = MagicMock(status_code=201)
        with patch.dict(os.environ, VIDEO_ENV):
            video_storage.upload_reel(
                "https://x/v.mp4", "p.mp4", deadline=time.monotonic() + 3
            )
        connect, read = mock_get.call_args.kwargs["timeout"]
        self.assertLessEqual(connect, 3)
        self.assertLessEqual(read, 3)
        self.assertGreater(read, 2)

    @patch("proxycache.services.video_storage.requests.put")
    @patch("proxycache.services.video_storage.requests.get")
    def test_upload_timeouts_are_capped_by_deadline(self, mock_get, mock_put):
        """Once the body is sent, only the PUT's read timeout bounds the wait
        for Bunny's answer: it must not outlast the deadline either."""
        from proxycache.services import video_storage

        source = mock_get.return_value.__enter__.return_value
        source.headers = {}
        source.iter_content.return_value = iter([b"a"])
        mock_put.return_value = MagicMock(status_code=201)
        with patch.dict(os.environ, VIDEO_ENV):
            video_storage.upload_reel(
                "https://x/v.mp4", "p.mp4", deadline=time.monotonic() + 3
            )
        connect, read = mock_put.call_args.kwargs["timeout"]
        self.assertLessEqual(connect, 3)
        self.assertLessEqual(read, 3)
        self.assertGreater(read, 2)

    @patch("proxycache.services.video_storage.requests.put")
    @patch("proxycache.services.video_storage.requests.get")
    def test_no_download_once_deadline_passed(self, mock_get, mock_put):
        from proxycache.services import video_storage

        with patch.dict(os.environ, VIDEO_ENV):
            with self.assertLogs("proxycache.services.video_storage", "WARNING"):
                ok = video_storage.upload_reel(
                    "https://x/v.mp4", "p.mp4", deadline=time.monotonic() - 1
                )
        self.assertFalse(ok)
        mock_get.assert_not_called()
        mock_put.assert_not_called()

    @patch("proxycache.services.video_storage.requests.put")
    @patch("proxycache.services.video_storage.requests.get")
    def test_upload_gives_up_at_deadline_when_download_stalls(self, mock_get, mock_put):
        """A read that blocks (Meta stops sending mid-download) must not
        outlast the deadline by the 30 s read timeout."""
        import threading

        from proxycache.services import video_storage

        closed = threading.Event()

        class Raw:
            def shutdown(self):
                closed.set()

        class StallingSource:
            # Like a real socket on Linux: only shutting the socket down
            # wakes the blocked read, close() alone does not.
            headers = {}
            raw = Raw()

            def raise_for_status(self):
                pass

            def iter_content(self, _size):
                yield b"a"
                if not closed.wait(timeout=10):
                    raise AssertionError("read was never interrupted")
                raise requests.exceptions.ChunkedEncodingError("connection closed")

            def close(self):
                pass

        mock_get.return_value.__enter__.return_value = StallingSource()

        def consume(*_args, **kwargs):
            list(kwargs["data"])
            return MagicMock(status_code=201)

        mock_put.side_effect = consume
        started = time.monotonic()
        with patch.dict(os.environ, VIDEO_ENV):
            with self.assertLogs("proxycache.services.video_storage", "WARNING"):
                ok = video_storage.upload_reel(
                    "https://x/v.mp4", "p.mp4", deadline=started + 0.3
                )
        self.assertFalse(ok)
        self.assertTrue(closed.is_set())
        self.assertLess(time.monotonic() - started, 3)

    @patch("proxycache.services.insta_feed.video_storage_configured", return_value=True)
    @patch("proxycache.services.insta_feed.upload_reel")
    @patch("proxycache.services.insta_feed.time.monotonic")
    @patch.dict(os.environ, VIDEO_ENV)
    def test_attach_starts_no_upload_after_time_budget(
        self, mock_monotonic, mock_upload, _configured
    ):
        from proxycache.services.insta_feed import (
            REEL_BUILD_DEADLINE_SECONDS,
            REEL_UPLOAD_TIME_BUDGET_SECONDS,
            attach_reel_video_urls,
        )

        mock_upload.return_value = True
        # Start, check before 1st upload, check before 2nd upload (too late).
        # The deadline handed to the upload is start + the hard limit.
        mock_monotonic.side_effect = [0, 0, REEL_UPLOAD_TIME_BUDGET_SECONDS + 1]
        posts = attach_reel_video_urls([_reel("1"), _reel("2")], "volksverpetzer")
        self.assertEqual(mock_upload.call_count, 1)
        self.assertEqual(
            mock_upload.call_args.kwargs["deadline"],
            REEL_BUILD_DEADLINE_SECONDS,
        )
        self.assertIn("video_url", posts[0])
        self.assertNotIn("video_url", posts[1])
