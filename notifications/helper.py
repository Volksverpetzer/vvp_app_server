import hashlib
import logging
import os
import time
from datetime import timedelta
from typing import Iterable

import requests
from exponent_server_sdk import (  # type: ignore[reportUnknownParameterType]
    DeviceNotRegisteredError,
    PushClient,
    PushMessage,
    PushReceipt,
    PushServerError,
    PushTicketError,
)
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone
from requests.exceptions import (
    ChunkedEncodingError,
    ConnectionError,
    RequestException,
    Timeout,
)

from .models import NotificationDevice, PushMessageLog

logger = logging.getLogger(__name__)


class ImagePushMessage(PushMessage):
    """PushMessage that also sets Expo's `richContent.image`, `collapseId` and
    `tag` fields.

    exponent_server_sdk 2.2.0 doesn't expose them yet, so this
    overrides get_payload as the SDK's own docstring recommends for
    fields it hasn't caught up with upstream.
    """

    def __new__(
        cls,
        *args,
        image: str | None = None,
        collapse_id: str | None = None,
        tag: str | None = None,
        **kwargs,
    ):
        self = super().__new__(cls, *args, **kwargs)
        self.image = image
        self.collapse_id = collapse_id
        self.tag = tag
        return self

    def get_payload(self):
        payload = super().get_payload()
        if self.image:
            payload["richContent"] = {"image": self.image}
        if self.collapse_id:
            payload["collapseId"] = self.collapse_id
        if self.tag:
            payload["tag"] = self.tag
        return payload


# Without a limit, one hanging request blocks the worker until django-q kills
# the task.
PUSH_REQUEST_TIMEOUT_SECONDS = 30


def _build_push_client() -> PushClient:
    expo_token = os.getenv("EXPO_PUSH_ACCESS_TOKEN")
    if not expo_token:
        return PushClient(timeout=PUSH_REQUEST_TIMEOUT_SECONDS)
    session = requests.Session()
    session.headers.update(
        {
            "accept": "application/json",
            "accept-encoding": "gzip, deflate",
            "content-type": "application/json",
            "Authorization": f"Bearer {expo_token}",
        }
    )
    return PushClient(session=session, timeout=PUSH_REQUEST_TIMEOUT_SECONDS)


# Devices per django-q task. The webhook schedules one task per batch, and
# each async_task call costs ~0.1 s inside the webhook request, so bigger
# batches keep the publish fast. The SDK splits a batch into Expo requests of
# 100 messages (Expo's per-request limit).
PUSH_BATCH_SIZE = 500
# Length of PushMessageLog.title and .body.
PUSH_TEXT_MAX_LENGTH = 256
# Pause after each batch. Reliable matters more than fast here: about 20k devices
# take roughly 15 minutes with one worker. Several containers can send at the
# same time, and this keeps them together well below Expo's limit of 600
# notifications per second, and the readers from all opening the article at once.
PUSH_BATCH_PAUSE_SECONDS = 15
# Waits before retrying a request that failed temporarily. The budget is shared
# by all requests of a batch: about 8 minutes in total, which outlasts a short
# Expo outage (5 minutes on 2026-12-22) and stays well below the django-q
# timeout of 30 minutes.
PUSH_RETRY_DELAYS_SECONDS = (10, 30, 60, 120, 240)


def send_push_message_delayed(
    devices: list[NotificationDevice],
    title: str,
    body: str,
    extra: dict | None = None,
    image: str | None = None,
    channel_id: str | None = None,
):
    """Execute send_push_message, then pause briefly to pace the batches."""
    send_push_message(devices, title, body, extra, image=image, channel_id=channel_id)
    time.sleep(PUSH_BATCH_PAUSE_SECONDS)


