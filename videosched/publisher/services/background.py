"""Runs the scheduler inside the website process.

Free hosting does not include a separate always-on worker, so online the website itself checks for due posts.
It is switched on with RUN_SCHEDULER_IN_WEB=1 (see render.yaml). Posts live in the database, so a restart loses nothing."""
import logging
import threading
import time

from django.conf import settings
from django.db import close_old_connections

from . import scheduler

log = logging.getLogger(__name__)
_started = False
_lock = threading.Lock()


def _loop():
    while True:
        close_old_connections()
        try:
            scheduler.run_once()
        except Exception:  # noqa: BLE001 - one bad tick must not stop the loop
            log.exception("Background scheduler tick failed")
        finally:
            close_old_connections()
        time.sleep(settings.SCHEDULER_INTERVAL_SECONDS)


def start():
    """Start the loop once per process. Returns False if it was already running."""
    global _started
    with _lock:
        if _started:
            return False
        _started = True
    threading.Thread(target=_loop, name="scheduler", daemon=True).start()
    return True
