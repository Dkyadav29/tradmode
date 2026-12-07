"""Refuse to start `runserver` on a port another server already listens on.

On Windows two processes can bind the same 127.0.0.1 port without an error; requests then go to
either server at random, and the TrdoMode frontend gets 404/500 responses and false sign-outs
from the other application. This check makes the clash loud instead of silent.
"""

from __future__ import annotations

import os
import re
import socket
import sys

DEFAULT_ADDR, DEFAULT_PORT = "127.0.0.1", 8000


def runserver_target(argv: list[str]) -> tuple[str, int] | None:
    """(address, port) runserver will bind, or None when argv is not a runserver call."""
    if "runserver" not in argv:
        return None
    rest = [a for a in argv[argv.index("runserver") + 1:] if not a.startswith("-")]
    if not rest:
        return DEFAULT_ADDR, DEFAULT_PORT
    m = re.fullmatch(r"(?:\[?([^\]]*?)\]?:)?(\d+)", rest[0])
    if not m:
        return None
    addr = m.group(1) or DEFAULT_ADDR
    return ("127.0.0.1" if addr in ("0", "0.0.0.0", "") else addr), int(m.group(2))


def port_in_use(addr: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((addr, port), timeout=timeout):
            return True
    except OSError:
        return False


def check_runserver_port(argv: list[str] | None = None, environ=os.environ) -> None:
    """Exit with a clear message if runserver's port is taken. Only the outer (autoreloader) process
    checks: the inner process restarts on every code change while the old one is shutting down."""
    argv = sys.argv if argv is None else argv
    target = runserver_target(argv)
    if target is None or environ.get("RUN_MAIN") == "true" or environ.get("TRDOMODE_SKIP_PORT_CHECK"):
        return
    addr, port = target
    if port_in_use(addr, port):
        sys.stderr.write(
            f"\nTrdoMode: another server is already listening on {addr}:{port}.\n"
            f"Two servers on one port make requests go to either at random (HTTP 404/500, sign-outs).\n"
            f"Stop the other server, or start TrdoMode on a free port:  python manage.py runserver {port + 1}\n\n"
        )
        raise SystemExit(1)
