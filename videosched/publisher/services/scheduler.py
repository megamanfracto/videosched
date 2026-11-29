"""The scheduling engine. Time is checked against the database, not kept in memory,
so restarting the worker never loses a scheduled post."""
import logging
import os
from datetime import timedelta

from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from ..models import ScheduledPost, YouTubeAccount
from . import storage, youtube

log = logging.getLogger(__name__)
Status = ScheduledPost.Status


def claim_due_posts(limit=1, now=None):
    """Find posts whose time has come and mark them UPLOADING in one atomic step.

    select_for_update(skip_locked=True) means two workers can never grab the same post
    (it is a no-op on SQLite, where you only run one worker anyway)."""
    now = now or timezone.now()
    with transaction.atomic():
        due = (
            ScheduledPost.objects.select_for_update(skip_locked=True)
            .filter(status=Status.PENDING, publish_at__lte=now)
            .filter(Q(retry_after__isnull=True) | Q(retry_after__lte=now))
            .order_by("publish_at")[:limit]
        )
        posts = list(due)
        for post in posts:
            post.status = Status.UPLOADING
            post.started_at = now
            post.attempts += 1
            post.progress = 0
            post.save(update_fields=["status", "started_at", "attempts", "progress"])
    return posts


def recover_stuck(now=None):
    """If the worker died mid-upload, put the post back in the queue (or fail it)."""
    now = now or timezone.now()
    cutoff = now - timedelta(minutes=settings.SCHEDULER_STUCK_AFTER_MINUTES)
    for post in ScheduledPost.objects.filter(status=Status.UPLOADING, started_at__lt=cutoff):
        _retry_or_fail(post, "The worker stopped during the upload.")


def run_once(limit=5):
    """One tick of the scheduler. Returns how many posts were processed."""
    recover_stuck()
    count = 0
    for post in claim_due_posts(limit=limit):
        process_post(post.pk)
        count += 1
    return count


def process_post(post_id):
    """Move one video R2 -> temp file -> YouTube, then record the result."""
    post = ScheduledPost.objects.select_related("user", "video").get(pk=post_id)
    account = YouTubeAccount.objects.filter(user=post.user).first()
    temp_files = []
    try:
        if account is None:
            raise youtube.NeedsReconnect("No YouTube channel is connected. Connect one, then retry.")
        if account.status != YouTubeAccount.Status.CONNECTED:
            raise youtube.NeedsReconnect("The YouTube connection expired. Reconnect, then retry.")

        video_path = storage.download_to_tempfile(post.video.r2_key)
        temp_files.append(video_path)

        thumb_path = None
        if post.thumbnail_key:
            try:
                thumb_path = storage.download_to_tempfile(post.thumbnail_key)
                temp_files.append(thumb_path)
            except Exception:  # noqa: BLE001 - the thumbnail is optional
                log.warning("Could not fetch thumbnail %s", post.thumbnail_key, exc_info=True)

        result = youtube.upload_video(
            account,
            video_path,
            title=post.title,
            description=post.description,
            tags=post.tag_list,
            visibility=post.visibility,
            thumbnail_path=thumb_path,
            progress=lambda fraction: _save_progress(post.pk, fraction),
        )
    except youtube.NeedsReconnect as exc:
        if account is not None:
            account.status = YouTubeAccount.Status.NEEDS_RECONNECT
            account.save(update_fields=["status"])
        _fail(post, str(exc))
    except (youtube.RetryableUploadError, BotoCoreError) as exc:
        _retry_or_fail(post, str(exc))
    except ClientError as exc:
        _fail(post, f"Cloud storage error: {exc}")
    except Exception as exc:  # noqa: BLE001
        log.exception("Post %s failed", post.pk)
        _fail(post, f"{type(exc).__name__}: {exc}")
    else:
        post.status = Status.SUCCESS
        post.youtube_video_id = result.video_id
        post.youtube_privacy = result.privacy
        post.progress = 100
        post.finished_at = timezone.now()
        post.retry_after = None
        post.last_error = f"Published, but the thumbnail was not set: {result.thumbnail_error}" if result.thumbnail_error else ""
        post.save()
    finally:
        for path in temp_files:
            try:
                os.remove(path)
            except OSError:
                pass


def _save_progress(post_id, fraction):
    ScheduledPost.objects.filter(pk=post_id).update(progress=min(99, int(fraction * 100)))


def _fail(post, message):
    post.status = Status.FAILED
    post.last_error = message
    post.finished_at = timezone.now()
    post.save(update_fields=["status", "last_error", "finished_at"])


def _retry_or_fail(post, message):
    if post.attempts >= settings.SCHEDULER_MAX_ATTEMPTS:
        _fail(post, f"{message} (gave up after {post.attempts} attempts)")
        return
    backoff = settings.SCHEDULER_RETRY_BACKOFF_MINUTES
    delay = backoff[min(post.attempts - 1, len(backoff) - 1)]
    post.status = Status.PENDING
    post.retry_after = timezone.now() + timedelta(minutes=delay)
    post.last_error = f"{message} Retrying in {delay} min."
    post.save(update_fields=["status", "retry_after", "last_error"])