def send_push_message(
    devices: list[NotificationDevice],
    title: str,
    body: str,
    extra: dict | None = None,
    image: str | None = None,
    channel_id: str | None = None,
):
    # `channel_id` is the Android notification channel the app created for this
    # push type (new_post / new_fact_check / new_pruefpunkt). Without it Android
    # files the push under a generic "Miscellaneous" channel.
    devices = list(devices)
    # PushMessageLog can't store more. A push that is sent but not logged would
    # go out again on every repeat.
    title = title[:PUSH_TEXT_MAX_LENGTH]
    body = body[:PUSH_TEXT_MAX_LENGTH]
    # Skip devices that already got a push with the same title and body. One
    # query for the whole batch: the latest prior log per device decides.
    prior_logs = (
        PushMessageLog.objects.filter(
            to__in=[d.pk for d in devices], body=body, title=title
        )
        .order_by("to_id", "-date", "-id")
        .values_list("to_id", "data")
    )
    prior_image_by_device: dict[int, str | None] = {}
    for device_id, data in prior_logs:
        if device_id in prior_image_by_device:
            continue
        prior_data = data if isinstance(data, dict) else {}
        prior_image_by_device[device_id] = prior_data.get("image")

    devices_to_notify = [d for d in devices if d.pk not in prior_image_by_device]
    skipped_count = len(devices) - len(devices_to_notify)
    mismatched_prior_images = {
        prior_image
        for prior_image in prior_image_by_device.values()
        if prior_image != image
    }

    if mismatched_prior_images:
        logger.warning(
            "send_push_message: skipped re-fire for title=%s body=%s "
            "(%d device(s) already notified) — new image=%s differs from "
            "previously sent image(s)=%s; those devices will NOT be resent",
            title,
            body,
            skipped_count,
            image,
            mismatched_prior_images,
        )

    # If no devices to notify, return early
    if not devices_to_notify:
        if not mismatched_prior_images:
            logger.info("No new devices to notify with title=%s", title)
        return

    logger.info(
        "send_push_message: sending title=%s body=%s image=%s to %d device(s)",
        title,
        body,
        image,
        len(devices_to_notify),
    )
    client = _build_push_client()
    retry_delays = iter(PUSH_RETRY_DELAYS_SECONDS)
    article_id = _article_id(title, body, extra)

    def build_message(device: NotificationDevice) -> PushMessage:
        return ImagePushMessage(  # type: ignore[reportUnknownParameterType]
            to=device.expo_token,
            body=body,
            title=title,
            data=extra,
            image=image,
            channel_id=channel_id,
            # A second copy replaces the first instead of showing twice: iOS goes
            # by collapseId, Android by tag. No collapseId for Android, where FCM
            # keeps only four of them for an offline device and drops the rest.
            collapse_id=article_id if device.platform == "ios" else None,
            tag=article_id,
        )

    first_error: Exception | None = None
    # One request at a time, logged right away: publish_multiple would drop the
    # tickets of the requests that went through when a later one fails, and a
    # retry would then notify those devices twice.
    for start in range(0, len(devices_to_notify), PushClient.DEFAULT_MAX_MESSAGE_COUNT):
        chunk = devices_to_notify[start : start + PushClient.DEFAULT_MAX_MESSAGE_COUNT]
        other_app: set[str] = set()
        while True:
            # Look again before every attempt: devices may be gone since the
            # batch was scheduled, or another worker may have notified them
            # while this one was waiting.
            pending = [
                device
                for device in _still_to_notify(chunk, title, body)
                if device.expo_token not in other_app
            ]
            if not pending:
                break
            try:
                responses = client.publish_multiple([build_message(d) for d in pending])
            except (PushServerError, RequestException) as exc:
                rejected = _tokens_of_other_apps(exc) - other_app
                if rejected:
                    # Expo sent nothing. Repeat at once without those devices.
                    other_app |= rejected
                    logger.warning(
                        "send_push_message: leaving out device(s) that belong to "
                        "another app: ids=%s",
                        [d.pk for d in pending if d.expo_token in rejected],
                    )
                    continue
                delay = next(retry_delays, None) if _is_temporary(exc) else None
                if delay is None:
                    logger.error(
                        "send_push_message: giving up on %d device(s) for title=%s "
                        "body=%s: %r, errors=%s, response_data=%s",
                        len(pending),
                        title,
                        body,
                        exc,
                        getattr(exc, "errors", None),
                        getattr(exc, "response_data", None),
                    )
                    first_error = first_error or exc
                    break
                logger.warning(
                    "send_push_message: temporary error for %d device(s), "
                    "retrying in %d s: %r",
                    len(pending),
                    delay,
                    exc,
                )
                time.sleep(delay)
            else:
                _log_tickets(pending, responses, title, body, extra, image)
                break

    if first_error:
        # Marks the django-q task as failed, so the queue repeats it later. The
        # devices that were notified are skipped then.
        raise first_error


