from datetime import timedelta
from zoneinfo import ZoneInfo

from django.contrib import admin
from django.db.models import Count, Max, Min, Q
from django.utils import timezone

from notifications.models import NotificationDevice, PushMessageLog


class UnknownLabelValuesFilter(admin.AllValuesFieldListFilter):
    """Label the "" option "unknown": devices that have not re-registered
    since platform/app_build were added have empty values, which Django
    would otherwise list as a nameless option."""

    def choices(self, changelist):
        for choice in super().choices(changelist):
            # The empty value displays as "", or as " (n)" with facets.
            if choice["query_string"] == changelist.get_query_string(
                {self.lookup_kwarg: ""}, [self.lookup_kwarg_isnull]
            ):
                choice["display"] = f"unknown{choice['display']}"
            yield choice


@admin.register(NotificationDevice)
class NotificationDeviceAdmin(admin.ModelAdmin):
    """Inspect registered push devices, e.g. how many are on each platform or
    build, or whether a given token has registered."""

    list_display = (
        "expo_token",
        "platform",
        "app_build",
        "notification_new_post",
        "notification_new_fact_check",
        "notification_new_pruefpunkt",
        "date",
        "last_seen",
    )
    list_filter = (
        ("platform", UnknownLabelValuesFilter),
        ("app_build", UnknownLabelValuesFilter),
        "notification_new_post",
        "notification_new_fact_check",
        "notification_new_pruefpunkt",
        "last_seen",
    )
    # Facet counts next to each filter option give the per-platform/-build
    # device numbers without a separate report.
    show_facets = admin.ShowFacets.ALWAYS
    search_fields = ("expo_token",)
    ordering = ("-date",)

    # View only: devices are managed by the app through /register, and
    # deleting one would silently stop pushes to that user (and cascade to
    # its PushMessageLog rows).
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


# Per-push summary shown above the log list. Logs older than this are left out
# so the GROUP BY stays cheap on a table that grows by ~20k rows per push.
PUSH_SUMMARY_DAYS = 30
PUSH_SUMMARY_LIMIT = 50
# The server runs in UTC, the editors publish in German time.
GERMAN_TIME = ZoneInfo("Europe/Berlin")


def push_summary(since):
    """One row per push (title + body) sent since `since`: devices reached,
    first and last send, and how many receipts process_receipts has checked.

    A device counts once it got a ticket from Expo. Devices deleted since
    (uninstalled) take their log rows with them, so older pushes shrink a bit.
    """
    return list(
        PushMessageLog.objects.filter(date__gte=since)
        .values("title", "body")
        .annotate(
            devices=Count("pk"),
            checked=Count("pk", filter=Q(checked=True)),
            first_sent=Min("date"),
            last_sent=Max("date"),
        )
        .order_by("-first_sent")[:PUSH_SUMMARY_LIMIT]
    )


@admin.register(PushMessageLog)
class PushMessageLogAdmin(admin.ModelAdmin):
    """Push messages per device, with a summary per push on top: how many
    devices each push reached and how long sending took."""

    change_list_template = "admin/notifications/pushmessagelog/change_list.html"
    list_display = ("sent_at", "title", "body", "to", "checked")
    list_filter = ("title", "checked")
    search_fields = ("body", "to__expo_token")
    date_hierarchy = "date"
    ordering = ("-date",)
    list_select_related = ("to",)
    # Saves the extra COUNT(*) for "x of y" on filtered pages. The paginator still
    # counts the listed rows on every load.
    show_full_result_count = False

    @admin.display(description="Sent (German time)", ordering="date")
    def sent_at(self, obj):
        return obj.date.astimezone(GERMAN_TIME).strftime("%d.%m.%Y %H:%M:%S")

    def changelist_view(self, request, extra_context=None):
        since = timezone.now() - timedelta(days=PUSH_SUMMARY_DAYS)
        extra_context = {
            **(extra_context or {}),
            "push_summary": push_summary(since),
            "push_summary_days": PUSH_SUMMARY_DAYS,
        }
        return super().changelist_view(request, extra_context=extra_context)

    # View only: rows are written by send_push_message and read by
    # process_receipts and the dedup check; editing them would break both.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
