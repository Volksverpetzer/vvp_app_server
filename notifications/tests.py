import json
import os
import time
from typing import Any
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import requests

from django.contrib.auth.models import User
from django.db import OperationalError
from django.http import HttpRequest
from django.test import Client, RequestFactory, TestCase, TransactionTestCase

from .models import NotificationDevice, PushMessageLog

example_post = {
    "post_id": 1234,
    "post": {
        "ID": 1,
        "post_author": "1",
        "post_date": "2018-11-06 14:19:18",
        "post_date_gmt": "2018-11-06 14:19:18",
        "post_content": "Welcome to WordPress. This is your first post. Edit or delete it, then start writing!",
        "post_title": "Test Notification!",
        "post_excerpt": "Test Notification successful",
        "post_status": "publish",
        "comment_status": "open",
        "ping_status": "open",
        "post_password": "",
        "post_name": "lokfuehrer-raus",
        "to_ping": "",
        "pinged": "",
        "post_modified": "2018-11-06 14:19:18",
        "post_modified_gmt": "2018-11-06 14:19:18",
        "post_content_filtered": "",
        "post_parent": 0,
        "guid": r"https:\/\/mydomain.dev\/?p=1",
        "menu_order": 0,
        "post_type": "post",
        "post_mime_type": "",
        "comment_count": "1",
        "filter": "raw",
    },
    "post_meta": {
        "key_0": ["0.00"],
        "key_1": ["0"],
        "key_2": ["1"],
        "key_3": ["148724528:1"],
        "key_4": ["10.00"],
        "key_5": ["a:0:{}"],
    },
    "post_thumbnail": r"https:\/\/mydomain.com\/images\/image.jpg",
    "post_permalink": r"https:\/\/www.volksverpetzer.de\/social-media\/lokfuehrer-raus\/",
    "taxonomies": {
        "category": {
            "uncategorized": {
                "term_id": 1,
                "name": "Uncategorized",
                "slug": "uncategorized",
                "term_group": 0,
                "term_taxonomy_id": 1,
                "taxonomy": "category",
                "description": "",
                "parent": 10,
                "count": 7,
                "filter": "raw",
            },
            "secondcat": {
                "term_id": 2,
                "name": "Second Cat",
                "slug": "secondcat",
                "term_group": 0,
                "term_taxonomy_id": 2,
                "taxonomy": "category",
                "description": "",
                "parent": 1,
                "count": 1,
                "filter": "raw",
            },
        }
    },
}

# Create your tests here.


