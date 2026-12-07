"""Small SQL dialect helpers so the few raw queries in this project run on SQLite, MariaDB/MySQL and PostgreSQL.

Everything else goes through the ORM; these cover date arithmetic and weekday extraction, which the ORM cannot
express portably inside the CTEs the data-quality scan uses."""

from __future__ import annotations

from django.db import connection


def weekday_expr(col: str) -> str:
    """SQL expression for the day of week of `col`: 0 = Sunday ... 6 = Saturday on every backend."""
    v = connection.vendor
    if v == "sqlite":
        return f"cast(strftime('%%w', {col}) as integer)"
    if v == "mysql":
        return f"(DAYOFWEEK({col}) - 1)"
    if v == "postgresql":
        return f"extract(dow from {col})::int"
    raise NotImplementedError(f"weekday_expr: unsupported database vendor {v}")


def date_add_expr(col: str, days: int) -> str:
    """SQL expression for `col` shifted by `days` (negative allowed)."""
    v = connection.vendor
    if v == "sqlite":
        return f"date({col}, '{days:+d} days')"
    if v == "mysql":
        return f"DATE_ADD({col}, INTERVAL {days} DAY)"
    if v == "postgresql":
        return f"({col} + interval '{days} days')"
    raise NotImplementedError(f"date_add_expr: unsupported database vendor {v}")


def is_weekend_expr(col: str) -> str:
    return f"{weekday_expr(col)} IN (0, 6)"
