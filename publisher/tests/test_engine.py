"""Offline tests: Google and R2 are replaced with mocks, so no accounts or internet are needed."""
import os
import tempfile
from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import httplib2
from botocore.exceptions import ClientError, EndpointConnectionError
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError

from publisher.models import ScheduledPost, VideoAsset, YouTubeAccount
from publisher.services import scheduler, youtube
from publisher.services.crypto import decrypt, encrypt

User = get_user_model()
KEY = Fernet.generate_key().decode()
Status = ScheduledPost.Status


@override_settings(FERNET_KEY=KEY)
class EngineTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("seller", password="pw")
        self.video = VideoAsset.objects.create(user=self.user, r2_key="videos/1/abc-demo.mp4", original_name="demo.mp4")
        self.account = YouTubeAccount.objects.create(
            user=self.user, channel_id="UC1", channel_title="Shop", refresh_token_enc=encrypt("refresh-token")
        )

    def make_post(self, minutes=-1, **kwargs):
        kwargs.setdefault("title", "Demo video")
        return ScheduledPost.objects.create(
            user=self.user, video=self.video, publish_at=timezone.now() + timedelta(minutes=minutes), **kwargs
        )

    def temp_video(self):
        fd, path = tempfile.mkstemp(suffix=".mp4")
        os.close(fd)
        return path


class TimeCountTests(EngineTestCase):
    def test_only_due_pending_posts_are_claimed(self):
        due = self.make_post(-5, title="due")
        self.make_post(+60, title="future")
        self.make_post(-5, title="already done", status=Status.SUCCESS)
        claimed = scheduler.claim_due_posts(limit=10)
        self.assertEqual([p.pk for p in claimed], [due.pk])
        due.refresh_from_db()
        self.assertEqual(due.status, Status.UPLOADING)
        self.assertEqual(due.attempts, 1)
        self.assertEqual(scheduler.claim_due_posts(limit=10), [])  # a post can only be claimed once

    def test_retry_after_is_respected(self):
        waiting = self.make_post(-5, retry_after=timezone.now() + timedelta(minutes=10))
        self.assertEqual(scheduler.claim_due_posts(), [])
        waiting.retry_after = timezone.now() - timedelta(seconds=1)
        waiting.save()
        self.assertEqual(len(scheduler.claim_due_posts()), 1)

    def test_local_time_is_stored_as_utc_and_triggers_on_the_second(self):
        local = datetime(2026, 12, 1, 19, 0, tzinfo=ZoneInfo("Asia/Karachi"))
        post = ScheduledPost.objects.create(user=self.user, video=self.video, title="t", publish_at=local)
        post.refresh_from_db()
        self.assertEqual((post.publish_at.hour, post.publish_at.utcoffset()), (14, timedelta(0)))
        before = datetime(2026, 12, 1, 13, 59, 59, tzinfo=dt_timezone.utc)
        exact = datetime(2026, 12, 1, 14, 0, 0, tzinfo=dt_timezone.utc)
        self.assertEqual(scheduler.claim_due_posts(now=before), [])
        self.assertEqual(len(scheduler.claim_due_posts(now=exact)), 1)


