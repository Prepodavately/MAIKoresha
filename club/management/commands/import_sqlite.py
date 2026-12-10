import hashlib
import json
import tempfile
from contextlib import contextmanager
from itertools import batched
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection, connections, models, transaction
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder


ARCHIVE = "projects_application_archive"
LEDGER = "club_sqlite_import"
SNAPSHOT_UPGRADES = {
    ("club", "0020_postgresql"), ("club", "0021_thumbnail_lease"), ("club", "0022_registration"),
    ("club", "0023_emailcode_pending_password"), ("club", "0024_optional_profile_skills"), ("club", "0025_remove_hh"),
    ("club", "0026_project_created_at"), ("club", "0026_career_fields"),
    ("club", "0027_career_constraints"), ("club", "0028_merge_careers_and_projects"),
    ("club", "0029_project_submission"), ("club", "0030_registration_invitation"),
    ("projects", "0004_project_spotlight"), ("projects", "0005_project_detail_image"),
}
BASELINE = {
    "club_groupdirectoryentry": ("course", "code", "source"),
    "club_skill": ("slug", "name", "category"),
    "django_content_type": ("app_label", "model"),
    "auth_permission": ("content_type__app_label", "content_type__model", "codename", "name"),
}


@contextmanager
def sqlite_connection(alias, name):
    conf = {"ENGINE": "django.db.backends.sqlite3", "NAME": name}
    connections.databases[alias] = connections.configure_settings({"default": conf})["default"]
    try:
        yield connections[alias]
    finally:
        connections[alias].close()
        del connections[alias]
        del connections.databases[alias]


def catalog(registry=apps):
    return {m._meta.db_table: m for m in registry.get_models(include_auto_created=True)
            if m._meta.managed and not m._meta.proxy}


def check_empty(tables):
    # Compare migration-created reference data with a freshly migrated database.
    with sqlite_connection("baseline", ":memory:"):
        call_command("migrate", database="baseline", verbosity=0, interactive=False, skip_checks=True)
        for table, model in tables.items():
            rows = model._base_manager
            if table in BASELINE:
                fields = BASELINE[table]
                clean = set(rows.using("baseline").values_list(*fields))
                if set(rows.using("default").values_list(*fields)) == clean:
                    continue
            elif not rows.using("default").exists():
                continue
            raise CommandError(f"Destination contains existing data in {table}.")


def check_source(source, tables):
    names = set(source.introspection.table_names())
    if names - {ARCHIVE, "django_migrations"} != set(tables):
        raise CommandError("Snapshot tables differ from this release.")
    with source.cursor() as cur:
        cur.execute("PRAGMA integrity_check")
        if cur.fetchall() != [("ok",)]:
            raise CommandError("Invalid SQLite snapshot.")
        cur.execute("PRAGMA foreign_key_check")
        if cur.fetchone():
            raise CommandError("Source contains a broken foreign key.")
        for table, model in tables.items():
            cur.execute(f'PRAGMA table_info("{table}")')
            expected = {f.column for f in model._meta.local_concrete_fields}
            if {r[1] for r in cur.fetchall()} != expected:
                raise CommandError(f"Snapshot columns differ for {table}.")
    return ARCHIVE in names


@contextmanager
def current_snapshot(source):
    source_history = set(MigrationRecorder(source).applied_migrations())
    target_history = set(MigrationRecorder(connection).applied_migrations())
    if source_history - target_history or target_history - source_history - SNAPSHOT_UPGRADES:
        raise CommandError("Source and destination migration histories do not match this release.")
    if source_history == target_history:
        yield source
        return

    # Apply the same migrations as an in-place upgrade, keeping the checksummed backup intact.
    historical = MigrationLoader(source).project_state(nodes=list(source_history)).apps
    check_source(source, catalog(historical))
    with tempfile.TemporaryDirectory() as folder, sqlite_connection("upgrade", Path(folder) / "copy.sqlite3") as copy:
        copy.ensure_connection()
        source.connection.backup(copy.connection)
        call_command("migrate", database=copy.alias, verbosity=0, interactive=False, skip_checks=True)
        yield copy


def transfer_table(model, src, dst):
    fields = [f.attname for f in model._meta.local_concrete_fields]
    source = model._base_manager.using(src).order_by("pk")
    target = model._base_manager.using(dst).order_by()
    count = 0
    for row in source.iterator(chunk_size=256):
        # raw preserves auto_now/auto_now_add and explicit through-model IDs.
        row.save_base(using=dst, raw=True, force_insert=True)
        count += 1
    if target.count() != count:
        raise CommandError(f"Row count mismatch in {model._meta.db_table}.")
    # Match by PK so database collation and insertion order do not affect verification.
    pk_index = fields.index(model._meta.pk.attname)
    for batch in batched(source.values_list(*fields).iterator(chunk_size=256), 256):
        expected = {row[pk_index]: row for row in batch}
        saved = target.filter(pk__in=expected).values_list(*fields)
        if expected != {row[pk_index]: row for row in saved}:
            raise CommandError(f"Row content mismatch in {model._meta.db_table}.")
    return count


