import mimetypes
import os
import uuid

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from publisher.models import VideoAsset
from publisher.services import storage


class Command(BaseCommand):
    help = "Upload a local video to Cloudflare R2 and register it for a user (handy for testing)."

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--user", required=True, help="Username that owns the video")

    def handle(self, *args, **options):
        path = options["path"]
        if not os.path.isfile(path):
            raise CommandError(f"File not found: {path}")
        try:
            user = get_user_model().objects.get(username=options["user"])
        except get_user_model().DoesNotExist:
            raise CommandError(f"No such user: {options['user']}")

        name = os.path.basename(path)
        key = f"videos/{user.pk}/{uuid.uuid4().hex[:8]}-{name}"
        self.stdout.write(f"Uploading {name} to R2 as {key} ...")
        storage.upload_file(path, key, mimetypes.guess_type(path)[0])
        asset = VideoAsset.objects.create(
            user=user, r2_key=key, original_name=name, size_bytes=os.path.getsize(path)
        )
        self.stdout.write(self.style.SUCCESS(f"Done. Video #{asset.pk} is ready to schedule."))
