import logging
import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections

from publisher.services import scheduler

log = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Check the database for due posts and publish them to YouTube. Leave it running."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run a single check and exit")
        parser.add_argument("--interval", type=int, help="Seconds between checks")

    def handle(self, *args, **options):
        interval = options["interval"] or settings.SCHEDULER_INTERVAL_SECONDS
        self.stdout.write(f"Scheduler running - checking every {interval}s. Press Ctrl+C to stop.")
        try:
            while True:
                close_old_connections()
                try:
                    done = scheduler.run_once()
                    if done:
                        self.stdout.write(f"Processed {done} post(s).")
                except Exception:  # noqa: BLE001 - one bad tick must not kill the worker
                    log.exception("Scheduler tick failed")
                if options["once"]:
                    break
                time.sleep(interval)
        except KeyboardInterrupt:
            self.stdout.write("Stopped.")
