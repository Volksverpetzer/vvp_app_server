import time

from django.db import migrations, models
from django.db.utils import IntegrityError, OperationalError

INDEX = models.Index(fields=["body"], name="pushmessagelog_body_idx")
MAX_CONFLICTS = 10


def _index_is_valid(cursor):
    """True/False for an existing index, None if there is none."""
    cursor.execute(
        "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)",
        [INDEX.name],
    )
    row = cursor.fetchone()
    return row[0] if row else None


def create_index(apps, schema_editor):
    """Build the index without blocking pushes, and survive being interrupted.

    Migrations run whenever a container starts. A plain AddIndexConcurrently
    fails if a second container starts during the build, and forever after if
    the first one is stopped halfway: that leaves an invalid index behind, and
    the next run stops at "already exists". The server would not start then.

    Containers that start at the same moment can also deadlock, or collide on
    the index name. The one that loses looks again and waits for the other.
    """
    model = apps.get_model("notifications", "PushMessageLog")
    if schema_editor.connection.vendor != "postgresql":
        schema_editor.add_index(model, INDEX)
        return

    table = schema_editor.quote_name(model._meta.db_table)
    name = schema_editor.quote_name(INDEX.name)
    conflicts = 0
    with schema_editor.connection.cursor() as cursor:
        while True:
            cursor.execute(
                "SELECT 1 FROM pg_stat_progress_create_index "
                "WHERE relid = to_regclass(%s)",
                [table],
            )
            in_progress = cursor.fetchone() is not None
            valid = _index_is_valid(cursor)
            if valid:
                return
            if in_progress:
                # Another container is building it.
                time.sleep(2)
                continue
            if valid is None:
                sql = (
                    f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {table} (body)"
                )
            else:
                sql = f"DROP INDEX CONCURRENTLY IF EXISTS {name}"
            try:
                cursor.execute(sql)
            except (IntegrityError, OperationalError) as exc:
                # 40P01: deadlock detected, 23505: same name at the same time.
                code = getattr(exc.__cause__, "pgcode", None)
                conflicts += 1
                if code not in ("40P01", "23505") or conflicts > MAX_CONFLICTS:
                    raise
                time.sleep(1)


def drop_index(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        schema_editor.remove_index(
            apps.get_model("notifications", "PushMessageLog"), INDEX
        )
        return
    name = schema_editor.quote_name(INDEX.name)
    schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")


class Migration(migrations.Migration):
    # CREATE INDEX CONCURRENTLY can't run inside a transaction.
    atomic = False

    dependencies = [("notifications", "0008_schedule_process_receipts")]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(create_index, drop_index)],
            state_operations=[
                migrations.AddIndex(model_name="pushmessagelog", index=INDEX)
            ],
        )
    ]
