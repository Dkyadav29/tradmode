"""Copy every table from a SQLite database file into the configured default database (MariaDB/MySQL or PostgreSQL).

Used once when moving off the development SQLite file. The target schema must already exist (`manage.py migrate`
against the new DATABASE_URL). Primary keys are preserved so every foreign key, admin log entry and permission keeps
pointing at the same row. Tables that `migrate` pre-populates (content types, permissions) are emptied first so the
copied rows win. Foreign-key checks are switched off for the session on MySQL/MariaDB so the copy order does not
matter; on other backends models are copied in dependency order.

    manage.py copy_database --source-sqlite db.sqlite3 --dry-run     # counts only
    manage.py copy_database --source-sqlite db.sqlite3               # copy and verify
    manage.py copy_database --append-missing                         # after the switch: bring over rows the old
                                                                     # server wrote to SQLite meanwhile (pk > target max)
"""

from __future__ import annotations

import time

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections, models, transaction

BIG_JSON_MODELS = {"quant.SessionForecast", "quant.Experiment", "quant.ResearchRun", "aimonitor.PredictionRun"}


def _dependency_order(model_list):
    """Models whose foreign keys point only at models already placed come first (good enough for a one-off copy)."""
    placed, out = set(), []
    remaining = list(model_list)
    while remaining:
        progress = False
        for m in list(remaining):
            deps = {f.remote_field.model for f in m._meta.get_fields() if getattr(f, "remote_field", None) and f.many_to_one and f.remote_field.model is not m}
            if deps <= placed:
                out.append(m)
                placed.add(m)
                remaining.remove(m)
                progress = True
        if not progress:  # cycle (self references, mutual FKs): append the rest and rely on FK checks being off
            out.extend(remaining)
            break
    return out


class Command(BaseCommand):
    help = "Copy all rows from a SQLite database file into the default database, preserving primary keys."

    def add_arguments(self, parser):
        parser.add_argument("--source-sqlite", default=str(settings.BASE_DIR / "db.sqlite3"))
        parser.add_argument("--batch", type=int, default=5000)
        parser.add_argument("--models", default="", help="Comma-separated app.Model labels to copy (default: all)")
        parser.add_argument("--dry-run", action="store_true", help="Only print source and target row counts")
        parser.add_argument("--append-missing", action="store_true",
                            help="Do not empty target tables; copy only source rows whose primary key is above the target's maximum (append-only tables)")

    def handle(self, *args, source_sqlite, batch, models: str, dry_run, append_missing, **o):
        target = connections["default"]
        if target.vendor == "sqlite" and str(target.settings_dict.get("NAME")) == str(source_sqlite):
            raise CommandError("The default database is the same SQLite file as the source. Set DATABASE_URL to the new database first.")
        connections.databases["copy_source"] = {
            "ENGINE": "django.db.backends.sqlite3", "NAME": source_sqlite, "OPTIONS": {"timeout": 20}, "TIME_ZONE": None,
            "CONN_HEALTH_CHECKS": False, "CONN_MAX_AGE": 0, "AUTOCOMMIT": True, "ATOMIC_REQUESTS": False, "TEST": {},
        }
        source = connections["copy_source"]
        wanted = {x.strip().lower() for x in models.split(",") if x.strip()}
        model_list = [m for m in apps.get_models(include_auto_created=True) if not wanted or m._meta.label_lower in wanted]
        model_list = _dependency_order(model_list)
        src_tables = set(source.introspection.table_names())
        tgt_tables = set(target.introspection.table_names())

        rows = []
        for m in model_list:
            tbl = m._meta.db_table
            if tbl not in src_tables:
                rows.append((m, None, None, "no source table"))
                continue
            if tbl not in tgt_tables:
                rows.append((m, None, None, "NO TARGET TABLE (run migrate)"))
                continue
            n_src = m._base_manager.using("copy_source").count()
            n_tgt = m._base_manager.using("default").count()
            rows.append((m, n_src, n_tgt, ""))
        self.stdout.write(f"{'model':40s} {'source':>9s} {'target':>9s}")
        for m, a, b, note in rows:
            self.stdout.write(f"{m._meta.label:40s} {('-' if a is None else a):>9} {('-' if b is None else b):>9}  {note}")
        if any("NO TARGET" in r[3] for r in rows):
            raise CommandError("Target schema incomplete: run `manage.py migrate` against the new database first.")
        if dry_run:
            self.stdout.write(self.style.WARNING("Dry run: nothing copied."))
            return

        t0 = time.time()
        total = 0
        with target.cursor() as cur:
            if target.vendor == "mysql":
                cur.execute("SET FOREIGN_KEY_CHECKS=0")
                cur.execute("SET UNIQUE_CHECKS=0")
        try:
            for m, n_src, n_tgt, note in rows:
                if n_src is None:
                    continue
                tbl = m._meta.db_table
                src_qs = m._base_manager.using("copy_source").order_by("pk")
                if append_missing:
                    max_pk = m._base_manager.using("default").order_by("-pk").values_list("pk", flat=True).first()
                    if max_pk is not None:
                        src_qs = src_qs.filter(pk__gt=max_pk)
                elif n_tgt:
                    with target.cursor() as cur:
                        cur.execute(f"DELETE FROM {target.ops.quote_name(tbl)}")
                size = 500 if m._meta.label in BIG_JSON_MODELS else batch
                copied = 0
                buf = []
                for obj in src_qs.iterator(chunk_size=size):
                    obj._state.adding = True
                    obj._state.db = None
                    buf.append(obj)
                    if len(buf) >= size:
                        with transaction.atomic(using="default"):
                            m._base_manager.using("default").bulk_create(buf, batch_size=size)
                        copied += len(buf)
                        buf = []
                if buf:
                    with transaction.atomic(using="default"):
                        m._base_manager.using("default").bulk_create(buf, batch_size=size)
                    copied += len(buf)
                total += copied
                n_after = m._base_manager.using("default").count()
                n_src_now = m._base_manager.using("copy_source").count()  # the source may still be receiving writes
                if append_missing:
                    flag = "" if n_after >= n_src_now else self.style.WARNING("  target still behind source")
                else:
                    flag = "" if n_after == n_src_now else self.style.ERROR("  COUNT MISMATCH")
                grew = f" (source grew by {n_src_now - n_src} during the copy)" if n_src_now != n_src else ""
                if copied or flag:
                    self.stdout.write(f"  copied {copied:>8} -> {m._meta.label} (target now {n_after}){grew}{flag}")
        finally:
            with target.cursor() as cur:
                if target.vendor == "mysql":
                    cur.execute("SET UNIQUE_CHECKS=1")
                    cur.execute("SET FOREIGN_KEY_CHECKS=1")
        if target.vendor == "postgresql":
            # sequences do not advance on explicit-PK inserts
            from django.core.management import call_command
            call_command("sqlsequencereset", *sorted({m._meta.app_label for m, a, _, _ in rows if a}), verbosity=0)
            self.stdout.write(self.style.WARNING("PostgreSQL: run the printed sqlsequencereset SQL to advance sequences."))
        self.stdout.write(self.style.SUCCESS(f"Copied {total} rows in {time.time() - t0:.0f}s."))
