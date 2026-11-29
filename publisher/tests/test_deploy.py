"""Tests for the online-hosting pieces: health check, in-site scheduler, secret handling."""
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, TestCase, override_settings

from publisher.services import background
from publisher.services.crypto import decrypt, encrypt


class Stop(Exception):
    pass


class HealthTests(TestCase):
    def test_health_check_needs_no_login(self):
        response = self.client.get("/healthz")
        self.assertEqual((response.status_code, response.content), (200, b"ok"))


class BackgroundSchedulerTests(SimpleTestCase):
    def tearDown(self):
        background._started = False

    @patch.object(background.threading, "Thread")
    def test_starts_one_daemon_thread_only(self, thread):
        background._started = False
        self.assertTrue(background.start())
        self.assertFalse(background.start())
        thread.assert_called_once()
        self.assertTrue(thread.call_args.kwargs["daemon"])
        thread.return_value.start.assert_called_once()

    @patch.object(background, "close_old_connections")
    @patch.object(background.time, "sleep", side_effect=Stop)
    @patch.object(background.scheduler, "run_once", side_effect=RuntimeError("boom"))
    def test_a_failed_tick_does_not_stop_the_loop(self, run_once, sleep, _close):
        with self.assertRaises(Stop):  # reaching sleep() proves the error was caught
            background._loop()
        run_once.assert_called_once()


class SecretKeyTests(SimpleTestCase):
    @override_settings(FERNET_KEY="a long random string that is not a Fernet key")
    def test_any_long_secret_works_as_the_encryption_key(self):
        self.assertEqual(decrypt(encrypt("refresh-token")), "refresh-token")

    @override_settings(FERNET_KEY="")
    def test_missing_key_is_reported(self):
        with self.assertRaises(ImproperlyConfigured):
            encrypt("x")