class ProcessPostTests(EngineTestCase):
    def run_with(self, post, upload=None, download_path=None, download_error=None):
        path = download_path or self.temp_video()
        with patch("publisher.services.scheduler.storage.download_to_tempfile", return_value=path, side_effect=download_error) as dl, \
             patch("publisher.services.scheduler.youtube.upload_video", **(upload or {})) as up:
            scheduler.run_once()
        post.refresh_from_db()
        return path, dl, up

    def test_success_records_youtube_link_and_cleans_up(self):
        post = self.make_post(-1, tags="shoes, summer", visibility="unlisted")
        path, dl, up = self.run_with(post, upload={"return_value": youtube.UploadResult("vid123", "private")})
        self.assertEqual(post.status, Status.SUCCESS)
        self.assertEqual(post.youtube_video_id, "vid123")
        self.assertEqual(post.youtube_url, "https://www.youtube.com/watch?v=vid123")
        self.assertEqual(post.youtube_privacy, "private")
        self.assertEqual(post.progress, 100)
        dl.assert_called_once_with("videos/1/abc-demo.mp4")
        kwargs = up.call_args.kwargs
        self.assertEqual((kwargs["title"], kwargs["visibility"], kwargs["tags"]), ("Demo video", "unlisted", ["shoes", "summer"]))
        self.assertFalse(os.path.exists(path), "temp video must be deleted")

    def test_thumbnail_problem_does_not_fail_the_post(self):
        post = self.make_post(-1)
        self.run_with(post, upload={"return_value": youtube.UploadResult("v1", "public", thumbnail_error="403 forbidden")})
        self.assertEqual(post.status, Status.SUCCESS)
        self.assertIn("thumbnail", post.last_error.lower())

    def test_expired_google_authorization_marks_account_for_reconnect(self):
        post = self.make_post(-1)
        self.run_with(post, upload={"side_effect": youtube.NeedsReconnect("Google rejected the saved authorization")})
        self.account.refresh_from_db()
        self.assertEqual(post.status, Status.FAILED)
        self.assertEqual(self.account.status, YouTubeAccount.Status.NEEDS_RECONNECT)

    def test_no_connected_channel_fails_with_a_clear_message(self):
        self.account.delete()
        post = self.make_post(-1)
        with patch("publisher.services.scheduler.storage.download_to_tempfile") as dl:
            scheduler.run_once()
        post.refresh_from_db()
        self.assertEqual(post.status, Status.FAILED)
        self.assertIn("No YouTube channel", post.last_error)
        dl.assert_not_called()

    def test_temporary_errors_retry_with_backoff_then_give_up(self):
        post = self.make_post(-1)
        self.run_with(post, upload={"side_effect": youtube.RetryableUploadError("YouTube API error 503")})
        self.assertEqual((post.status, post.attempts), (Status.PENDING, 1))
        self.assertGreater(post.retry_after, timezone.now())
        for expected_attempt in (2, 3):
            ScheduledPost.objects.filter(pk=post.pk).update(retry_after=timezone.now() - timedelta(seconds=1))
            self.run_with(post, upload={"side_effect": youtube.RetryableUploadError("YouTube API error 503")})
            self.assertEqual(post.attempts, expected_attempt)
        self.assertEqual(post.status, Status.FAILED)
        self.assertIn("gave up", post.last_error)

    def test_storage_errors(self):
        flaky = self.make_post(-1, title="network")
        self.run_with(flaky, download_error=EndpointConnectionError(endpoint_url="https://x"))
        self.assertEqual(flaky.status, Status.PENDING)  # network problems are retried

        missing = self.make_post(-1, title="missing")
        error = ClientError({"Error": {"Code": "NoSuchKey", "Message": "gone"}}, "GetObject")
        self.run_with(missing, download_error=error)
        self.assertEqual(missing.status, Status.FAILED)

    def test_crashed_worker_uploads_are_recovered(self):
        post = self.make_post(-200, status=Status.UPLOADING, attempts=1, started_at=timezone.now() - timedelta(hours=3))
        scheduler.recover_stuck()
        post.refresh_from_db()
        self.assertEqual(post.status, Status.PENDING)

        exhausted = self.make_post(-200, status=Status.UPLOADING, attempts=3, started_at=timezone.now() - timedelta(hours=3))
        scheduler.recover_stuck()
        exhausted.refresh_from_db()
        self.assertEqual(exhausted.status, Status.FAILED)

    def test_run_scheduler_command_once(self):
        out = StringIO()
        call_command("run_scheduler", "--once", stdout=out)  # nothing due: must not crash
        self.make_post(-1)
        with patch("publisher.services.scheduler.storage.download_to_tempfile", return_value=self.temp_video()), \
             patch("publisher.services.scheduler.youtube.upload_video", return_value=youtube.UploadResult("v", "public")):
            call_command("run_scheduler", "--once", stdout=out)
        self.assertIn("Processed 1 post", out.getvalue())


class FakeProgress:
    def __init__(self, value):
        self.value = value

    def progress(self):
        return self.value


class YouTubeServiceTests(EngineTestCase):
    def fake_service(self, chunks):
        request = MagicMock()
        request.next_chunk.side_effect = chunks
        service = MagicMock()
        service.videos.return_value.insert.return_value = request
        return service

    def test_upload_builds_the_right_request_and_reports_progress(self):
        service = self.fake_service([(FakeProgress(0.5), None), (None, {"id": "vid9", "status": {"privacyStatus": "private"}})])
        seen = []
        with patch.object(youtube, "_credentials"), patch.object(youtube, "build", return_value=service), \
             patch.object(youtube, "MediaFileUpload") as media:
            result = youtube.upload_video(
                self.account, "/tmp/x.mp4", title="T" * 150, description="d", tags=["a"], visibility="public",
                progress=seen.append,
            )
        self.assertEqual((result.video_id, result.privacy), ("vid9", "private"))
        self.assertEqual(seen, [0.5])
        insert = service.videos.return_value.insert
        self.assertEqual(insert.call_args.kwargs["part"], "snippet,status")
        body = insert.call_args.kwargs["body"]
        self.assertEqual(len(body["snippet"]["title"]), 100)  # YouTube's title limit
        self.assertEqual(body["status"], {"privacyStatus": "public", "selfDeclaredMadeForKids": False})
        self.assertTrue(media.call_args.kwargs["resumable"])

    def test_thumbnail_failure_is_reported_not_raised(self):
        service = self.fake_service([(None, {"id": "vid9"})])
        service.thumbnails.return_value.set.return_value.execute.side_effect = Exception("403 no custom thumbnails")
        with patch.object(youtube, "_credentials"), patch.object(youtube, "build", return_value=service), \
             patch.object(youtube, "MediaFileUpload"):
            result = youtube.upload_video(
                self.account, "/tmp/x.mp4", title="t", description="", tags=[], visibility="public", thumbnail_path="/tmp/t.jpg"
            )
        self.assertEqual(result.video_id, "vid9")
        self.assertIn("403", result.thumbnail_error)

    def test_http_errors_are_classified(self):
        def error(status, reason="x"):
            body = ('{"error": {"errors": [{"reason": "%s"}]}}' % reason).encode()
            return HttpError(httplib2.Response({"status": str(status)}), body)

        self.assertIsInstance(youtube.classify_http_error(error(503)), youtube.RetryableUploadError)
        self.assertIsInstance(youtube.classify_http_error(error(429)), youtube.RetryableUploadError)
        self.assertIsInstance(youtube.classify_http_error(error(401)), youtube.NeedsReconnect)
        forbidden = youtube.classify_http_error(error(403, "uploadLimitExceeded"))
        self.assertIsInstance(forbidden, youtube.UploadFailed)
        self.assertIn("uploadLimitExceeded", str(forbidden))

    def test_dead_refresh_token_means_reconnect(self):
        with patch.object(youtube, "Credentials") as creds:
            creds.return_value.refresh.side_effect = RefreshError("invalid_grant: Token has been expired or revoked.")
            with self.assertRaises(youtube.NeedsReconnect):
                youtube._credentials(self.account)

    def test_refresh_token_is_encrypted_at_rest(self):
        self.assertNotIn("refresh-token", self.account.refresh_token_enc)
        self.assertEqual(decrypt(self.account.refresh_token_enc), "refresh-token")