class TestNotification(TestCase):
    # Client instance for requests with CSRF checks
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.c: Client

    def setUp(self):
        self.c = Client(enforce_csrf_checks=True)
        NotificationDevice.objects.create(
            expo_token="ExponentPushToken[WKgPMINOj-poMgtFJAJARh]",
            notification_new_post=True,
        )
        NotificationDevice.objects.create(
            expo_token="ExponentPushToken[t-_fyZOLWP9YfwRhepmL48]",
            notification_new_post=True,
            notification_new_fact_check=True,
        )

    def test_register_token_view(self):
        response = self.c.post(
            "/register",
            {
                "expo_token": "ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]",
                "settings": {
                    "new_post": {"value": False},
                    "new_fact_check": {"value": True},
                },
            },
            content_type="application/json",
        )
        exists = NotificationDevice.objects.filter(
            expo_token="ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]"
        ).exists()
        self.assertEqual(exists, True)
        self.assertEqual(response.status_code, 200)

    def test_send_notification(self):
        mock_post = {
            "link": "https://www.volksverpetzer.de/test/",
            "title": {"rendered": "Test"},
            "yoast_head_json": {},
        }
        found_response = MagicMock()
        found_response.json.return_value = [mock_post]
        not_found_response = MagicMock()
        not_found_response.json.return_value = []

        with patch(
            "notifications.services.webhook_new_post.requests.get",
            side_effect=[found_response, not_found_response],
        ):
            start_time = time.time()
            response = self.c.post(
                "/webhook_new_post",
                data=example_post,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {os.environ['NOTIFICATION_BEARER']}",
            )
            self.assertEqual(response.status_code, 200)
            end_time = time.time()
            elapsed_time = end_time - start_time
            self.assertLess(elapsed_time, 3.0)
            missing_post = {
                **example_post,
                "post": {**example_post["post"], "post_name": "das-ist-ein-test-hier"},
            }
            response = self.c.post(
                "/webhook_new_post",
                data=missing_post,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {os.environ['NOTIFICATION_BEARER']}",
            )
            self.assertEqual(response.status_code, 503)

    def test_missing_auth_header_returns_403(self):
        response = self.c.post(
            "/webhook_new_post",
            data=example_post,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

    def test_malformed_auth_scheme_returns_403(self):
        response = self.c.post(
            "/webhook_new_post",
            data=example_post,
            content_type="application/json",
            HTTP_AUTHORIZATION="Token sometoken",
        )
        self.assertEqual(response.status_code, 403)

    def test_wrong_token_returns_403(self):
        response = self.c.post(
            "/webhook_new_post",
            data=example_post,
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer wrong-token",
        )
        self.assertEqual(response.status_code, 403)

    def test_bearer_scheme_is_case_insensitive(self):
        mock_post = {
            "link": "https://www.volksverpetzer.de/test/",
            "title": {"rendered": "Test"},
            "yoast_head_json": {},
        }
        found_response = MagicMock()
        found_response.json.return_value = [mock_post]
        with patch(
            "notifications.services.webhook_new_post.requests.get",
            return_value=found_response,
        ):
            response = self.c.post(
                "/webhook_new_post",
                data=example_post,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"bearer {os.environ['NOTIFICATION_BEARER']}",
            )
        self.assertEqual(response.status_code, 200)

    def test_missing_notification_bearer_env_returns_403(self):
        env_without_bearer = {
            k: v for k, v in os.environ.items() if k != "NOTIFICATION_BEARER"
        }
        with patch.dict(os.environ, env_without_bearer, clear=True):
            response = self.c.post(
                "/webhook_new_post",
                data=example_post,
                content_type="application/json",
                HTTP_AUTHORIZATION="Bearer sometoken",
            )
        self.assertEqual(response.status_code, 403)

    def test_invalid_json_body_returns_400(self):
        response = self.c.post(
            "/webhook_new_post",
            data="not-json",
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {os.environ['NOTIFICATION_BEARER']}",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("invalid JSON", response.json()["error"])

    def test_non_dict_body_returns_400(self):
        response = self.c.post(
            "/webhook_new_post",
            data=json.dumps([1, 2, 3]),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {os.environ['NOTIFICATION_BEARER']}",
        )
        self.assertEqual(response.status_code, 400)

    def test_wp_api_non2xx_returns_503_upstream_error(self):
        error_response = MagicMock()
        error_response.raise_for_status.side_effect = requests.exceptions.HTTPError(
            "503 Server Error"
        )
        with patch(
            "notifications.services.webhook_new_post.requests.get",
            return_value=error_response,
        ):
            response = self.c.post(
                "/webhook_new_post",
                data=example_post,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {os.environ['NOTIFICATION_BEARER']}",
            )
        self.assertEqual(response.status_code, 503)
        self.assertIn(b"Upstream error", response.content)

    def test_missing_post_name_returns_400(self):
        payload = {**example_post, "post": {**example_post["post"]}}
        del payload["post"]["post_name"]
        response = self.c.post(
            "/webhook_new_post",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {os.environ['NOTIFICATION_BEARER']}",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("missing post.post_name", response.json()["error"])

    def test_register_accepts_pruefpunkt_setting(self):
        response = self.c.post(
            "/register",
            {
                "expo_token": "ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]",
                "settings": {
                    "new_post": {"value": False},
                    "new_fact_check": {"value": True},
                    "new_pruefpunkt": {"value": True},
                },
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        device = NotificationDevice.objects.get(
            expo_token="ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]"
        )
        self.assertTrue(device.notification_new_pruefpunkt)

    def test_register_updates_last_seen(self):
        payload = {
            "expo_token": "ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]",
            "settings": {
                "new_post": {"value": True},
                "new_fact_check": {"value": True},
            },
        }
        self.c.post("/register", payload, content_type="application/json")
        device = NotificationDevice.objects.get(expo_token=payload["expo_token"])
        first_seen = device.last_seen
        self.assertIsNotNone(first_seen)

        self.c.post("/register", payload, content_type="application/json")
        device.refresh_from_db()
        self.assertGreater(device.last_seen, first_seen)

    def test_register_without_pruefpunkt_keeps_default(self):
        # Older app versions omit new_pruefpunkt; field stays at its default.
        response = self.c.post(
            "/register",
            {
                "expo_token": "ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]",
                "settings": {
                    "new_post": {"value": True},
                    "new_fact_check": {"value": True},
                },
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        device = NotificationDevice.objects.get(
            expo_token="ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]"
        )
        self.assertFalse(device.notification_new_pruefpunkt)

    def test_register_stores_platform_and_build(self):
        response = self.c.post(
            "/register",
            {
                "expo_token": "ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]",
                "settings": {
                    "new_post": {"value": True},
                    "new_fact_check": {"value": True},
                },
                "os": "ios",
                "version": "2610081",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        device = NotificationDevice.objects.get(
            expo_token="ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]"
        )
        self.assertEqual(device.platform, "ios")
        self.assertEqual(device.app_build, "2610081")

    def test_register_without_metadata_keeps_stored_values(self):
        # A null "version" (nativeBuildVersion unavailable) or a missing "os"
        # must not wipe what an earlier registration stored.
        NotificationDevice.objects.create(
            expo_token="ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]",
            platform="android",
            app_build="2610081",
        )
        response = self.c.post(
            "/register",
            {
                "expo_token": "ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]",
                "settings": {
                    "new_post": {"value": True},
                    "new_fact_check": {"value": True},
                },
                "version": None,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        device = NotificationDevice.objects.get(
            expo_token="ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]"
        )
        self.assertEqual(device.platform, "android")
        self.assertEqual(device.app_build, "2610081")

    def test_register_ignores_invalid_metadata(self):
        # Empty strings, NUL bytes and lone surrogates are dropped rather than
        # wiping stored values or failing the save.
        NotificationDevice.objects.create(
            expo_token="ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]",
            platform="ios",
            app_build="2610081",
        )
        for os_value, version_value in (("  ", ""), ("\u0000", "\ud800")):
            response = self.c.post(
                "/register",
                json.dumps(
                    {
                        "expo_token": "ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]",
                        "settings": {
                            "new_post": {"value": True},
                            "new_fact_check": {"value": True},
                        },
                        "os": os_value,
                        "version": version_value,
                    }
                ),
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 200)
            device = NotificationDevice.objects.get(
                expo_token="ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]"
            )
            self.assertEqual(device.platform, "ios")
            self.assertEqual(device.app_build, "2610081")

    def test_insert_without_metadata_columns_uses_db_default(self):
        # Code that predates the columns (old instances mid-deploy, a rollback)
        # inserts without them; the DB default must keep that from failing.
        from django.db import connection

        table = NotificationDevice._meta.db_table
        with connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {table} (expo_token, notification_new_post, "
                "notification_new_fact_check, notification_new_pruefpunkt, date) "
                "VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)",
                ["ExponentPushToken[legacyInsertAAAAAAAAAA]", True, True, False],
            )
        device = NotificationDevice.objects.get(
            expo_token="ExponentPushToken[legacyInsertAAAAAAAAAA]"
        )
        self.assertEqual(device.platform, "")
        self.assertEqual(device.app_build, "")

    def test_register_malformed_settings_returns_400(self):
        # Missing new_fact_check and a non-dict new_post: a client-side payload
        # error, so it must be a 400 rather than a masked 500.
        response = self.c.post(
            "/register",
            {
                "expo_token": "ExponentPushToken[4LS0LwHjgUatWcx6H22e0g]",
                "settings": {"new_post": True},
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def test_pruefpunkt_post_targets_pruefpunkt_devices(self):
        pp_device = NotificationDevice.objects.create(
            expo_token="ExponentPushToken[ppDeviceTokenAAAAAAAA]",
            notification_new_post=False,
            notification_new_fact_check=False,
            notification_new_pruefpunkt=True,
        )
        pp_post = {
            **example_post,
            "post_permalink": "https://www.pruefpunkt.org/some/article/",
        }
        mock_post = {
            "link": "https://www.pruefpunkt.org/some/article/",
            "title": {"rendered": "PP Test"},
            "yoast_head_json": {},
        }
        found_response = MagicMock()
        found_response.json.return_value = [mock_post]
        with (
            patch(
                "notifications.services.webhook_new_post.requests.get",
                return_value=found_response,
            ),
            patch("notifications.services.webhook_new_post.async_task") as mock_async,
        ):
            response = self.c.post(
                "/webhook_new_post",
                data=pp_post,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {os.environ['NOTIFICATION_BEARER']}",
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(mock_async.called)
        args = mock_async.call_args.args
        devices, heading = args[1], args[2]
        self.assertTrue(heading.startswith("Prüfpunkt"))
        tokens = {d.expo_token for d in devices}
        self.assertIn(pp_device.expo_token, tokens)
        # volksverpetzer devices (pruefpunkt off by default) must be excluded
        self.assertNotIn("ExponentPushToken[WKgPMINOj-poMgtFJAJARh]", tokens)
        self.assertEqual(mock_async.call_args.kwargs["channel_id"], "new_pruefpunkt")

    def test_mimikama_post_uses_mimikama_site_and_post_devices(self):
        mm_device = NotificationDevice.objects.create(
            expo_token="ExponentPushToken[mmDeviceTokenAAAAAAAA]",
            notification_new_post=True,
            notification_new_fact_check=False,
            notification_new_pruefpunkt=False,
        )
        mm_post = {
            **example_post,
            "post_permalink": "https://www.mimikama.org/some-article/",
            # even a fact-check category must not exclude Mimikama devices,
            # which have no fact-check switch
            "taxonomies": {"category": {"faktencheck": {}}},
        }
        found_response = MagicMock()
        found_response.json.return_value = [
            {
                "link": "https://www.mimikama.org/some-article/",
                "title": {"rendered": "MM Test"},
                "yoast_head_json": {},
            }
        ]
        with (
            patch(
                "notifications.services.webhook_new_post.requests.get",
                return_value=found_response,
            ) as mock_get,
            patch("notifications.services.webhook_new_post.async_task") as mock_async,
        ):
            response = self.c.post(
                "/webhook_new_post",
                data=mm_post,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {os.environ['NOTIFICATION_BEARER']}",
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            mock_get.call_args.args[0].startswith("https://www.mimikama.org/")
        )
        args = mock_async.call_args.args
        devices, heading = args[1], args[2]
        self.assertEqual(heading, "Mimikama | Beitrag")
        self.assertIn(mm_device.expo_token, {d.expo_token for d in devices})

    def test_volksverpetzer_post_targets_post_devices(self):
        pp_device = NotificationDevice.objects.create(
            expo_token="ExponentPushToken[ppDeviceTokenBBBBBBBB]",
            notification_new_post=False,
            notification_new_fact_check=False,
            notification_new_pruefpunkt=True,
        )
        mock_post = {
            "link": "https://www.volksverpetzer.de/test/",
            "title": {"rendered": "Test"},
            "yoast_head_json": {},
        }
        found_response = MagicMock()
        found_response.json.return_value = [mock_post]
        with (
            patch(
                "notifications.services.webhook_new_post.requests.get",
                return_value=found_response,
            ),
            patch("notifications.services.webhook_new_post.async_task") as mock_async,
        ):
            response = self.c.post(
                "/webhook_new_post",
                data=example_post,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {os.environ['NOTIFICATION_BEARER']}",
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(mock_async.called)
        args = mock_async.call_args.args
        devices, heading = args[1], args[2]
        self.assertTrue(heading.startswith("Volksverpetzer"))
        tokens = {d.expo_token for d in devices}
        self.assertIn("ExponentPushToken[WKgPMINOj-poMgtFJAJARh]", tokens)
        # pruefpunkt-only device must not get the volksverpetzer post
        self.assertNotIn(pp_device.expo_token, tokens)
        self.assertEqual(mock_async.call_args.kwargs["channel_id"], "new_post")

    def test_volksverpetzer_fact_check_post_uses_fact_check_channel(self):
        fc_device = NotificationDevice.objects.create(
            expo_token="ExponentPushToken[fcDeviceTokenAAAAAAAA]",
            notification_new_post=False,
            notification_new_fact_check=True,
            notification_new_pruefpunkt=False,
        )
        post_only_device = NotificationDevice.objects.create(
            expo_token="ExponentPushToken[poDeviceTokenAAAAAAAA]",
            notification_new_post=True,
            notification_new_fact_check=False,
            notification_new_pruefpunkt=False,
        )
        fc_post = {
            **example_post,
            "taxonomies": {"category": {"faktencheck": {}}},
        }
        found_response = MagicMock()
        found_response.json.return_value = [
            {
                "link": "https://www.volksverpetzer.de/test/",
                "title": {"rendered": "Test"},
                "yoast_head_json": {},
            }
        ]
        with (
            patch(
                "notifications.services.webhook_new_post.requests.get",
                return_value=found_response,
            ),
            patch("notifications.services.webhook_new_post.async_task") as mock_async,
        ):
            response = self.c.post(
                "/webhook_new_post",
                data=fc_post,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {os.environ['NOTIFICATION_BEARER']}",
            )
        self.assertEqual(response.status_code, 200)
        args = mock_async.call_args.args
        devices, heading = args[1], args[2]
        self.assertTrue(heading.endswith("Faktencheck"))
        self.assertEqual(mock_async.call_args.kwargs["channel_id"], "new_fact_check")
        tokens = {d.expo_token for d in devices}
        self.assertIn(fc_device.expo_token, tokens)
        # devices with the fact-check switch off must not get the fact-check
        self.assertNotIn(post_only_device.expo_token, tokens)

    def test_post_with_og_image_passes_image_to_async_task(self):
        mock_post = {
            "link": "https://www.volksverpetzer.de/test/",
            "title": {"rendered": "Test"},
            "yoast_head_json": {
                "og_image": [{"url": r"https:\/\/mydomain.com\/og-image.jpg"}]
            },
        }
        found_response = MagicMock()
        found_response.json.return_value = [mock_post]
        with (
            patch(
                "notifications.services.webhook_new_post.requests.get",
                return_value=found_response,
            ),
            patch("notifications.services.webhook_new_post.async_task") as mock_async,
        ):
            response = self.c.post(
                "/webhook_new_post",
                data=example_post,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {os.environ['NOTIFICATION_BEARER']}",
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            mock_async.call_args.kwargs["image"],
            "https://mydomain.com/og-image.jpg",
        )

    def test_post_without_og_image_passes_none_image(self):
        mock_post = {
            "link": "https://www.volksverpetzer.de/test/",
            "title": {"rendered": "Test"},
            "yoast_head_json": {},
        }
        found_response = MagicMock()
        found_response.json.return_value = [mock_post]
        with (
            patch(
                "notifications.services.webhook_new_post.requests.get",
                return_value=found_response,
            ),
            patch("notifications.services.webhook_new_post.async_task") as mock_async,
        ):
            response = self.c.post(
                "/webhook_new_post",
                data=example_post,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {os.environ['NOTIFICATION_BEARER']}",
            )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(mock_async.call_args.kwargs["image"])

    def _post_with_embedded_media(self, embedded):
        mock_post = {
            "link": "https://www.volksverpetzer.de/test/",
            "title": {"rendered": "Test"},
            "yoast_head_json": {"og_image": [{"url": "https://mydomain.com/full.png"}]},
            **({"_embedded": embedded} if embedded is not None else {}),
        }
        post_response = MagicMock()
        post_response.json.return_value = [mock_post]
        with (
            patch(
                "notifications.services.webhook_new_post.requests.get",
                return_value=post_response,
            ) as mock_get,
            patch("notifications.services.webhook_new_post.async_task") as mock_async,
        ):
            response = self.c.post(
                "/webhook_new_post",
                data=example_post,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {os.environ['NOTIFICATION_BEARER']}",
            )
        self.assertEqual(response.status_code, 200)
        # the featured media is embedded in the single post request
        mock_get.assert_called_once()
        self.assertEqual(
            mock_get.call_args.kwargs["params"]["_embed"], "wp:featuredmedia"
        )
        return mock_async.call_args.kwargs["image"]

    @staticmethod
    def _media(sizes):
        return {"wp:featuredmedia": [{"media_details": {"sizes": sizes}}]}

    def test_post_prefers_medium_large_resized_featured_image(self):
        image = self._post_with_embedded_media(
            self._media(
                {
                    "medium_large": {"source_url": "https://mydomain.com/768.png"},
                    "large": {"source_url": "https://mydomain.com/1024.png"},
                    "full": {"source_url": "https://mydomain.com/full.png"},
                }
            )
        )
        self.assertEqual(image, "https://mydomain.com/768.png")

    def test_post_falls_back_to_large_when_no_medium_large(self):
        image = self._post_with_embedded_media(
            self._media({"large": {"source_url": "https://mydomain.com/1024.png"}})
        )
        self.assertEqual(image, "https://mydomain.com/1024.png")

    def test_post_falls_back_to_og_image_when_no_embedded_media(self):
        self.assertEqual(
            self._post_with_embedded_media(None), "https://mydomain.com/full.png"
        )

    def test_post_falls_back_to_og_image_when_no_resized_sizes(self):
        self.assertEqual(
            self._post_with_embedded_media(self._media({})),
            "https://mydomain.com/full.png",
        )

    def test_post_falls_back_to_og_image_when_embed_is_an_error(self):
        # WP embeds a {"code": ..., "data": ...} dict when the media is gone
        embedded = {"wp:featuredmedia": [{"code": "rest_post_invalid_id"}]}
        self.assertEqual(
            self._post_with_embedded_media(embedded), "https://mydomain.com/full.png"
        )


class NotificationStatsTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.token = os.environ["NOTIFICATION_BEARER"]  # nosec

    def _post(self, payload, token=None):
        return self.client.post(
            "/notification_stats",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token or self.token}",
        )

    def test_missing_auth_returns_403(self):
        response = self.client.post(
            "/notification_stats", content_type="application/json"
        )
        self.assertEqual(response.status_code, 403)

    def test_wrong_token_returns_403(self):
        response = self.client.post(
            "/notification_stats",
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer wrong-token",  # nosec
        )
        self.assertEqual(response.status_code, 403)

    def test_missing_slug_returns_400(self):
        response = self._post({})
        self.assertEqual(response.status_code, 400)

    def test_missing_title_returns_400(self):
        response = self._post({"post": {"post_name": "my-post"}})
        self.assertEqual(response.status_code, 400)

    def test_not_delivered_returns_false(self):
        payload = {"post": {"post_name": "my-post", "post_title": "My Post"}}
        response = self._post(payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"slug": "my-post", "success": False})

    def test_delivered_returns_true(self):
        device = NotificationDevice.objects.create(
            expo_token="ExponentPushToken[stats-test]"
        )
        PushMessageLog.objects.create(
            id="stats-log-1", to=device, body="My Post", title="My Post", data={}
        )
        payload = {"post": {"post_name": "my-post", "post_title": "My Post"}}
        response = self._post(payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"slug": "my-post", "success": True})

    def test_get_returns_405(self):
        response = self.client.get(
            "/notification_stats",
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )
        self.assertEqual(response.status_code, 405)

    def test_non_dict_body_returns_400(self):
        response = self.client.post(
            "/notification_stats",
            data=json.dumps(["not", "a", "dict"]),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("payload must be a JSON object", response.json()["error"])

    def test_bearer_scheme_is_case_insensitive(self):
        response = self.client.post(
            "/notification_stats",
            data=json.dumps({}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"bearer {self.token}",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("missing slug", response.json()["error"])

    def test_delivered_by_url_returns_true(self):
        device = NotificationDevice.objects.create(
            expo_token="ExponentPushToken[stats-url-test]"
        )
        PushMessageLog.objects.create(
            id="stats-url-log-1",
            to=device,
            body="My Post",
            title="My Post",
            data={"url": "https://www.volksverpetzer.de/test/"},
        )
        payload = {
            "post": {
                "post_name": "my-post",
                "post_title": "My Post",
                "link": "https://www.volksverpetzer.de/test/",
            }
        }
        response = self._post(payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"slug": "my-post", "success": True})

    def test_url_query_falls_back_to_body_for_legacy_rows(self):
        device = NotificationDevice.objects.create(
            expo_token="ExponentPushToken[stats-legacy-test]"
        )
        PushMessageLog.objects.create(
            id="stats-legacy-log-1",
            to=device,
            body="My Post",
            title="My Post",
            data={},
        )
        payload = {
            "post": {
                "post_name": "my-post",
                "post_title": "My Post",
                "link": "https://www.volksverpetzer.de/test/",
            }
        }
        response = self._post(payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"slug": "my-post", "success": True})


class RegisterErrorsTest(TestCase):
    def setUp(self):
        self.client = Client()

    def test_invalid_json_returns_400(self):
        response = self.client.post(
            "/register",
            data="not-json",
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("invalid JSON", response.json()["error"])

    def test_missing_expo_token_field_returns_400(self):
        response = self.client.post(
            "/register",
            data=json.dumps({"settings": {}}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("missing field", response.json()["error"])

    def test_invalid_expo_token_returns_403(self):
        response = self.client.post(
            "/register",
            data=json.dumps(
                {
                    "expo_token": "not-a-valid-token",
                    "settings": {
                        "new_post": {"value": True},
                        "new_fact_check": {"value": False},
                    },
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn("invalid expo token", response.json()["error"])

    @patch("notifications.services.register.NotificationDevice.objects.get_or_create")
    def test_db_error_returns_500(self, mock_goc):
        mock_goc.side_effect = Exception("db error")
        response = self.client.post(
            "/register",
            data=json.dumps(
                {
                    "expo_token": "ExponentPushToken[test-token-1234]",
                    "settings": {
                        "new_post": {"value": True},
                        "new_fact_check": {"value": False},
                    },
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 500)


class SendPushMessageTest(TestCase):
    def setUp(self):
        self.device = NotificationDevice.objects.create(
            expo_token="ExponentPushToken[send-test-abc]"
        )

    @patch("notifications.helper._build_push_client")
    def test_duplicate_messages_are_skipped(self, mock_build):
        PushMessageLog.objects.create(
            id="log-dup-1", to=self.device, body="body", title="title", data={}
        )
        send_mock = mock_build.return_value
        from notifications.helper import send_push_message

        send_push_message([self.device], "title", "body")
        send_mock.publish_multiple.assert_not_called()

    @patch("notifications.helper._build_push_client")
    def test_duplicate_with_matching_image_skips_without_warning(self, mock_build):
        PushMessageLog.objects.create(
            id="log-img-match",
            to=self.device,
            body="body",
            title="title",
            data={"image": "https://example.com/a.jpg"},
        )
        from notifications.helper import send_push_message

        with self.assertNoLogs("notifications.helper", level="WARNING"):
            send_push_message(
                [self.device], "title", "body", image="https://example.com/a.jpg"
            )
        mock_build.return_value.publish_multiple.assert_not_called()

    @patch("notifications.helper._build_push_client")
    def test_duplicate_with_mismatching_image_warns_and_skips(self, mock_build):
        PushMessageLog.objects.create(
            id="log-img-mismatch",
            to=self.device,
            body="body",
            title="title",
            data={"image": "https://example.com/old.jpg"},
        )
        from notifications.helper import send_push_message

        with self.assertLogs("notifications.helper", level="WARNING") as logs:
            send_push_message(
                [self.device], "title", "body", image="https://example.com/new.jpg"
            )
        mock_build.return_value.publish_multiple.assert_not_called()
        self.assertIn("old.jpg", "\n".join(logs.output))
        self.assertIn("new.jpg", "\n".join(logs.output))

    @patch("notifications.helper._build_push_client")
    def test_legacy_log_without_image_key_warns_when_image_given(self, mock_build):
        PushMessageLog.objects.create(
            id="log-img-legacy", to=self.device, body="body", title="title", data={}
        )
        from notifications.helper import send_push_message

        with self.assertLogs("notifications.helper", level="WARNING"):
            send_push_message(
                [self.device], "title", "body", image="https://example.com/a.jpg"
            )
        mock_build.return_value.publish_multiple.assert_not_called()

    @patch("notifications.helper.PushMessageLog.objects.bulk_create")
    @patch("notifications.helper._build_push_client")
    def test_successful_send_creates_log(self, mock_build, mock_log_create):
        ticket = MagicMock()
        ticket.id = "ticket-1"
        ticket.validate_response.return_value = None
        mock_build.return_value.publish_multiple.return_value = [ticket]

        from notifications.helper import send_push_message

        send_push_message([self.device], "title", "body")

        mock_log_create.assert_called_once()
        [log] = mock_log_create.call_args.args[0]
        self.assertEqual(log.id, "ticket-1")
        self.assertEqual(log.to, self.device)

    @patch("notifications.helper._build_push_client")
    def test_device_not_registered_deletes_device(self, mock_build):
        from exponent_server_sdk import DeviceNotRegisteredError
        from notifications.helper import send_push_message

        ticket = MagicMock()
        ticket.validate_response.side_effect = DeviceNotRegisteredError(
            MagicMock(errors=[], status="error", message="NotRegistered", details={})
        )
        mock_build.return_value.publish_multiple.return_value = [ticket]

        send_push_message([self.device], "title", "new-body")
        self.assertFalse(NotificationDevice.objects.filter(pk=self.device.pk).exists())

    def _tickets(self, *outcomes):
        """One MagicMock ticket per outcome: an exception to raise from
        validate_response, or a ticket id for a successful send."""
        from exponent_server_sdk import PushTicket

        tickets = []
        for outcome in outcomes:
            if isinstance(outcome, Exception):
                ticket = MagicMock()
                ticket.validate_response.side_effect = outcome
            else:
                ticket = PushTicket(
                    push_message=None, status="ok", message="", details=None, id=outcome
                )
            tickets.append(ticket)
        return tickets

    @patch("notifications.helper._build_push_client")
    def test_unregistered_device_does_not_stop_logging_the_rest(self, mock_build):
        from exponent_server_sdk import DeviceNotRegisteredError
        from notifications.helper import send_push_message

        gone = NotificationDevice.objects.create(expo_token="ExponentPushToken[gone]")
        after = NotificationDevice.objects.create(expo_token="ExponentPushToken[after]")
        mock_build.return_value.publish_multiple.return_value = self._tickets(
            "ticket-first",
            DeviceNotRegisteredError(
                MagicMock(
                    errors=[], status="error", message="NotRegistered", details={}
                )
            ),
            "ticket-after",
        )

        send_push_message([self.device, gone, after], "title", "body")

        self.assertFalse(NotificationDevice.objects.filter(pk=gone.pk).exists())
        self.assertEqual(
            set(PushMessageLog.objects.values_list("id", "to_id")),
            {("ticket-first", self.device.pk), ("ticket-after", after.pk)},
        )

    @patch("notifications.helper._build_push_client")
    def test_ticket_error_is_logged_and_other_tickets_are_kept(self, mock_build):
        from exponent_server_sdk import PushTicketError
        from notifications.helper import send_push_message

        other = NotificationDevice.objects.create(expo_token="ExponentPushToken[ok]")
        push_response = MagicMock()
        push_response._asdict.return_value = {"status": "error"}
        mock_build.return_value.publish_multiple.return_value = self._tickets(
            PushTicketError(push_response), "ticket-ok"
        )

        with self.assertLogs("notifications.helper", level="ERROR") as logs:
            send_push_message([self.device, other], "title", "body")

        self.assertIn("1 of 2 ticket(s) failed", "\n".join(logs.output))
        self.assertEqual(
            list(PushMessageLog.objects.values_list("id", "to_id")),
            [("ticket-ok", other.pk)],
        )

    @patch("notifications.helper._build_push_client")
    def test_dedup_and_logging_use_constant_queries(self, mock_build):
        from notifications.helper import send_push_message

        devices = [self.device] + [
            NotificationDevice.objects.create(expo_token=f"ExponentPushToken[d{i}]")
            for i in range(20)
        ]
        PushMessageLog.objects.create(
            id="log-prior", to=devices[1], body="body", title="title", data={}
        )
        mock_build.return_value.publish_multiple.return_value = self._tickets(
            *[f"ticket-{i}" for i in range(len(devices) - 1)]
        )

        # One dedup query, one re-check before the request and one bulk insert
        # (plus its savepoint and release), however many devices.
        with self.assertNumQueries(5):
            send_push_message(devices, "title", "body")

        [sent] = mock_build.return_value.publish_multiple.call_args.args
        self.assertEqual(len(sent), len(devices) - 1)
        self.assertNotIn(devices[1].expo_token, {m.to for m in sent})
        self.assertEqual(PushMessageLog.objects.count(), len(devices))

    @patch("notifications.helper.time.sleep")
    @patch("notifications.helper.send_push_message")
    def test_send_push_message_delayed_calls_send_then_sleeps(
        self, mock_send, mock_sleep
    ):
        from notifications.helper import send_push_message_delayed

        send_push_message_delayed([self.device], "t", "b", extra={"url": "x"})
        mock_send.assert_called_once_with(
            [self.device], "t", "b", {"url": "x"}, image=None, channel_id=None
        )
        from notifications.helper import PUSH_BATCH_PAUSE_SECONDS

        mock_sleep.assert_called_once_with(PUSH_BATCH_PAUSE_SECONDS)

    @patch.dict(os.environ, {"EXPO_PUSH_ACCESS_TOKEN": "test-expo-token"})  # nosec
    def test_build_push_client_with_token(self):
        from notifications.helper import _build_push_client

        client = _build_push_client()
        self.assertEqual(
            client.session.headers.get("Authorization"), "Bearer test-expo-token"
        )

    @patch.dict(os.environ, {"EXPO_TOKEN": "old-expo-token"})  # nosec
    def test_build_push_client_ignores_legacy_token_name(self):
        from notifications.helper import _build_push_client

        os.environ.pop("EXPO_PUSH_ACCESS_TOKEN", None)
        client = _build_push_client()
        self.assertNotIn("Authorization", client.session.headers)

    @patch("notifications.helper._build_push_client")
    def test_push_server_error_is_reraised(self, mock_build):
        from exponent_server_sdk import PushServerError

        mock_build.return_value.publish_multiple.side_effect = PushServerError(
            MagicMock(), MagicMock(), errors=[], response_data={}
        )
        from notifications.helper import send_push_message

        with self.assertRaises(PushServerError):
            send_push_message([self.device], "title", "body2")

    @patch("notifications.helper.time.sleep")
    @patch("notifications.helper._build_push_client")
    def test_connection_error_is_reraised(self, mock_build, _sleep):
        from requests.exceptions import ConnectionError as ReqConnectionError

        mock_build.return_value.publish_multiple.side_effect = ReqConnectionError()
        from notifications.helper import send_push_message

        with self.assertRaises(ReqConnectionError):
            send_push_message([self.device], "title", "body3")

    @patch("notifications.helper.PushMessageLog.objects.bulk_create")
    @patch("notifications.helper._build_push_client")
    def test_send_push_message_passes_image_to_push_message(
        self, mock_build, mock_log_create
    ):
        ticket = MagicMock()
        ticket.validate_response.return_value = None
        mock_build.return_value.publish_multiple.return_value = [ticket]

        from notifications.helper import send_push_message

        send_push_message(
            [self.device], "title", "body", image="https://example.com/img.jpg"
        )

        [sent_message] = mock_build.return_value.publish_multiple.call_args.args[0]
        self.assertEqual(
            sent_message.get_payload()["richContent"],
            {"image": "https://example.com/img.jpg"},
        )

    @patch("notifications.helper.PushMessageLog.objects.bulk_create")
    @patch("notifications.helper._build_push_client")
    def test_send_push_message_log_keeps_canonical_image_over_extra(
        self, mock_build, mock_log_create
    ):
        ticket = MagicMock()
        ticket.validate_response.return_value = None
        mock_build.return_value.publish_multiple.return_value = [ticket]

        from notifications.helper import send_push_message

        send_push_message(
            [self.device],
            "title",
            "body",
            extra={"image": "stale", "url": "https://example.com/a"},
            image="canonical",
        )

        data = mock_log_create.call_args.args[0][0].data
        self.assertEqual(data["image"], "canonical")
        self.assertEqual(data["url"], "https://example.com/a")

    @patch("notifications.helper.PushMessageLog.objects.bulk_create")
    @patch("notifications.helper._build_push_client")
    def test_send_push_message_passes_channel_id_to_push_message(
        self, mock_build, mock_log_create
    ):
        ticket = MagicMock()
        ticket.validate_response.return_value = None
        mock_build.return_value.publish_multiple.return_value = [ticket]

        from notifications.helper import send_push_message

        send_push_message([self.device], "title", "body", channel_id="new_post")

        [sent_message] = mock_build.return_value.publish_multiple.call_args.args[0]
        self.assertEqual(sent_message.get_payload()["channelId"], "new_post")


class FakeExpoSession:
    """Stands in for requests.Session: accepts every push, except where
    `failures` scripts a status code, an exception or a (status, JSON) pair
    for the n-th request (0-based)."""

    def __init__(self, failures=None, always=None):
        self.failures = failures or {}
        self.always = always
        self.requests: list[list[str]] = []
        self.payloads: list[list[dict]] = []
        self.on_post = None

    def post(self, url, data=None, timeout=None):
        number = len(self.requests)
        tokens = [message["to"] for message in json.loads(data)]
        self.requests.append(tokens)
        self.payloads.append(json.loads(data))
        if self.on_post:
            self.on_post()
        failure = self.failures.get(number, self.always)
        if isinstance(failure, Exception):
            raise failure
        response = requests.Response()
        response.url = url
        if failure is None:
            response.status_code = 200
            payload = {
                "data": [
                    {"status": "ok", "id": f"{id(self)}-{number}-{t}"} for t in tokens
                ]
            }
            response._content = json.dumps(payload).encode()
        elif isinstance(failure, tuple):
            response.status_code = failure[0]
            response._content = json.dumps(failure[1]).encode()
        else:
            response.status_code = failure
            response._content = b"Service Unavailable"
        return response


class SendPushMessageRetryTest(TestCase):
    """Runs against the real Expo SDK client with a fake HTTP session."""

    def setUp(self):
        self.devices = NotificationDevice.objects.bulk_create(
            NotificationDevice(expo_token=f"ExponentPushToken[{i}]") for i in range(250)
        )
        sleep = patch("notifications.helper.time.sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def _send(self, session, devices=None):
        from exponent_server_sdk import PushClient
        from notifications.helper import send_push_message

        with patch(
            "notifications.helper._build_push_client",
            return_value=PushClient(session=session),
        ):
            send_push_message(devices or self.devices, "title", "body")

    def test_timeouts_are_retried(self):
        session = FakeExpoSession({0: requests.exceptions.ReadTimeout()})
        self._send(session, self.devices[:3])
        self.assertEqual(len(session.requests), 2)
        self.assertEqual(self._logged(), self._tokens(0, 3))

    def test_requests_to_expo_have_a_timeout(self):
        from notifications.helper import _build_push_client

        for env in ({}, {"EXPO_PUSH_ACCESS_TOKEN": "test-expo-token"}):  # nosec
            with self.subTest(env=env), patch.dict(os.environ, env):
                self.assertEqual(_build_push_client().timeout, 30)

    def test_retry_skips_devices_another_worker_notified_meanwhile(self):
        first, other = FakeExpoSession({0: 503}), FakeExpoSession()
        self.sleep.side_effect = lambda _: self._send(other, self.devices[:2])

        self._send(first, self.devices[:3])

        self.assertEqual(set(other.requests[0]), self._tokens(0, 2))
        self.assertEqual(set(first.requests[1]), self._tokens(2, 3))
        self.assertEqual(self._logged(), self._tokens(0, 3))

    def test_devices_deleted_after_scheduling_are_skipped(self):
        NotificationDevice.objects.filter(pk=self.devices[5].pk).delete()
        session = FakeExpoSession()

        self._send(session)

        expected = self._tokens(0, 250) - self._tokens(5, 6)
        self.assertEqual(set(sum(session.requests, [])), expected)
        self.assertEqual(self._logged(), expected)

    def test_copies_of_an_article_push_replace_each_other(self):
        from exponent_server_sdk import PushClient
        from notifications.helper import send_push_message

        session = FakeExpoSession()
        with patch(
            "notifications.helper._build_push_client",
            return_value=PushClient(session=session),
        ):
            for body, url in (
                ("Title", "https://a.de/1/"),
                ("Edited title", "https://a.de/1/"),
                ("Other", "https://a.de/2/"),
            ):
                send_push_message(self.devices[:1], "t", body, {"url": url})

        first, edited, other = (m[0] for m in session.payloads)
        self.assertEqual(first["tag"], edited["tag"])
        self.assertNotEqual(first["tag"], other["tag"])

    def test_only_iphones_get_a_collapse_id(self):
        for device, platform in zip(self.devices, ("ios", "android", "")):
            device.platform = platform
            device.save()
        session = FakeExpoSession()

        self._send(session, self.devices[:3])

        ios, android, unknown = session.payloads[0]
        self.assertEqual(ios["collapseId"], ios["tag"])
        # APNs rejects collapse IDs above 64 bytes
        self.assertLessEqual(len(ios["collapseId"].encode()), 64)
        for payload in (android, unknown):
            self.assertNotIn("collapseId", payload)
            self.assertEqual(payload["tag"], ios["tag"])

    def test_long_texts_are_cut_to_what_the_log_can_store(self):
        from exponent_server_sdk import PushClient
        from notifications.helper import send_push_message

        session = FakeExpoSession()
        with patch(
            "notifications.helper._build_push_client",
            return_value=PushClient(session=session),
        ):
            for _ in range(2):
                send_push_message(self.devices[:1], "t" * 300, "b" * 300)

        self.assertEqual(len(session.requests), 1)
        [log] = PushMessageLog.objects.all()
        self.assertEqual((len(log.title), len(log.body)), (256, 256))

    def test_queue_repeats_failed_batches_and_hands_out_one_at_a_time(self):
        from django.conf import settings

        self.assertEqual(settings.Q_CLUSTER["max_attempts"], 3)
        self.assertEqual(settings.Q_CLUSTER["bulk"], 1)

    def _logged(self):
        return set(PushMessageLog.objects.values_list("to__expo_token", flat=True))

    def _tokens(self, start, stop):
        return {d.expo_token for d in self.devices[start:stop]}

    def test_retry_repeats_only_the_failed_request(self):
        session = FakeExpoSession({1: 503})

        self._send(session)

        self.assertEqual([len(r) for r in session.requests], [100, 100, 100, 50])
        self.assertEqual(session.requests[1], session.requests[2])
        self.assertEqual(self._logged(), self._tokens(0, 250))
        self.assertEqual(self.sleep.call_count, 1)

    def test_temporary_errors_are_retried(self):
        rate_limited = (429, {"errors": [{"code": "TOO_MANY_REQUESTS"}]})
        dropped = requests.exceptions.ConnectionError()
        for failure in (500, 502, 504, rate_limited, dropped):
            with self.subTest(failure=failure):
                PushMessageLog.objects.all().delete()
                session = FakeExpoSession({0: failure})
                self._send(session, self.devices[:3])
                self.assertEqual(len(session.requests), 2)
                self.assertEqual(self._logged(), self._tokens(0, 3))

    def _mixed_apps(self, *groups):
        details = {
            f"@owner/app{i}": [d.expo_token for d in group]
            for i, group in enumerate(groups)
        }
        error = {"code": "PUSH_TOO_MANY_EXPERIENCE_IDS", "details": details}
        return (400, {"errors": [error]})

    def test_devices_of_another_app_are_left_out(self):
        # Both orders: Expo lists the apps in no fixed order.
        for stray_first in (True, False):
            with self.subTest(stray_first=stray_first):
                PushMessageLog.objects.all().delete()
                groups = [self.devices[:2], self.devices[2:100]]
                if not stray_first:
                    groups.reverse()
                session = FakeExpoSession({0: self._mixed_apps(*groups)})

                with self.assertLogs("notifications.helper", "WARNING") as logs:
                    self._send(session)

                self.assertEqual([len(r) for r in session.requests], [100, 98, 100, 50])
                self.assertEqual(self._logged(), self._tokens(2, 250))
                self.assertIn(
                    str([d.pk for d in self.devices[:2]]), "\n".join(logs.output)
                )
        self.sleep.assert_not_called()

    def test_devices_of_another_app_stay_left_out_on_a_retry(self):
        session = FakeExpoSession(
            {0: self._mixed_apps(self.devices[:2], self.devices[2:100]), 1: 503}
        )

        self._send(session, self.devices[:100])

        self.assertEqual([len(r) for r in session.requests], [100, 98, 98])
        self.assertEqual(self._logged(), self._tokens(2, 100))

    def test_mixed_apps_without_a_majority_fail(self):
        from exponent_server_sdk import PushServerError

        session = FakeExpoSession(
            {0: self._mixed_apps(self.devices[:1], self.devices[1:2])}
        )
        with self.assertRaises(PushServerError):
            self._send(session, self.devices[:2])
        self.assertEqual(len(session.requests), 1)
        self.assertEqual(self._logged(), set())

    def test_permanent_error_is_not_retried_and_other_requests_still_go_out(self):
        from exponent_server_sdk import PushServerError

        session = FakeExpoSession({1: (400, {"errors": [{"code": "API_ERROR"}]})})

        with self.assertRaises(PushServerError):
            self._send(session)

        self.assertEqual(len(session.requests), 3)
        self.assertEqual(self._logged(), self._tokens(0, 100) | self._tokens(200, 250))
        self.sleep.assert_not_called()

    def test_retries_share_one_budget_per_batch(self):
        from notifications.helper import PUSH_RETRY_DELAYS_SECONDS

        session = FakeExpoSession(always=503)

        with self.assertRaises(requests.exceptions.HTTPError):
            self._send(session)

        waited = [call.args[0] for call in self.sleep.call_args_list]
        self.assertEqual(waited, list(PUSH_RETRY_DELAYS_SECONDS))
        # 3 requests plus the retries; all three were tried at least once
        self.assertEqual(len(session.requests), 3 + len(waited))
        self.assertEqual(self._logged(), set())

    def test_retry_waits_fit_into_the_task_timeout(self):
        from django.conf import settings
        from notifications.helper import PUSH_RETRY_DELAYS_SECONDS

        # Outlasts the 5-minute Expo outage of 2026-12-22, and leaves the
        # worker more than half of its time limit for the sending itself.
        self.assertGreater(sum(PUSH_RETRY_DELAYS_SECONDS), 300)
        self.assertLess(
            sum(PUSH_RETRY_DELAYS_SECONDS), settings.Q_CLUSTER["timeout"] / 2
        )


class PushDeviceDeletedTest(TransactionTestCase):
    """TransactionTestCase, because foreign keys are only checked on commit."""

    def setUp(self):
        self.devices = NotificationDevice.objects.bulk_create(
            NotificationDevice(expo_token=f"ExponentPushToken[{i}]") for i in range(3)
        )

    def test_device_deleted_during_the_request_keeps_the_other_logs(self):
        from exponent_server_sdk import PushClient
        from notifications.helper import send_push_message

        gone = self.devices[1]
        session = FakeExpoSession()
        session.on_post = NotificationDevice.objects.filter(pk=gone.pk).delete
        with patch(
            "notifications.helper._build_push_client",
            return_value=PushClient(session=session),
        ):
            send_push_message(self.devices, "title", "body")

        self.assertEqual(
            set(PushMessageLog.objects.values_list("to_id", flat=True)),
            {self.devices[0].pk, self.devices[2].pk},
        )

    def _webhook(self, async_task):
        """Fire the new-post webhook with one device per batch."""
        from notifications.services.webhook_new_post import webhook_new_post

        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(
            [{"title": {"rendered": "T"}, "link": "https://volksverpetzer.de/a/b/"}]
        ).encode()
        module = "notifications.services.webhook_new_post"
        with (
            patch.dict(os.environ, {"NOTIFICATION_BEARER": "abcd"}),
            patch(f"{module}.PUSH_BATCH_SIZE", 1),
            patch(f"{module}.time.sleep"),
            patch(f"{module}.requests.get", return_value=response),
            patch(f"{module}.async_task", side_effect=async_task),
        ):
            return webhook_new_post(
                RequestFactory().post(
                    "/",
                    data=json.dumps({"post": {"post_name": "b"}}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION="Bearer abcd",
                )
            )

    def test_scheduling_a_batch_is_retried(self):
        scheduled, failures = [], [OperationalError("blip"), OperationalError("blip")]

        def schedule(_name, devices, *_args, **_kwargs):
            if len(scheduled) == 1 and failures:
                raise failures.pop()
            scheduled.extend(d.pk for d in devices)

        self._webhook(schedule)

        self.assertEqual(scheduled, [d.pk for d in self.devices])

    def test_a_batch_that_cannot_be_scheduled_does_not_stop_the_others(self):
        scheduled = []

        def schedule(_name, devices, *_args, **_kwargs):
            if devices[0].pk == self.devices[1].pk:
                raise OperationalError("down")
            scheduled.extend(d.pk for d in devices)

        with self.assertLogs(
            "notifications.services.webhook_new_post", level="ERROR"
        ) as logs:
            self._webhook(schedule)

        self.assertEqual(scheduled, [self.devices[0].pk, self.devices[2].pk])
        self.assertIn("1 device(s) will not get this push", "\n".join(logs.output))

    def test_deletions_while_scheduling_skip_no_other_device(self):
        scheduled = []

        def schedule(_name, devices, *_args, **_kwargs):
            scheduled.extend(d.pk for d in devices)
            NotificationDevice.objects.filter(pk=self.devices[0].pk).delete()

        self._webhook(schedule)

        self.assertEqual(scheduled, [d.pk for d in self.devices])


class ImagePushMessageTest(TestCase):
    def test_payload_includes_rich_content_when_image_set(self):
        from notifications.helper import ImagePushMessage

        message = ImagePushMessage(
            to="ExponentPushToken[test]",
            body="body",
            title="title",
            image="https://example.com/img.jpg",
        )
        self.assertEqual(
            message.get_payload()["richContent"],
            {"image": "https://example.com/img.jpg"},
        )

    def test_payload_omits_rich_content_when_no_image(self):
        from notifications.helper import ImagePushMessage

        message = ImagePushMessage(
            to="ExponentPushToken[test]", body="body", title="title"
        )
        self.assertNotIn("richContent", message.get_payload())


class CheckReceiptsTest(TestCase):
    def setUp(self):
        self.device = NotificationDevice.objects.create(
            expo_token="ExponentPushToken[receipts-test]"
        )

    @patch("notifications.helper._build_push_client")
    def test_check_receipts_returns_errors(self, mock_build):
        ok = MagicMock(status="ok")
        err = MagicMock(status="error")
        mock_build.return_value.check_receipts_multiple.return_value = [ok, err]
        from notifications.helper import check_receipts

        errors = check_receipts([])
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].status, "error")

    @patch("notifications.helper._build_push_client")
    def test_check_receipts_empty_returns_empty_list(self, mock_build):
        mock_build.return_value.check_receipts_multiple.return_value = []
        from notifications.helper import check_receipts

        errors = check_receipts([])
        self.assertEqual(errors, [])

    @patch("notifications.helper._build_push_client")
    def test_check_receipts_push_server_error_reraised(self, mock_build):
        from exponent_server_sdk import PushServerError

        mock_build.return_value.check_receipts_multiple.side_effect = PushServerError(
            MagicMock(), MagicMock(), errors=[], response_data={}
        )
        from notifications.helper import check_receipts

        with self.assertRaises(PushServerError):
            check_receipts([])


class ProcessReceiptsTest(TestCase):
    def setUp(self):
        from datetime import timedelta

        from django.utils import timezone

        self.dead = NotificationDevice.objects.create(
            expo_token="ExponentPushToken[receipts-dead]"
        )
        self.alive = NotificationDevice.objects.create(
            expo_token="ExponentPushToken[receipts-alive]"
        )
        sent = timezone.now() - timedelta(minutes=30)
        for log_id, device in (("t-dead", self.dead), ("t-alive", self.alive)):
            PushMessageLog.objects.create(
                id=log_id, to=device, title="t", body="b", data={}
            )
        # auto_now_add ignores values passed to create().
        PushMessageLog.objects.update(date=sent)

    def _receipt(self, receipt_id, status="ok", error=None):
        from exponent_server_sdk import PushReceipt

        details = {"error": error} if error else None
        return PushReceipt(id=receipt_id, status=status, message="", details=details)

    @patch("notifications.helper._build_push_client")
    def test_deletes_device_not_registered(self, mock_build):
        mock_build.return_value.check_receipts_multiple.return_value = [
            self._receipt("t-dead", "error", "DeviceNotRegistered"),
            self._receipt("t-alive"),
        ]
        from notifications.helper import process_receipts

        self.assertEqual(process_receipts(), 1)
        self.assertFalse(NotificationDevice.objects.filter(pk=self.dead.pk).exists())
        self.assertTrue(NotificationDevice.objects.filter(pk=self.alive.pk).exists())
        self.assertTrue(PushMessageLog.objects.get(id="t-alive").checked)

    @patch("notifications.helper._build_push_client")
    def test_other_errors_keep_device(self, mock_build):
        mock_build.return_value.check_receipts_multiple.return_value = [
            self._receipt("t-dead", "error", "MessageRateExceeded"),
        ]
        from notifications.helper import process_receipts

        self.assertEqual(process_receipts(), 0)
        self.assertTrue(NotificationDevice.objects.filter(pk=self.dead.pk).exists())
        self.assertTrue(PushMessageLog.objects.get(id="t-dead").checked)
        # No receipt yet for t-alive: stays pending for the next run.
        self.assertFalse(PushMessageLog.objects.get(id="t-alive").checked)

    @patch("notifications.helper._build_push_client")
    def test_skips_too_recent_too_old_and_checked(self, mock_build):
        from datetime import timedelta

        from django.utils import timezone

        PushMessageLog.objects.filter(id="t-dead").update(date=timezone.now())
        PushMessageLog.objects.filter(id="t-alive").update(
            date=timezone.now() - timedelta(days=2)
        )
        from notifications.helper import process_receipts

        self.assertEqual(process_receipts(), 0)
        mock_build.return_value.check_receipts_multiple.assert_not_called()

        PushMessageLog.objects.update(
            date=timezone.now() - timedelta(minutes=30), checked=True
        )
        self.assertEqual(process_receipts(), 0)
        mock_build.return_value.check_receipts_multiple.assert_not_called()

    @patch("notifications.helper._build_push_client")
    def test_high_failure_rate_logs_error(self, mock_build):
        # 12/60 = 20% failed receipts (> 10%); unregistered devices don't count.
        receipts = [self._receipt(f"x{i}", "error", "MessageTooBig") for i in range(12)]
        receipts += [self._receipt(f"y{i}") for i in range(48)]
        receipts.append(self._receipt("t-dead", "error", "DeviceNotRegistered"))
        mock_build.return_value.check_receipts_multiple.return_value = receipts
        from notifications.helper import process_receipts

        with self.assertLogs("notifications.helper", level="ERROR") as logs:
            process_receipts()
        self.assertTrue(any("High push receipt failure" in m for m in logs.output))

    @patch("notifications.helper._build_push_client")
    def test_low_failure_rate_does_not_alert(self, mock_build):
        receipts = [self._receipt("x0", "error", "MessageTooBig")]
        receipts += [self._receipt(f"y{i}") for i in range(59)]
        mock_build.return_value.check_receipts_multiple.return_value = receipts
        from notifications.helper import process_receipts

        with self.assertLogs("notifications.helper", level="ERROR") as logs:
            process_receipts()
        self.assertFalse(any("High push receipt failure" in m for m in logs.output))

    def test_hourly_schedule_exists(self):
        from django_q.models import Schedule  # type: ignore[reportMissingTypeStubs]

        schedule = Schedule.objects.get(name="process_push_receipts")
        self.assertEqual(schedule.func, "notifications.helper.process_receipts")
        self.assertEqual(schedule.schedule_type, Schedule.HOURLY)


class TaskMonitorViewTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="monitor", password="pw")  # nosec
        self.client = Client()
        self.client.login(request=HttpRequest(), username="monitor", password="pw")  # nosec

    @patch("notifications.services.task_monitor.get_broker")
    @patch("notifications.services.task_monitor.Stat")
    def test_task_monitor_renders(self, mock_stat, mock_broker):
        mock_stat.get_all.return_value = []
        response = self.client.get("/task_monitor")
        self.assertEqual(response.status_code, 200)

    def test_task_monitor_redirects_unauthenticated(self):
        self.client.logout()
        response = self.client.get("/task_monitor")
        self.assertEqual(response.status_code, 302)


class ReceiptsMonitorViewTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="receipts", password="pw")  # nosec
        self.client = Client()
        self.client.login(request=HttpRequest(), username="receipts", password="pw")  # nosec

    @patch("notifications.services.receipts_monitor.check_receipts", return_value=[])
    def test_receipts_monitor_renders(self, _mock):
        response = self.client.get("/receipts_monitor")
        self.assertEqual(response.status_code, 200)

    def test_receipts_monitor_redirects_unauthenticated(self):
        self.client.logout()
        response = self.client.get("/receipts_monitor")
        self.assertEqual(response.status_code, 302)


class NotificationDeviceAdminTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="admin",
            password="pw",  # nosec
        )
        self.client.force_login(self.user)
        NotificationDevice.objects.create(
            expo_token="ExponentPushToken[adminIosAAAAAAAAAAAAA]",
            platform="ios",
            app_build="2610081",
        )
        NotificationDevice.objects.create(
            expo_token="ExponentPushToken[adminAndroidAAAAAAAAA]",
            platform="android",
        )

    def test_changelist_filters_by_platform(self):
        url = "/admin/notifications/notificationdevice/"
        response = self.client.get(url, {"platform": "ios"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "ExponentPushToken[adminIosAAAAAAAAAAAAA]")
        self.assertNotContains(response, "ExponentPushToken[adminAndroidAAAAAAAAA]")

    def test_empty_filter_values_are_labelled_unknown(self):
        response = self.client.get("/admin/notifications/notificationdevice/")
        self.assertEqual(response.status_code, 200)
        # Only the build filter gets an "unknown" option: the Android device
        # has no app_build, but both devices have a platform. Django renders
        # the facet count inline in the option's link text.
        self.assertContains(response, ">unknown (1)</a>", count=1)
        self.assertContains(response, ">unknown", count=1)
        response = self.client.get(
            "/admin/notifications/notificationdevice/", {"app_build": ""}
        )
        self.assertContains(response, "ExponentPushToken[adminAndroidAAAAAAAAA]")
        self.assertNotContains(response, "ExponentPushToken[adminIosAAAAAAAAAAAAA]")

    def test_admin_is_view_only(self):
        device = NotificationDevice.objects.get(platform="ios")
        base = "/admin/notifications/notificationdevice/"
        self.assertEqual(self.client.get(f"{base}add/").status_code, 403)
        self.assertEqual(self.client.get(f"{base}{device.pk}/delete/").status_code, 403)
        # The change page renders read-only rather than 403 (view permission).
        response = self.client.get(f"{base}{device.pk}/change/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="_save"')

    def test_changelist_requires_login(self):
        self.client.logout()
        response = self.client.get("/admin/notifications/notificationdevice/")
        self.assertEqual(response.status_code, 302)


class PushMessageLogAdminTest(TestCase):
    URL = "/admin/notifications/pushmessagelog/"

    def setUp(self):
        from datetime import timedelta

        from django.utils import timezone

        self.user = User.objects.create_superuser(
            username="admin",
            password="pw",  # nosec
        )
        self.client.force_login(self.user)
        devices = [
            NotificationDevice.objects.create(expo_token=f"ExponentPushToken[log{i}]")
            for i in range(3)
        ]
        for i, device in enumerate(devices):
            PushMessageLog.objects.create(
                id=f"fc-{i}",
                to=device,
                title="Volksverpetzer | Faktencheck",
                body="Recent headline",
                data={},
                checked=i == 0,
            )
        PushMessageLog.objects.create(
            id="old-0",
            to=devices[0],
            title="Volksverpetzer | Beitrag",
            body="Old headline",
            data={},
        )
        # auto_now_add ignores a passed date, so move the old row afterwards.
        PushMessageLog.objects.filter(id="old-0").update(
            date=timezone.now() - timedelta(days=40)
        )

    def test_summary_counts_devices_per_push(self):
        response = self.client.get(self.URL)
        self.assertEqual(response.status_code, 200)
        summary = response.context["push_summary"]
        self.assertEqual(len(summary), 1)
        [push] = summary
        self.assertEqual(push["body"], "Recent headline")
        self.assertEqual(push["devices"], 3)
        self.assertEqual(push["checked"], 1)
        self.assertContains(response, 'id="push-summary"')

    def test_times_are_german(self):
        from datetime import datetime, timedelta
        from datetime import timezone as dt_timezone

        from django.utils import timezone

        # 23:30 UTC the day before yesterday is already the next day in Germany.
        sent = (timezone.now() - timedelta(days=2)).astimezone(dt_timezone.utc)
        sent = datetime(sent.year, sent.month, sent.day, 23, 30, tzinfo=dt_timezone.utc)
        PushMessageLog.objects.filter(id__startswith="fc-").update(date=sent)
        german = sent.astimezone(ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y %H:%M")

        response = self.client.get(self.URL)

        # once in the summary, once per device in the list
        self.assertContains(response, german, count=4)

    def test_page_says_that_failures_are_not_included(self):
        self.assertContains(self.client.get(self.URL), "giving up on")

    def test_summary_leaves_out_old_pushes_but_list_shows_them(self):
        response = self.client.get(self.URL)
        self.assertNotIn(
            "Old headline", [p["body"] for p in response.context["push_summary"]]
        )
        response = self.client.get(self.URL, {"q": "Old headline"})
        self.assertContains(response, "ExponentPushToken[log0]")

    def test_admin_is_view_only(self):
        self.assertEqual(self.client.get(f"{self.URL}add/").status_code, 403)
        self.assertEqual(self.client.get(f"{self.URL}fc-0/delete/").status_code, 403)
        response = self.client.get(f"{self.URL}fc-0/change/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="_save"')

    def test_changelist_requires_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.URL).status_code, 302)
