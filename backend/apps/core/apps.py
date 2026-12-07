from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "apps.core"
    label = "core"
    verbose_name = "Core"

    def ready(self):
        from django.db.backends.signals import connection_created

        def sqlite_pragmas(sender, connection, **kwargs):
            # WAL lets the feed thread write while web requests read (development SQLite).
            if connection.vendor == "sqlite":
                with connection.cursor() as cur:
                    cur.execute("PRAGMA journal_mode=WAL;")
                    cur.execute("PRAGMA synchronous=NORMAL;")

        connection_created.connect(sqlite_pragmas)

        from .portguard import check_runserver_port

        check_runserver_port()