@override_settings(FERNET_KEY=KEY, GOOGLE_CLIENT_ID="cid", GOOGLE_CLIENT_SECRET="secret")
class WebsiteTests(EngineTestCase):
    def test_pages_require_login(self):
        for url in ("/", "/partials/posts/", "/youtube/connect/"):
            self.assertEqual(self.client.get(url).status_code, 302, url)

    def test_countdown_rows_carry_utc_milliseconds_and_server_time(self):
        post = self.make_post(+30, title="Mine")
        other = User.objects.create_user("other", password="pw")
        ScheduledPost.objects.create(user=other, video=self.video, title="Not mine", publish_at=timezone.now())
        self.client.force_login(self.user)
        response = self.client.get("/partials/posts/")
        html = response.content.decode()
        self.assertIn(f'data-publish-ms="{int(post.publish_at.timestamp() * 1000)}"', html)
        self.assertIn("Mine", html)
        self.assertNotIn("Not mine", html)
        self.assertGreater(int(response["X-Server-Now"]), 1_700_000_000_000)

    def test_dashboard_shows_connect_button_and_upcoming_first(self):
        self.account.delete()
        self.make_post(+120, title="later")
        self.make_post(+10, title="sooner")
        self.make_post(-60, title="finished", status=Status.SUCCESS)
        self.client.force_login(self.user)
        html = self.client.get("/").content.decode()
        self.assertIn("Connect YouTube", html)
        self.assertLess(html.index("sooner"), html.index("later"))
        self.assertLess(html.index("later"), html.index("finished"))

    def test_connect_redirects_to_google_asking_for_offline_access(self):
        self.client.force_login(self.user)
        response = self.client.get("/youtube/connect/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("https://accounts.google.com/o/oauth2/auth"))
        for fragment in ("access_type=offline", "prompt=consent", "youtube.upload"):
            self.assertIn(fragment, response["Location"])
        self.assertIn("yt_oauth_state", self.client.session)

    def _callback(self, refresh_token="rt-123", channel=None, state="abc"):
        YouTubeAccount.objects.filter(user=self.user).delete()
        self.client.force_login(self.user)
        session = self.client.session
        session["yt_oauth_state"] = "abc"
        session.save()
        flow = MagicMock()
        flow.credentials.refresh_token = refresh_token
        with patch("publisher.views.youtube.build_flow", return_value=flow), \
             patch("publisher.views.youtube.channel_info", return_value=channel or {"id": "UC9", "title": "My Shop"}):
            return self.client.get(f"/youtube/callback/?state={state}&code=xyz")

    def test_callback_stores_encrypted_token_and_channel(self):
        self.assertEqual(self._callback().status_code, 302)
        account = YouTubeAccount.objects.get(user=self.user)
        self.assertEqual((account.channel_title, account.status), ("My Shop", YouTubeAccount.Status.CONNECTED))
        self.assertNotEqual(account.refresh_token_enc, "rt-123")
        self.assertEqual(decrypt(account.refresh_token_enc), "rt-123")

    def test_callback_rejects_wrong_state_and_missing_refresh_token(self):
        self._callback(state="forged")
        self.assertFalse(YouTubeAccount.objects.filter(user=self.user).exists())
        self._callback(refresh_token=None)
        self.assertFalse(YouTubeAccount.objects.filter(user=self.user).exists())

    def test_disconnect_removes_the_account(self):
        self.client.force_login(self.user)
        with patch("publisher.views.requests.post") as revoke:
            self.client.post("/youtube/disconnect/")
        self.assertFalse(YouTubeAccount.objects.filter(user=self.user).exists())
        revoke.assert_called_once()
