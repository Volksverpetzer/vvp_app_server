# [1.11.0](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.10.3...v1.11.0) (2026-12-23)


### Features

* **Push log in the admin** — `/admin/notifications/pushmessagelog/` lists the pushes of the last 30 days with the devices reached and how long sending took, and every message per device below. View only, in German time. Failed sends are not included ([#145](https://github.com/Volksverpetzer/vvp_app_server/pull/145))


### Bug Fixes

* **New-post pushes** — reliable, without doubles, and in roughly 15 minutes instead of over an hour for about 20,000 devices ([#144](https://github.com/Volksverpetzer/vvp_app_server/pull/144)):
  * Temporary Expo errors (429, 5xx, timeouts, lost connections) are retried for about 8 minutes. After that the queue repeats the batch up to twice, about 40 minutes apart.
  * Right before every attempt the devices are checked again, so nobody who already got the push gets it a second time and deleted devices are skipped.
  * Each push carries an ID per article (`tag`, plus `collapseId` for iPhones), so a second copy replaces the first on the phone.
  * Requests to Expo have a 30 s timeout. Before, a hanging request blocked the worker for up to 30 minutes.
  * The webhook loads the device list once and retries queueing a batch, so no devices are skipped while scheduling.
  * Queue settings: `max_attempts` is 3 instead of 1, and `bulk` is 1 instead of 10, so a container that shuts down holds up one batch instead of ten.
  * Background: on 2026-12-22 Expo was unavailable for about five minutes and up to 1,400 devices never got the push.
  * ⚠️ **Deploy:** not while a push is being sent. An interrupted batch is only repeated after about 40 minutes.


# [1.10.3](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.10.2...v1.10.3) (2026-12-22)


### Bug Fixes

* **Plausible counts** — favs, stats and regions are served from the cache instead of asking Plausible on every request ([#146](https://github.com/Volksverpetzer/vvp_app_server/pull/146)):
  * `favs` and `regions` are refreshed after 1 h. `stats` are refreshed after 5 min for posts less than a day old, then after 30 min plus a fiftieth of the post's age, at most 1 day. `shares` stay at 5 min.
  * All four are kept for 7 days and served while Plausible refuses. A count that was never stored still answers 502.
  * App (`?site=volksverpetzer.de`) and website (no parameter) share one entry per page, and the database cache holds up to 20,000 entries instead of 300.
  * Background: on 2026-12-22 the counts answered 502 because Plausible refused calls beyond 600 per hour.
  * ⚠️ **Deploy:** the cache keys of `favs`, `stats` and `shares` change, so these counts start without stored values. Deploy in a quiet hour.
* **Payments** — follow-ups from the failed donations of 2026-12-18 to 2026-12-20 ([#148](https://github.com/Volksverpetzer/vvp_app_server/pull/148)):
  * If Stripe refuses, `/paymentIntent` logs one line (`Stripe payment intent failed: …`) and answers 502 instead of a 500 with a traceback.
  * `web=true` no longer registers the Apple Pay domain before each payment; a failure there blocked the donation.
  * Removed `createSubscription`, which had no route.


### Chores

* **Dependencies** — urllib3 2.8.1 (security release), stripe 17.2.0 (pins API version `2026-12-16.endive`), django-axes 9.1.1, ruff 0.17.8 and transitive updates ([#147](https://github.com/Volksverpetzer/vvp_app_server/pull/147))


# [1.10.2](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.10.1...v1.10.2) (2026-12-15)


### Bug Fixes

* **Plausible failures** — all Plausible endpoints (`/proxy/shares`, `links`, `stats`, `favs`, `regions`, `map`) go through one call that logs Plausible's status code and the start of its answer, once per failed call ([#140](https://github.com/Volksverpetzer/vvp_app_server/pull/140)):
  * After a refusal (quota or rate limit, auth), a 5xx, invalid JSON or a network error, Plausible isn't called for 60 s, or for its `Retry-After` (seconds or HTTP-date) up to 1 h, per process. Stored counts are served meanwhile; counts without a stored value answer 502 at once instead of holding a Gunicorn thread for up to 10 s. A 400/404/422 starts no pause.
  * `/proxy/stats/` asks WordPress for the post date only after Plausible answered, and `/proxy/map` queries Plausible before downloading the GeoJSON and loading geopandas/matplotlib.
  * Background: on 2026-12-15 the account went over its Plausible quota; uncached share counts answered 502 and the logs didn't say why.


### Chores

* **Dependencies** — google-api-python-client 2.204.1, ruff 0.17.7, django-stubs 6.1.3 ([#139](https://github.com/Volksverpetzer/vvp_app_server/pull/139))


# [1.10.1](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.10.0...v1.10.1) (2026-12-11)


### Bug Fixes

* **Reel copies** — follow-ups from the Reels review ([#136](https://github.com/Volksverpetzer/vvp_app_server/pull/136)):
  * `/proxy/instaById` copies a not yet copied Reel only within 8 s, so a deep link to a brand-new Reel no longer waits for the whole copy (up to 45 s). If it takes longer, the answer has no `video_url` and the next feed build copies the Reel. The wait for Bunny's answer after an upload is now capped by the time left too.
  * A Reel whose copy fails is no longer retried on every feed build: the new `ReelCopyFailure` model counts failures, and builds wait 10 min after the first, doubling up to 24 h, without using one of the 3 upload slots. A successful copy clears the record. A copy aborted at instaById's 8 s deadline doesn't count. The records are listed in the admin; deleting one lets the next build try again at once.
  * A database error other than `IntegrityError` after a successful upload is logged and the Reel still gets its `video_url`, instead of the whole feed request failing with 500. Errors reading or writing the failure records are logged too.
  * ⚠️ **Deploy:** runs migration `proxycache.0004_reelcopyfailure`.


# [1.10.0](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.9.1...v1.10.0) (2026-12-09)


### Changes

* **Instagram Reels via Bunny** — `/proxy/instaFeed` and `/proxy/instaById` now give each Reel (`VIDEO` post) a `video_url` on our own Bunny video zone, so the app plays Reels without loading anything from Meta. The server copies each Reel's MP4 into the Bunny storage zone once (streamed, at most 3 new Reels per feed build, within a time budget) and records it in the new `MirroredReel` model; a Reel that isn't copied yet gets no `video_url`. Copying is off unless all four `BUNNY_VIDEO_*` variables are set, so the Mimikama server is unchanged ([#131](https://github.com/Volksverpetzer/vvp_app_server/pull/131))
  * ⚠️ **Deploy:** runs migration `proxycache.0003_mirroredreel`, and needs `BUNNY_VIDEO_STORAGE_ZONE`, `BUNNY_VIDEO_STORAGE_HOST`, `BUNNY_VIDEO_PUBLIC_URL` and the secret `BUNNY_VIDEO_STORAGE_KEY` on the Volksverpetzer container.
* **Startup log for Reel copying** — each process start logs `Reel copying is on`, or `Reel copying is off: … not set` naming the missing or empty `BUNNY_VIDEO_*` variables (names only, never values) ([#132](https://github.com/Volksverpetzer/vvp_app_server/pull/132))


### Bug Fixes

* **Reel upload deadline** — the 45 s limit for copying Reels during a feed build was only checked between downloaded chunks, so a stalled download from Meta could hold the build for another 30 s. A timer now cuts the download off at the deadline ([#135](https://github.com/Volksverpetzer/vvp_app_server/pull/135))


### Chores

* **Dependencies** — Django 6.1.4, google-api-python-client 2.203.0, pandas-stubs 3.1.2.261202 ([#130](https://github.com/Volksverpetzer/vvp_app_server/pull/130))


# [1.9.1](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.9.0...v1.9.1) (2026-12-03)


### Changes

* **Region map: shares or views** — `/proxy/map` and `/proxy/regions` take `?metric=views|shares` for the app's Geteilt/Gelesen toggle. The default stays `views`, so older app versions get the same map; an unknown value returns 400. Each metric has its own cache key. Views now count the `pageview` and legacy `pageviews` events (like `/stats/`), which picks up app reads sent under the old event name; shares count `Share` events. All 16 states are always listed (0 when there were no events) and Plausible's unknown-region row is dropped. Quartiles are computed over ranks so ties still give four groups. The CSV value column keeps its name `pageviews` for older apps ([#127](https://github.com/Volksverpetzer/vvp_app_server/pull/127))
  * ⚠️ **Deploy order:** this must be live before an app build with the toggle ships, otherwise the app shows the views map under "Geteilt".


### Bug Fixes

* **Cache read-through under threads** — when a request found a value only in the DB cache, it copied it into memory with `set`, which could overwrite a newer value another thread had just stored via `cache_set` (possible since Gunicorn serves requests on threads in 1.9.0). It now uses `LocMemCache.add`, which is atomic and keeps the newer value. Analytics entries refreshed themselves after 5 minutes anyway, so the effect was short-lived stale data ([#126](https://github.com/Volksverpetzer/vvp_app_server/pull/126))


### Chores

* **Dependencies** — geopandas 1.2.1. cryptography 51 waits until atproto allows it (atproto 0.0.75 requires `cryptography<51`) ([#128](https://github.com/Volksverpetzer/vvp_app_server/pull/128))


# [1.9.0](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.8.1...v1.9.0) (2026-12-02)


### Changes

* **Concurrent requests** — Gunicorn runs one `gthread` worker with 8 threads instead of its default single sync worker, which served one request at a time per container while Scaleway queued the rest. Gunicorn's `--timeout` drops from 600 s to 120 s (a stuck-worker check; Scaleway's container timeout still caps each request). Workers, threads and timeout can be overridden per container via `WEB_CONCURRENCY`, `GUNICORN_THREADS` and `GUNICORN_TIMEOUT`. Set the container's max concurrency in Scaleway to about 8 to match ([#119](https://github.com/Volksverpetzer/vvp_app_server/pull/119))
* **Lower memory use** — geopandas, pandas, matplotlib and shapely are only imported when `/proxy/map` renders, instead of in every process (Gunicorn and the qcluster worker) at startup: about 75 MB less per process in a local measurement. `/proxy/stats/` no longer needs pandas to parse WordPress dates. Map rendering draws on a matplotlib `Figure` under a per-process lock, since matplotlib isn't thread-safe; concurrent requests that waited reuse the fresh image ([#122](https://github.com/Volksverpetzer/vvp_app_server/pull/122))


### Bug Fixes

* **Cache expiry after restarts** — a value read back from the persistent DB cache stayed in memory for a full day, so after a deploy a 30-minute response (e.g. the Mimikama podcast feed after 1.8.1) could be served for a day. The DB copy now stores its expiry and memory keeps it only for the time left; entries written before this release are read from the DB until they expire there ([#121](https://github.com/Volksverpetzer/vvp_app_server/pull/121))
  * ⚠️ **Rollback:** the DB cache format changed, and 1.8.1 can't read it: it would serve the stored wrapper as the response. When rolling back to 1.8.1, clear the persistent cache (`cache_table`) together with the rollback.
* **Reported version** — `/` reported `1.8.0` on 1.8.1: `prepare.sh` used `sed -i -e … \s`, which macOS' BSD sed runs as a silent no-op (and leaves an `__init__.py-e` backup). It now uses perl and fails if the version wasn't written


### Chores

* **Deploy** — the deploy job waits until the Scaleway container is idle before updating it (a second merge shortly after the first used to fail with `409 transient state`), then waits until it is `ready` and fails on `error` with Scaleway's message. One 15-minute deadline per container, 30 s per request; `locked` containers are not touched ([#123](https://github.com/Volksverpetzer/vvp_app_server/pull/123))
* **Dependencies** — pandas 3.1.2, plus transitive patch/minor updates: cyclonedx-python-lib 11.14.0, opentelemetry-api 1.45.3, python-discovery 1.9.9 ([#120](https://github.com/Volksverpetzer/vvp_app_server/pull/120))


# [1.8.1](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.8.0...v1.8.1) (2026-12-01)


### Changes

* **Podcast feed** — `/proxy/podcastFeed` now also returns each episode's full show notes (sources, links, outro) as HTML in a new `content_html` field, taken from the RSS `content:encoded`. Podigee's `<description>` only holds the plain-text intro, which stays in `description` for the feed card and older app versions. Line breaks inside a paragraph become `<br>`; `content_html` is `null` when an episode has none. The app shows it in [vvp_app#834](https://github.com/Volksverpetzer/vvp_app/pull/834) ([#115](https://github.com/Volksverpetzer/vvp_app_server/pull/115))


### Chores

* **Dependencies** — coverage 7.18.0 (glob patterns in `[run] source`, report fixes; our config doesn't use either), plus transitive patch/minor updates: cyclonedx-python-lib 11.13.0, filelock 4.3.2, fonttools 4.69.1, packaging 26.4, platformdirs 4.14.9, python-discovery 1.9.8, virtualenv 21.15.14


# [1.8.0](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.7.9...v1.8.0) (2026-11-24)


### Changes

* **Article stats** — `/proxy/stats/` now counts the app's article reads, not only the website's. It sums Plausible's built-in `pageview` event and the app's custom `pageviews` event, which the app sends today; the app switches to `pageview` in [vvp_app#788](https://github.com/Volksverpetzer/vvp_app/pull/788), and both keep counting once it does. ([#112](https://github.com/Volksverpetzer/vvp_app_server/pull/112))


### Chores

* **Dependencies** — stripe 17.1.0 (pins API version `2026-11-18.endive`, same major as before), coverage 7.17.4, ruff 0.17.6; ruff pre-commit hook v0.17.6 to match the locked ruff (Dependabot [#111](https://github.com/Volksverpetzer/vvp_app_server/pull/111), landed with [#112](https://github.com/Volksverpetzer/vvp_app_server/pull/112))
* **Dependencies** — django-axes 9.1.0 (internal cleanup; no setting changes), coverage 7.17.5, plus transitive patch/minor updates: certifi 2026.11.20, charset-normalizer 3.5.3, filelock 4.3.1, google-auth 2.63.1, platformdirs 4.14.8, pydantic 2.14.4, pydantic-core 2.50.5, python-discovery 1.9.7, pyyaml 6.0.4, tlds 2026112100, types-pyyaml 6.0.12.20261122, virtualenv 21.15.12


# [1.7.9](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.7.8...v1.7.9) (2026-11-18)


### Changes

* **Region map** — swap the colors of the two top tiers on `/proxy/map`: "Vorreiter" (top quartile) is now `#DB2685` and "Überdurchschnittlich" `#EE8FBE`. Matches `regionMapColors` in `@volksverpetzer/design-tokens` 0.11.0, which the app's legend uses ([#107](https://github.com/Volksverpetzer/vvp_app_server/pull/107))
* **Instagram media proxy** — answer `410 Gone` for plain `/proxy/media_url` links (no `post_id`, issued before [#41](https://github.com/Volksverpetzer/vvp_app_server/pull/41)) whose Instagram CDN URL has expired (`oe=`), without fetching it; cacheable for an hour. These come from old browser copies, bookmarks and favorites in older app versions and can't be refreshed. A `400 Failed to fetch media URL.` now only means a link that should have worked. Links with `post_id` keep the fresh-URL retry ([#108](https://github.com/Volksverpetzer/vvp_app_server/pull/108))


### Chores

* **Dependencies** — gunicorn 27.0.1 (major: rejects a `Transfer-Encoding` that doesn't end in `chunked`, which our clients don't send) and stripe 17.0.0 (major: pickled `StripeObject`s no longer keep the API key; we never pickle them), atproto 0.0.75, google-api-python-client 2.202.0, coverage 7.17.3, ruff 0.17.5, plus transitive patch/minor updates ([#107](https://github.com/Volksverpetzer/vvp_app_server/pull/107))
* **Dependencies** — transitive patch/minor updates: cachecontrol 0.15.0 (bug fixes; only used by pip-audit), filelock 4.2.11, numpy 2.5.5, virtualenv 21.15.7; ruff pre-commit hook v0.17.5 to match the locked ruff
* **Dependencies** — python-dateutil 4.0.0 (major release, pulled in by pandas and matplotlib; requires Python 3.11+, drops `six`, stricter `isoparse`). The server doesn't call dateutil directly, and pandas parses the WordPress `date_gmt` ISO timestamps itself ([#103](https://github.com/Volksverpetzer/vvp_app_server/pull/103))
* **Tests** — render the real `/proxy/map` PNG and check that the quartiles use the palette in order, so near-identical colors can't come back unnoticed ([#103](https://github.com/Volksverpetzer/vvp_app_server/pull/103), updated for the swap in [#107](https://github.com/Volksverpetzer/vvp_app_server/pull/107))


# [1.7.8](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.7.7...v1.7.8) (2026-11-10)


### Bug Fixes

* **Region map** — make the top quartile of `/proxy/map` distinguishable from the second: "Vorreiter" states were `#D31C74` and "Überdurchschnittlich" states `#DB2685`, which are nearly identical. The top quartile is now a light pink `#EE8FBE`; the app's legend mirrors these colors ([#100](https://github.com/Volksverpetzer/vvp_app_server/pull/100), app: [vvp_app#717](https://github.com/Volksverpetzer/vvp_app/pull/717))


### Chores

* **Dependencies** — coverage 7.17.2, pandas 3.1.1, ruff 0.17.4 (Dependabot [#99](https://github.com/Volksverpetzer/vvp_app_server/pull/99), landed with [#100](https://github.com/Volksverpetzer/vvp_app_server/pull/100))
* **Dependencies** — transitive patch/minor updates: click 8.5.1, dnspython 2.9.2, filelock 4.2.9, google-api-core 2.44.0, platformdirs 4.14.5, py-serializable 2.2.0, pydantic 2.14.3, pydantic-core 2.50.4, python-discovery 1.9.5, typing-inspection 0.4.5, virtualenv 21.15.6; ruff pre-commit hook v0.17.4 to match the locked ruff. python-dateutil stays at 2.9 (4.0 is a major release pulled in by pandas/matplotlib)
* **Docs** — README: the Bunny pull zones' "Disable Cookies" setting must be off, otherwise `Set-Cookie` is stripped and the admin login loops back to the login page (with a `curl` check); `GET` views that must return a fresh response on each call need `@never_cache` ([#98](https://github.com/Volksverpetzer/vvp_app_server/pull/98))


# [1.7.7](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.7.6...v1.7.7) (2026-11-04)


### Features

* **Admin** — lock out an IP for one hour after 5 failed logins on `/admin/` and `/accounts/` (django-axes, HTTP `429`, even with the right password). Lockouts are per IP rather than per user so nobody can lock staff out on purpose, use `REMOTE_ADDR` so a forged `X-Forwarded-For` can't get around them, and attempts while locked don't extend the hour. Only failed attempts are stored; unlock early with `python manage.py axes_reset_ip <ip>` ([#90](https://github.com/Volksverpetzer/vvp_app_server/pull/90))
* **Notifications** — log an `ERROR` ("High push receipt failure rate") when more than 10% of at least 50 push receipts in a run failed, so delivery problems that raise no exception show up in the container logs and can be alerted on once error tracking is set up. `DeviceNotRegistered` receipts are normal churn and don't count as failures ([#63](https://github.com/Volksverpetzer/vvp_app_server/pull/63))


### Bug Fixes

* **Payments** — never cache `/paymentIntent`. The app requests it with `GET`, which `EdgeCacheControlMiddleware` marked `public, max-age=300`; behind the Bunny pull zone, every donor choosing the same amount within five minutes received the same `client_secret`, i.e. the same Stripe PaymentIntent, so after the first donor paid the others' payments could fail. The view is now `@never_cache` ([#96](https://github.com/Volksverpetzer/vvp_app_server/pull/96))


### Chores

* **Security** — fix all 74 open Dependabot alerts in transitive dependencies: pillow 13.0.0, certifi 2026.10.23, filelock 4.2.7, pyasn1 0.6.5, virtualenv 21.15.2 ([#91](https://github.com/Volksverpetzer/vvp_app_server/pull/91))
* **Dependencies** — Django 6.1.3 (security release), django-axes 9.0.0, stripe 16.1.0 (pins Stripe API version `2026-10-28.endive`), pandas 3.1.0, atproto 0.0.73, ruff 0.17.3 and transitive updates; pre-commit hooks updated to match ([#91](https://github.com/Volksverpetzer/vvp_app_server/pull/91)); coverage 7.17.1 ([#93](https://github.com/Volksverpetzer/vvp_app_server/pull/93))
* **Dependabot** — also update the `uv` dependencies weekly, with minor and patch updates grouped into one PR ([#91](https://github.com/Volksverpetzer/vvp_app_server/pull/91))
* **Dependencies** — enforce a one-day cooldown in uv (`exclude-newer = "24 hours"`), so `uv lock` never picks a release younger than a day; require uv 0.13 or newer ([#95](https://github.com/Volksverpetzer/vvp_app_server/pull/95))
* **Docs** — document the Bunny CDN setup in front of the API in the README, including why a Scaleway custom domain must not sit behind Bunny ([#89](https://github.com/Volksverpetzer/vvp_app_server/pull/89))


# [1.7.6](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.7.5...v1.7.6) (2026-10-13)


### Bug Fixes

* **Notifications** — send a resized featured image (`medium_large`, falling back to `large`, then the `og:image`) in the push's `richContent.image`. Android drops notification images above roughly 1 MB when the app is closed or in the background, and full-size featured images are routinely 1.3-1.7 MB, so those pushes arrived without a picture; with the app in the foreground the app downloads the image itself, which is why it showed there. The resized URL is read from the featured media embedded in the existing post request (`_embed=wp:featuredmedia`), so the webhook makes no extra request ([#86](https://github.com/Volksverpetzer/vvp_app_server/pull/86))


# [1.7.5](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.7.4...v1.7.5) (2026-10-13)


### Bug Fixes

* **Caching** — send `Cache-Control: no-store` on all redirects, so the CDN edge never caches them. Bunny had cached HTTPS redirects whose `Location` pointed back at the requested URL for six days, sending the app into redirect loops on `/proxy/favs`, `/proxy/stats` and `/proxy/shares`. `EdgeCacheControlMiddleware` now sits above `SecurityMiddleware` so it also sees the `SECURE_SSL_REDIRECT` response; a `Cache-Control` header set by a view is left alone ([#83](https://github.com/Volksverpetzer/vvp_app_server/pull/83))
* **Admin** — label the empty `platform` / `app_build` filter option in the notification device admin "unknown" instead of showing a bare count ([#82](https://github.com/Volksverpetzer/vvp_app_server/pull/82))


### Chores

* **Dependencies** — refresh the lock within existing ranges: django-bootstrap5 26.4, google-auth 2.62.0, numpy 2.5.4, pydantic 2.14.1, pre-commit 4.7.0 and transitive updates


### Tests

* **Fact Check** — mock the Google Fact Check API in `factApi` tests instead of calling it live, which made CI fail on timeouts ([#82](https://github.com/Volksverpetzer/vvp_app_server/pull/82))


# [1.7.4](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.7.3...v1.7.4) (2026-10-09)


### Features

* **Notifications** — delete devices that Expo reports as `DeviceNotRegistered` in a push receipt (app uninstalled, token invalidated). An hourly django-q schedule (`process_push_receipts`, created by migration `0008`) checks receipts for pushes sent 15 minutes to 24 hours ago; other receipt errors are only logged. Previously only ticket-level errors removed devices, so uninstalled apps kept a slot in every push batch. The `check_receipts` management command now does the same ([#80](https://github.com/Volksverpetzer/vvp_app_server/pull/80))
* **Notifications** — store `last_seen` on `NotificationDevice`, updated on every `/register` call (each app launch while notifications are allowed), and show and filter it in the device admin. Existing devices fill in on their next launch; it is not used for pruning ([#80](https://github.com/Volksverpetzer/vvp_app_server/pull/80))


### Bug Fixes

* **Notifications** — receipt checks now send the `EXPO_PUSH_ACCESS_TOKEN`: the SDK's `check_receipts` posted without the client session and its `Authorization` header, so it is replaced by `check_receipts_multiple`, which also batches IDs in groups of 1000 ([#80](https://github.com/Volksverpetzer/vvp_app_server/pull/80))


# [1.7.3](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.7.2...v1.7.3) (2026-10-09)


### Chores

* **Crawlers** — serve a `robots.txt` that disallows all crawlers. The domain only serves the app's API, and crawlers were following the signed `/proxy/media_url` links embedded on volksverpetzer.de with mangled query strings, filling the logs with 400s ([#77](https://github.com/Volksverpetzer/vvp_app_server/pull/77))
* **Notifications** — remove the no-op `delete_group("notifications")` call from the new-post webhook. It only cleared the group label on finished task records and never cancelled queued batches, despite reading as if it did ([#76](https://github.com/Volksverpetzer/vvp_app_server/pull/76))


# [1.7.2](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.7.1...v1.7.2) (2026-10-09)


### Chores

* **Notifications** — rename the Expo push API access token variable from `EXPO_TOKEN` to `EXPO_PUSH_ACCESS_TOKEN`, so it no longer shares a name with the EAS CLI token in the app's CI. The old name is no longer read: set `EXPO_PUSH_ACCESS_TOKEN` on the production and Mimikama containers before deploying, because without it the server silently sends unauthenticated pushes. The token test now checks the `Authorization` header instead of only that a client was built ([#73](https://github.com/Volksverpetzer/vvp_app_server/pull/73))


# [1.7.1](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.7.0...v1.7.1) (2026-10-09)


### Features

* **Notifications** — store the platform (`os`) and native build number (`version`) that the app already sends with every `/register` call as `platform` / `app_build` on `NotificationDevice`; the server previously dropped both. The new columns have a database-level default, so old instances still serving during a deploy (or after a rollback) can keep inserting devices, and empty or malformed values are ignored instead of wiping stored data or failing the registration. Existing devices fill in on their next registration ([#69](https://github.com/Volksverpetzer/vvp_app_server/pull/69))
* **Admin** — view-only Django admin for notification devices: list, search by token, and filter by platform, build and notification settings, with per-option counts ([#70](https://github.com/Volksverpetzer/vvp_app_server/pull/70))


### Chores

* **Dependencies** — lock refresh within declared ranges (`django` 6.1.2, `djangorestframework` 3.18.3, `pydantic` 2.14.0, `shapely` 2.2.0, `google-api-core`, `google-auth` and others); `stripe` 16 is left out as a major bump ([#71](https://github.com/Volksverpetzer/vvp_app_server/pull/71))


# [1.7.0](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.6.2...v1.7.0) (2026-10-05)


### Features

* **Deploy** — the Mimikama server now runs as its own Scaleway container (own database, since `NotificationDevice` has no per-app column) and is updated together with production on every `main` deploy, so it can't drift behind like the Azure deployment did. A preflight step fails the deploy before any container is touched if a service-ID secret is missing, and `cancel-in-progress` is now off so a run can't be cancelled between the production and Mimikama updates ([#66](https://github.com/Volksverpetzer/vvp_app_server/pull/66))


### Chores

* **Azure** — remove the Azure App Service deployment (`build-mimikama.yml`, built from a `mimikama` branch that no longer existed) and the Azure hosts from `ALLOWED_HOSTS` ([#66](https://github.com/Volksverpetzer/vvp_app_server/pull/66))
* **Legacy fake reports** — remove the legacy fake-report triage UI ([#62](https://github.com/Volksverpetzer/vvp_app_server/pull/62))
* **Admin** — use Django admin theme variables in the task and receipts monitor pages ([#65](https://github.com/Volksverpetzer/vvp_app_server/pull/65))
* **Dependencies** — lock refresh within declared ranges, minimums raised for `cryptography`, `google-api-python-client`, `ruff` and `django-stubs` ([#66](https://github.com/Volksverpetzer/vvp_app_server/pull/66))


# [1.6.2](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.6.1...v1.6.2) (2026-09-29)


### Features

* **Notifications** — send an Android `channelId` per push type (`new_pruefpunkt` for Prüfpunkt posts, `new_fact_check` for Volksverpetzer fact-checks, `new_post` otherwise), so Android files pushes under the app's per-type channels instead of the generic "Miscellaneous" fallback ([#58](https://github.com/Volksverpetzer/vvp_app_server/pull/58))
* **Mimikama** — support the Mimikama deployment on Scaleway: allow `mimikama.volksverpetzer-app.de`, add `mimikama.org` to the new-post webhook (posts titled "Mimikama | Beitrag" and sent to all `new_post` devices, since Mimikama has a single article switch), and add the `mimikama_org` Instagram feed account ([#59](https://github.com/Volksverpetzer/vvp_app_server/pull/59))


### Bug Fixes

* **Notifications** — `extra` no longer overwrites the canonical `image` stored in `PushMessageLog.data` ([#58](https://github.com/Volksverpetzer/vvp_app_server/pull/58))


### Chores

* **Tests** — cover the image comparison in the push-message dedup ([#60](https://github.com/Volksverpetzer/vvp_app_server/pull/60))


# [1.6.1](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.6.0...v1.6.1) (2026-09-25)


### Features

* **YouTube** — include video statistics (view counts) in the `ytAPI` proxy, for the view-count badge on the app's YouTube feed cards ([#53](https://github.com/Volksverpetzer/vvp_app_server/pull/53))
* **Notifications** — log the fetched `og_image` for every new-post webhook and warn when a re-fired webhook is deduped while carrying a different image, to diagnose pushes arriving without their image ([#55](https://github.com/Volksverpetzer/vvp_app_server/pull/55))


### Chores

* **Dependencies** — lock refresh within declared ranges, and removal of unused dependencies (`llama-index` and its plugins, `openai`, `pinecone`, `Mastodon.py`, `markdown2`, `postgres`) ([#52](https://github.com/Volksverpetzer/vvp_app_server/pull/52))


# [1.6.0](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.5.0...v1.6.0) (2026-09-14)


### Bug Fixes

* **Notifications** — send the article image via Expo's top-level `richContent` field instead of nesting it in the notification's `data` payload; the image was already being fetched from the post's `og:image` but never reached Android's native big-picture rendering because of where it was placed ([#47](https://github.com/Volksverpetzer/vvp_app_server/pull/47))
* **Dependencies** — remove the unused `newspaper4k` dependency (never imported anywhere in this codebase), which was the only reason `lxml`/`lxml-html-clean` were pulled in; both currently carry an open High-severity CVE (XXE via default parser config; a `javascript:` URL sanitization bypass) only fixable by crossing a major version this repo deliberately caps below, so removing the unused branch closes both outright instead of deferring them ([#49](https://github.com/Volksverpetzer/vvp_app_server/pull/49))


### Chores

* **Dependencies** — migrate dependency management from an unpinned `requirements.txt` to `uv` (`pyproject.toml` + committed `uv.lock`), so builds are reproducible and version bumps are deliberate, reviewable changes instead of silent drift on every deploy; Docker, CI, and the Mimikama/Azure workflow all switched to `uv sync`/`uv export`. Also bumps `cryptography` 46 → 50, fixing 4 known CVEs on the previous version (a certificate-chain verification bypass, a PKCS7-decrypt timing oracle, an exponential-blowup DoS in chain resolution, and a bundled vulnerable OpenSSL) ([#48](https://github.com/Volksverpetzer/vvp_app_server/pull/48))
* **Dependencies** — routine lock refresh to the latest patch/minor versions within already-declared ranges, no major bumps (`contourpy`, `coverage`, `django-stubs`, `jiter`, `matplotlib`, `tzdata`) ([#49](https://github.com/Volksverpetzer/vvp_app_server/pull/49))


# [1.5.0](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.4.0...v1.5.0) (2026-09-07)


### Bug Fixes

* **Instagram proxy** — retry expired Instagram media URLs before giving up. Some media get noticeably shorter-lived signed CDN URLs than others in the same batch, so a `media_url` embedded on the WordPress side could already be expired even though our cache entry was still fresh; the proxy now does one retry, re-fetching that single post directly from the Instagram Graph API for a freshly signed URL before failing. Backward compatible with links generated before this deploy ([#41](https://github.com/Volksverpetzer/vvp_app_server/pull/41))
* **Podcast** — parse the podcast feed XML with `defusedxml` instead of `ElementTree.fromstring` to avoid XXE risk on network-fetched content ([#43](https://github.com/Volksverpetzer/vvp_app_server/pull/43))
* **Deploy** — stop passing the registry-endpoint image ref through a job output; GitHub Actions silently drops job outputs containing secrets, which was leaving the sha-tagged image ref blank for the deploy step. The ref is now reconstructed inline wherever it's used ([#39](https://github.com/Volksverpetzer/vvp_app_server/pull/39))
* **Deploy** — add a concurrency group to the deploy job, keyed by branch, so an older run's deploy can no longer finish after a newer one's and move the container backwards ([#40](https://github.com/Volksverpetzer/vvp_app_server/pull/40))


### Chores

* **CI** — rename `test-and-release.yml` to `test-and-deploy.yml` and deploy by PATCHing the container's `registry_image` to the sha-tagged image instead of POSTing a bare `/deploy` trigger against a static `:latest`/`:staging` tag, so a concurrent push to the other branch can't get deployed to the wrong service; switch the Docker base to `python:3.12-slim` and loosen `.python-version` to `3.12` so it stays in sync with the floating base image ([#38](https://github.com/Volksverpetzer/vvp_app_server/pull/38))
* **CI** — align GitHub Actions workflow step/job naming style with `vvp_app` (icon-prefixed names, no logic changes) ([#36](https://github.com/Volksverpetzer/vvp_app_server/pull/36))
* **Scripts** — replace `add_ip_to_scaleway_allowlist.sh` with the shared `@volksverpetzer/whitelist-ip` CLI published from `vvp_tools`; `make allowlist` now delegates to `npx @volksverpetzer/whitelist-ip` ([#37](https://github.com/Volksverpetzer/vvp_app_server/pull/37))
* **Dependabot** — add `cooldown.default-days` to all ecosystems that were missing it (mainly `github-actions`), matching the pattern already used for npm/uv ([#42](https://github.com/Volksverpetzer/vvp_app_server/pull/42))


# [1.4.0](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.3.1...v1.4.0) (2026-07-23)


### Bug Fixes

* **Startup** — stop the Django-Q worker gracefully on shutdown. The container startup no longer `exec`s Gunicorn as PID 1 (which left the `qcluster` worker to be force-killed); it now runs both as child processes, forwards `SIGTERM`/`SIGINT` to each, and waits for Gunicorn to finish draining before exiting ([#26](https://github.com/Volksverpetzer/vvp_app_server/issues/26))
* **ytAPI** — filter the YouTube feed to regular videos by actual duration (YouTube's own <=3min Shorts threshold) instead of the unreliable `"#shorts"` description-tag check, which let genuine Shorts through ([#31](https://github.com/Volksverpetzer/vvp_app_server/pull/31))


### Features

* **Podcast** — new `/proxy/podcastFeed` endpoint that fetches the podcast RSS feed (the Volksverpetzer Podigee feed by default, configurable via the `PODCAST_FEED_URL` env var) and serves parsed episodes as JSON for the app's new podcast home-feed section. Cached for 30 minutes under a constant cache key (query strings cannot bypass or evict the cache), returns a controlled `502` on upstream or parse failures, normalizes naive `pubDate` timezones to UTC, and validates `itunes:duration` values ([#27](https://github.com/Volksverpetzer/vvp_app_server/pull/27))
* **Rate limiting** — add a `RATELIMIT_ENABLE` env toggle to disable API rate limits for local development/testing; defaults to enabled. Parsing is strict: only explicit true/false values are accepted and anything else raises at startup, so a typo can never silently disable rate limiting ([#26](https://github.com/Volksverpetzer/vvp_app_server/issues/26))
* **YouTube channel** — add a `YT_CHANNEL_ID` env var (mirrors `PODCAST_FEED_URL`) so the `ytAPI` endpoint's source channel is configurable per deployment (e.g. Mimikama) without a code change; both it and `PODCAST_FEED_URL` now fall back to the default instead of passing a whitespace-only value downstream ([#29](https://github.com/Volksverpetzer/vvp_app_server/pull/29))


### Chores

* **Scripts** — consolidate shell scripts under `scripts/` (merge the `run_add_ip.sh` wrapper into `add_ip_to_scaleway_allowlist.sh`, move `startup.sh`/`dev_startup.sh`), make them runnable from any directory, and have the Docker `CMD` call `scripts/startup.sh`; update the Makefile, README, and `.env.sample` accordingly ([#26](https://github.com/Volksverpetzer/vvp_app_server/issues/26))
* **ALLOWED_HOSTS** — drop the stale `pruefpunkt.org` entry (never legitimately reaches this server as a Host header) and gate the Android-emulator dev alias behind `DEBUG`, while keeping `127.0.0.1`/`localhost` available in all environments so production health/liveness checks aren't affected ([#28](https://github.com/Volksverpetzer/vvp_app_server/pull/28), [#33](https://github.com/Volksverpetzer/vvp_app_server/pull/33))
* **CI** — bump `actions/setup-python` from v6 to v7 ([#30](https://github.com/Volksverpetzer/vvp_app_server/pull/30))


# [1.3.1](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.3.0...v1.3.1) (2026-07-09)


### Bug Fixes

* **Report a fake** — return a non-2xx status (`400` for invalid input, `502` for a failed/duplicate Asana post) from the legacy `/reportFake` endpoint instead of `200`; old app clients only inspect the response body for an `id` and treated any `200` as success, then polled `/statusFake/undefined` and got a `404` ([#23](https://github.com/Volksverpetzer/vvp_app_server/issues/23))


# [1.3.0](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.2.0...v1.3.0) (2026-07-06)


### Features

* **Contact** — add a generic `contact` endpoint (`report_fake`, `app_feedback`, `other`) that files each submission as an Asana task, with per-category board sections and client metadata (app variant, version, platform) captured for triage
* **Report a fake** — route submissions to Asana instead of Mailgun email; new and legacy app reports now converge in one Asana inbox

> **⚠️ Breaking (ops):** report-a-fake now posts to Asana, not Mailgun. Set `ASANA_TOKEN` and `ASANA_PROJECT_GID` (and optionally the `ASANA_SECTION_*` gids) and remove the obsolete `MAILGUN_DOMAIN`/`MAILGUN_RECEIVER`/`MAILGUN_TOKEN` vars.


### Chores

* **Report a fake** — mark the report → triage → Bluesky publish pipeline as legacy, kept for older app versions
* **Docs** — document the Asana env vars in `.env.sample` and drop the obsolete Mailgun entries


# [1.2.0](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.1.0...v1.2.0) (2026-06-24)


### Features

* **Bluesky** — support multiple accounts in the bluesky proxy via `?account=` (mirrors the Instagram multi-account support); removed the unused `botFeed` endpoint ([#2](https://github.com/Volksverpetzer/vvp_app_server/issues/2))

> **⚠️ Breaking (ops):** the Bluesky bot env vars were renamed `BOT_BSKY_HANDLE`/`BOT_BSKY_PWD` → `BSKY_BOT_HANDLE`/`BSKY_BOT_PWD`. Update your deployment config when upgrading or bot fact-check links (`/statusFake`) will be missing.
* **Notifications** — add a Prüfpunkt push-notification opt-in (`new_pruefpunkt`), registered via the existing settings payload (older clients that omit the key keep their current value); the new-post webhook now derives the source site from the post permalink and routes Prüfpunkt posts to the opted-in device cohort ([#2](https://github.com/Volksverpetzer/vvp_app_server/issues/2))
* **Analytics** — the Plausible `links` endpoint is now site-aware, selecting the Plausible site via `?site=` instead of being pinned to `volksverpetzer.de` ([#12](https://github.com/Volksverpetzer/vvp_app_server/issues/12))


### Bug Fixes

* **Instagram** — return `502` instead of a cacheable `200` when the Instagram API still errors after the token-refresh retry, so a failed fetch is no longer masqueraded as success ([#4](https://github.com/Volksverpetzer/vvp_app_server/issues/4))
* **Cache** — never cache upstream error responses returned as HTTP `200` with an `{"error": ...}` body, preventing a transient upstream error from being pinned for the full cache TTL ([#9](https://github.com/Volksverpetzer/vvp_app_server/issues/9))
* **Cache** — replay cached non-dict (list) bodies with `safe=False`; a cache hit on a list feed payload previously raised `TypeError` instead of serving the cached response ([#3](https://github.com/Volksverpetzer/vvp_app_server/issues/3))
* **Instagram** — update the active token row per account in `initializeToken` instead of inserting a new row on every re-init, so repeated upstream errors no longer grow the `InstaToken` table ([#5](https://github.com/Volksverpetzer/vvp_app_server/issues/5))


### Chores

* Remove the unused `instaMemeFeed` endpoint — the meme feed is no longer used by the app ([#1](https://github.com/Volksverpetzer/vvp_app_server/issues/1))
* **Tests** — cover the partial-token-refresh fallback to the per-account env token ([#6](https://github.com/Volksverpetzer/vvp_app_server/issues/6))
* **CI** — scope the workflow `GITHUB_TOKEN` to `contents: read` ([#10](https://github.com/Volksverpetzer/vvp_app_server/issues/10))
* **CI** — bump `actions/checkout` from 6 to 7 ([#8](https://github.com/Volksverpetzer/vvp_app_server/issues/8))
* Add MIT license


# [1.1.0](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.0.1...v1.1.0) (2026-06-11)


### Features

* **Instagram** — support multiple Instagram accounts in the insta proxy: `instaFeed` and `instaById` accept an `?account=` parameter (`volksverpetzer` default, `pruefpunkt`) with per-account token storage, refresh, and `INSTAGRAM_ACCESS_TOKEN_PRUEFPUNKT` env token ([#117](https://github.com/Volksverpetzer/vvp_app_server/issues/117))
* **Admin** — register `InstaToken` in the Django admin so stored Instagram tokens can be inspected and deleted without container shell access; token values stay hidden ([#117](https://github.com/Volksverpetzer/vvp_app_server/issues/117))
* **Ops** — add `make allowlist` and scripts to add the current public IP to the Scaleway database allowlist, configured via `SCALEWAY_API_KEY`, `SCALEWAY_INSTANCE_ID` and `SCALEWAY_REGION` ([#119](https://github.com/Volksverpetzer/vvp_app_server/issues/119))


# [1.0.1](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.0.0...v1.0.1) (2026-06-08)


### Bug Fixes

* Fix wrong TTL — cache TTL is in seconds, not milliseconds ([#113](https://github.com/Volksverpetzer/vvp_app_server/issues/113))
* Run `migrate` and `createcachetable` on container startup ([#112](https://github.com/Volksverpetzer/vvp_app_server/issues/112))
* DB SSL options, OPTIONS merge, and rate limit middleware ([#110](https://github.com/Volksverpetzer/vvp_app_server/issues/110))
* Webhook input validation: guard post dict, title field, post_name type, non-string link/image_url
* Notification stats: raise_for_status, URL/body fallback, case-insensitive auth, guard link field
* Taxonomies validation and method restriction on webhook endpoint
* Fix KeyError when NOTIFICATION_BEARER env var is missing
* Use URL-based lookup for notification delivery stats
* Normalize categories to dict before membership check


# [1.0.0](https://github.com/Volksverpetzer/vvp_app_server/compare/v1.0.0-rc.1...v1.0.0) (2025-04-22)


### Features

* **Bluesky** — Bluesky view and URL persistence
* **TikTok** — TikTok API integration with cover images
* **Instagram** — Instagram Meme Feed
* **X/Twitter** — X link support
* **Notifications** — push notifications with deeplinks, batched sending via Django Q cluster, subscription management, token init from env
* **Fake reports** — REST framework fake report endpoint, response handling, publish/delete fakes, Triage View
* **Fact checking** — AI fact search endpoint, Google Fact API with caching
* **Payments** — Stripe web support, personal shares, receipt validation
* **Email** — Mailgun integration
* **Infrastructure** — CORS support, configurable allowed hosts, YouTube feed ordering and caching improvements, info endpoint with version