def _article_id(title: str, body: str, extra: dict | None) -> str:
    """Same ID for every push about the same article. APNs allows 64 bytes."""
    key = (extra or {}).get("url") or f"{title}\n{body}"
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def _still_to_notify(
    devices: list[NotificationDevice], title: str, body: str
) -> list[NotificationDevice]:
    """The given devices that still exist and have no log for this push yet."""
    already_sent = PushMessageLog.objects.filter(
        to=OuterRef("pk"), title=title, body=body
    )
    return list(
        NotificationDevice.objects.filter(
            ~Exists(already_sent), pk__in=[d.pk for d in devices]
        ).order_by("pk")
    )


def _tokens_of_other_apps(exc: Exception) -> set[str]:
    """Tokens to leave out after Expo refused a request because it mixes apps.

    Expo names the tokens of each app. The one with the most tokens is ours;
    the others are stray registrations (e.g. Mimikama app devices in the
    Volksverpetzer database). Empty for any other error or without a majority.
    """
    for error in getattr(exc, "errors", None) or []:
        if (
            not isinstance(error, dict)
            or error.get("code") != "PUSH_TOO_MANY_EXPERIENCE_IDS"
        ):
            continue
        details = error.get("details")
        if not isinstance(details, dict):
            continue
        groups = sorted(
            (tokens for tokens in details.values() if isinstance(tokens, list)),
            key=len,
            reverse=True,
        )
        if len(groups) > 1 and len(groups[0]) > len(groups[1]):
            return {token for tokens in groups[1:] for token in tokens}
    return set()


def _is_temporary(exc: Exception) -> bool:
    """Whether a retry can help: rate limit, server error, timeout or lost
    connection."""
    if isinstance(exc, (ConnectionError, Timeout, ChunkedEncodingError)):
        return True
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return isinstance(status, int) and (status == 429 or status >= 500)


def _log_tickets(
    devices: list[NotificationDevice],
    responses,
    title: str,
    body: str,
    extra: dict | None,
    image: str | None,
) -> None:
    # Map responses back to devices. A failed ticket must not stop the loop:
    # every message before and after it was already sent, and without its log
    # row a later re-fire would push it a second time and process_receipts
    # would never check it.
    logs: list[PushMessageLog] = []
    unregistered: list[int] = []
    failed = 0
    for device, response in zip(devices, responses):
        try:
            # We got a response back, but we don't know whether it's an error
            # yet. This call raises errors so we can handle them with normal
            # exception flows.
            response.validate_response()
        except DeviceNotRegisteredError:
            # The app was uninstalled or the token invalidated.
            logger.info("Device no longer registered: %s", device.expo_token)
            unregistered.append(device.pk)
            continue
        except PushTicketError as exc:
            # Encountered some other per-notification error.
            failed += 1
            logger.error(
                "PushTicketError for token=%s, message=%s, extra=%s, response=%s",
                device.expo_token,
                title,
                extra,
                exc.push_response._asdict(),
            )
            continue
        except Exception:
            # Encountered some other error.
            failed += 1
            logger.exception(
                "Unexpected error for token=%s, message=%s, extra=%s",
                device.expo_token,
                title,
                extra,
            )
            continue
        logs.append(
            PushMessageLog(
                to=device,
                body=body,
                title=title,
                data={"ticket": response.__dict__, **(extra or {}), "image": image},
                id=response.id,
                checked=False,
            )
        )

    _save_logs(logs)
    if unregistered:
        NotificationDevice.objects.filter(pk__in=unregistered).delete()
    if failed:
        logger.error(
            "send_push_message: %d of %d ticket(s) failed for title=%s body=%s",
            failed,
            len(devices),
            title,
            body,
        )


