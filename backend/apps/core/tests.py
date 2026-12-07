import socket

from django.test import SimpleTestCase

from .portguard import check_runserver_port, port_in_use, runserver_target


class PortGuardTests(SimpleTestCase):
    """Regression: two servers on 127.0.0.1:8000 sent TrdoMode requests to another app (HTTP 500/404)."""

    def test_parses_runserver_targets(self):
        self.assertEqual(runserver_target(["manage.py", "runserver"]), ("127.0.0.1", 8000))
        self.assertEqual(runserver_target(["manage.py", "runserver", "8001"]), ("127.0.0.1", 8001))
        self.assertEqual(runserver_target(["manage.py", "runserver", "0.0.0.0:9000"]), ("127.0.0.1", 9000))
        self.assertEqual(runserver_target(["manage.py", "runserver", "--noreload", "127.0.0.1:8002"]), ("127.0.0.1", 8002))
        self.assertIsNone(runserver_target(["manage.py", "test"]))

    def test_refuses_to_start_on_a_busy_port(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen(8)  # each check opens a connection the test never accepts
            port = s.getsockname()[1]
            self.assertTrue(port_in_use("127.0.0.1", port))
            with self.assertRaises(SystemExit):
                check_runserver_port(["manage.py", "runserver", str(port)], environ={})
            # the autoreloader's inner process is not checked (its own predecessor may still hold the port)
            check_runserver_port(["manage.py", "runserver", str(port)], environ={"RUN_MAIN": "true"})

    def test_free_port_starts(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.assertFalse(port_in_use("127.0.0.1", port))
        check_runserver_port(["manage.py", "runserver", str(port)], environ={})