def transfer_archive(source, target):
    columns = "id, created_at, opening_id, profile_id"
    count = 0
    with source.cursor() as old, target.cursor() as new:
        old.execute(f"SELECT {columns} FROM {ARCHIVE} ORDER BY id")
        while rows := old.fetchmany(256):
            new.executemany(f"INSERT INTO {ARCHIVE} ({columns}) VALUES (%s,%s,%s,%s)", rows)
            for pk, stamp, opening, profile in rows:
                new.execute(f"SELECT created_at, opening_id, profile_id FROM {ARCHIVE} WHERE id=%s", [pk])
                actual, actual_opening, actual_profile = new.fetchone()
                if str(actual) != str(stamp) or (opening, profile) != (actual_opening, actual_profile):
                    raise CommandError("Archived application mismatch.")
            count += len(rows)
    return count


def reset_sequences(cur, source, tables):
    with source.cursor() as old:
        old.execute("SELECT name, seq FROM sqlite_sequence")
        high_water = dict(old.fetchall())
    quote = connection.ops.quote_name
    for table, model in tables.items():
        pk = model._meta.pk
        if isinstance(pk, models.AutoField):
            cur.execute("SELECT pg_get_serial_sequence(%s, %s)", [table, pk.column])
            seq = cur.fetchone()[0]
            cur.execute(f"SELECT coalesce(max({quote(pk.column)}),0) FROM {quote(table)}")
            next_id = max(cur.fetchone()[0], high_water.get(table, 0)) + 1
            # Unlike setval(), RESTART rolls back with the import transaction.
            cur.execute(f"ALTER SEQUENCE {seq} RESTART WITH {next_id:d}")


class Command(BaseCommand):
    help = "Import a backup_db SQLite snapshot into a freshly migrated PostgreSQL instance."

    def add_arguments(self, parser):
        parser.add_argument("snapshot", nargs="?", type=Path)
        parser.add_argument("--instance", required=True, choices=["main", "demo"])
        parser.add_argument("--status", action="store_true")

    def handle(self, *args, **opts):
        instance = opts["instance"]
        if connection.vendor != "postgresql" or instance != ("demo" if settings.DEMO_MODE else "main"):
            raise CommandError("Selected environment does not match the PostgreSQL target.")
        with connection.cursor() as cur:
            cur.execute("SELECT current_setting('maikoresha.instance', true)")
            if cur.fetchone()[0] != instance:
                raise CommandError("PostgreSQL database instance marker does not match --instance.")
            cur.execute(f"SELECT instance FROM {LEDGER}")
            marker = cur.fetchone()
        if marker and marker[0] != instance:
            raise CommandError("Target was imported for a different instance.")
        if opts["status"]:
            return "ready" if marker else "pending"
        path = opts["snapshot"]
        if marker or not path:
            raise CommandError("Provide a snapshot and a fresh destination.")
        try:
            with path.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            meta = json.loads(path.with_suffix(path.suffix + ".json").read_text(encoding="utf-8"))
            if meta != {"instance": instance, "engine": "sqlite", "sha256": digest}:
                raise CommandError("Snapshot checksum or instance is incorrect.")
            with (
                sqlite_connection("snapshot", path.resolve().as_uri() + "?mode=ro") as source,
                current_snapshot(source) as snapshot,
            ):
                with transaction.atomic(using=snapshot.alias), transaction.atomic(), connection.cursor() as cur:
                    tables = catalog()
                    has_archive = check_source(snapshot, tables)
                    names = ", ".join(connection.ops.quote_name(t) for t in sorted({*tables, ARCHIVE, LEDGER}))
                    cur.execute(f"LOCK TABLE {names} IN ACCESS EXCLUSIVE MODE")
                    for table in (ARCHIVE, LEDGER):
                        cur.execute(f"SELECT 1 FROM {table} LIMIT 1")
                        if cur.fetchone():
                            raise CommandError("Destination already populated.")
                    check_empty(tables)
                    cur.execute("SET CONSTRAINTS ALL DEFERRED")
                    for table in BASELINE:
                        cur.execute(f'DELETE FROM "{table}"')
                    counts = {table: transfer_table(model, snapshot.alias, "default") for table, model in tables.items()}
                    if has_archive:
                        counts[ARCHIVE] = transfer_archive(snapshot, connection)
                    cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
                    reset_sequences(cur, source, tables)
                    cur.execute(f"INSERT INTO {LEDGER} (instance, digest) VALUES (%s,%s)", [instance, digest])
        except (OSError, ValueError, DatabaseError) as error:
            raise CommandError(f"Import failed ({type(error).__name__}); no data committed.") from None
        self.stdout.write(json.dumps(counts, sort_keys=True))