def _save_logs(logs: list[PushMessageLog]) -> None:
    try:
        with transaction.atomic():
            PushMessageLog.objects.bulk_create(logs)
        return
    except IntegrityError:
        # Usually a device that was deleted during the request. These pushes are
        # out, so keep every other log: without it a repeat notifies again.
        logger.warning("send_push_message: saving %d log(s) one by one", len(logs))
    for log in logs:
        try:
            with transaction.atomic():
                log.save(force_insert=True)
        except IntegrityError as exc:
            logger.warning("send_push_message: could not log %s: %s", log.pk, exc)


def check_receipts(responses: Iterable[PushMessage]):
    client = _build_push_client()
    try:
        # check_receipts_multiple, not check_receipts: the latter posts with a
        # bare requests.post, bypassing the client's session and with it the
        # Authorization header that enhanced push security requires.
        receipts = client.check_receipts_multiple(list(responses))
        logger.debug("Received %d receipts", len(receipts))
        if not receipts:
            return []
        errors = [receipt for receipt in receipts if receipt.status != "ok"]
        for error in errors:
            logger.error("Receipt error: %s", error)
        logger.warning("Failing percentage: %.2f%%", 100 * len(errors) / len(receipts))
        return errors
    except PushServerError as exc:
        # Encountered some other per-notification error.
        logger.error(
            "PushServerError in check_receipts: errors=%s, response_data=%s",
            exc.errors,
            exc.response_data,
        )
        raise
    except Exception as exc:
        logger.exception("Unexpected error in check_receipts: %s", exc)
        raise


# Expo needs a few minutes to produce receipts and keeps them for about a day,
# so only messages in that window are checked. Messages without a receipt yet
# stay unchecked and are picked up by the next run.
RECEIPT_MIN_AGE = timedelta(minutes=15)
RECEIPT_MAX_AGE = timedelta(days=1)
# Above this share of failed receipts (with enough receipts to be meaningful)
# a run logs an ERROR, which error tracking turns into an alert. Unregistered
# devices are normal churn and don't count as failures.
RECEIPT_ALERT_RATE = 0.10
RECEIPT_ALERT_MIN_COUNT = 50


def process_receipts() -> int:
    """Check pending push receipts and delete devices Expo reports as
    DeviceNotRegistered (app uninstalled, token invalidated).

    Runs on an hourly django-q schedule (migration 0008). A device that is
    still in use re-registers on its next app launch, so deleting one is safe.

    Returns:
        int: number of deleted devices
    """
    now = timezone.now()
    logs = list(
        PushMessageLog.objects.filter(
            checked=False,
            date__lte=now - RECEIPT_MIN_AGE,
            date__gt=now - RECEIPT_MAX_AGE,
        )
    )
    if not logs:
        return 0

    # check_receipts_multiple splits the IDs into requests of 1000, Expo's
    # getReceipts limit, and returns the combined receipts.
    receipts = _build_push_client().check_receipts_multiple(logs)
    device_by_log = {log.id: log.to_id for log in logs}
    unregistered: set[int] = set()
    failed = 0
    for receipt in receipts:
        if receipt.is_success():
            continue
        details = receipt.details if isinstance(receipt.details, dict) else {}
        if details.get("error") == PushReceipt.ERROR_DEVICE_NOT_REGISTERED:
            device_id = device_by_log.get(receipt.id)
            if device_id is not None:
                unregistered.add(device_id)
        else:
            failed += 1
            logger.error("Receipt error: %s", receipt)

    # Mark before deleting: the delete cascades to the device's log rows.
    PushMessageLog.objects.filter(id__in=[r.id for r in receipts]).update(checked=True)
    NotificationDevice.objects.filter(id__in=unregistered).delete()
    if (
        len(receipts) >= RECEIPT_ALERT_MIN_COUNT
        and failed / len(receipts) > RECEIPT_ALERT_RATE
    ):
        logger.error(
            "High push receipt failure rate: %d/%d receipts failed",
            failed,
            len(receipts),
        )
    logger.info(
        "process_receipts: %d message(s), %d receipt(s), %d unregistered",
        len(logs),
        len(receipts),
        len(unregistered),
    )
    return len(unregistered)
