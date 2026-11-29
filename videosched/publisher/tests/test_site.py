"""Offline tests for the pages users click on: register, products, videos, scheduling.
Cloud storage is mocked, so no accounts or internet are needed."""
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image

from publisher.models import Product, ProductImage, ScheduledPost, VideoAsset

User = get_user_model()
Status = ScheduledPost.Status
STORAGE = "publisher.views.storage"


def png(name="photo.png", size=(300, 200)):
    buffer = BytesIO()
    Image.new("RGB", size, (30, 120, 200)).save(buffer, "PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


def when(minutes):
    """A future time written the way a browser datetime-local box sends it (local time zone)."""
    return (timezone.localtime() + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M")


class SiteTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("seller", password="pw")
        self.other = User.objects.create_user("other", password="pw")
        self.video = VideoAsset.objects.create(user=self.user, r2_key="videos/1/a-demo.mp4", original_name="demo.mp4")
        self.product = Product.objects.create(user=self.user, name="Wallet", title="Leather wallet", tags="wallet")
        self.photo = ProductImage.objects.create(product=self.product, r2_key="products/1/1/a.jpg")
        self.client.force_login(self.user)

    def post_data(self, **extra):
        data = {"video": self.video.pk, "title": "Launch", "visibility": "public", "publish_at": when(30)}
        data.update(extra)
        return data


class RegisterTests(TestCase):
    def test_register_creates_account_and_logs_in(self):
        response = self.client.post(
            "/register/", {"username": "newshop", "password1": "Sunny-Day-4821", "password2": "Sunny-Day-4821"}
        )
        self.assertRedirects(response, "/")
        self.assertTrue(User.objects.filter(username="newshop").exists())
        self.assertEqual(self.client.get("/").status_code, 200)  # already logged in

    def test_register_rejects_mismatched_passwords(self):
        response = self.client.post(
            "/register/", {"username": "newshop", "password1": "Sunny-Day-4821", "password2": "different"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="newshop").exists())

    def test_login_page_links_to_register(self):
        self.assertContains(self.client.get("/accounts/login/"), "/register/")


class ProductTests(SiteTestCase):
    @patch(STORAGE)
    def test_create_product_with_several_photos(self, storage):
        storage.presigned_url.return_value = "https://files.example/x"
        response = self.client.post(
            "/products/",
            {"name": "Belt", "title": "Leather belt", "description": "", "tags": "belt", "images": [png("a.png"), png("b.png")]},
        )
        self.assertRedirects(response, "/products/")
        belt = Product.objects.get(name="Belt")
        self.assertEqual(belt.user, self.user)
        self.assertEqual(belt.images.count(), 2)
        self.assertEqual(storage.upload_fileobj.call_count, 2)
        key = storage.upload_fileobj.call_args[0][1]
        self.assertTrue(key.startswith(f"products/{self.user.pk}/{belt.pk}/") and key.endswith(".jpg"))

    @patch(STORAGE)
    def test_photo_that_is_not_an_image_is_skipped(self, storage):
        bad = SimpleUploadedFile("notes.png", b"not really an image", content_type="image/png")
        self.client.post("/products/", {"name": "Belt", "title": "Belt", "images": [bad, png()]})
        self.assertEqual(Product.objects.get(name="Belt").images.count(), 1)

    @patch(STORAGE)
    def test_add_photos_to_existing_product(self, storage):
        self.client.post(f"/products/{self.product.pk}/photos/", {"images": [png()]})
        self.assertEqual(self.product.images.count(), 2)

    @patch(STORAGE)
    def test_other_users_cannot_touch_my_product_or_photo(self, storage):
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(f"/products/{self.product.pk}/delete/").status_code, 404)
        self.assertEqual(self.client.post(f"/photos/{self.photo.pk}/delete/").status_code, 404)
        self.assertEqual(self.client.post(f"/products/{self.product.pk}/photos/", {"images": [png()]}).status_code, 404)
        self.assertTrue(Product.objects.filter(pk=self.product.pk).exists())

    @patch(STORAGE)
    def test_delete_product_keeps_its_scheduled_posts(self, storage):
        post = ScheduledPost.objects.create(
            user=self.user, video=self.video, product=self.product, title="x", publish_at=timezone.now()
        )
        self.client.post(f"/products/{self.product.pk}/delete/")
        post.refresh_from_db()
        self.assertIsNone(post.product)
        storage.delete_object.assert_called_with(self.photo.r2_key)

    def test_products_page_loads_when_storage_is_not_configured(self):
        with patch(STORAGE) as storage:
            storage.presigned_url.side_effect = RuntimeError("no keys")
            self.assertContains(self.client.get("/products/"), "Wallet")

    def test_delete_requires_post(self):
        self.assertEqual(self.client.get(f"/products/{self.product.pk}/delete/").status_code, 405)


class VideoTests(SiteTestCase):
    @patch(STORAGE)
    def test_upload_video(self, storage):
        clip = SimpleUploadedFile("promo.mp4", b"0" * 2048, content_type="video/mp4")
        self.assertRedirects(self.client.post("/videos/", {"file": clip}), "/videos/")
        asset = VideoAsset.objects.get(original_name="promo.mp4")
        self.assertEqual((asset.user, asset.size_bytes), (self.user, 2048))
        self.assertTrue(asset.r2_key.startswith(f"videos/{self.user.pk}/"))
        storage.upload_fileobj.assert_called_once()

    @patch(STORAGE)
    def test_rejects_non_video_files(self, storage):
        self.client.post("/videos/", {"file": SimpleUploadedFile("notes.txt", b"hi", content_type="text/plain")})
        self.assertFalse(VideoAsset.objects.filter(original_name="notes.txt").exists())
        storage.upload_fileobj.assert_not_called()

    @override_settings(MAX_VIDEO_MB=1)
    @patch(STORAGE)
    def test_rejects_videos_over_the_size_limit(self, storage):
        big = SimpleUploadedFile("big.mp4", b"0" * (1024 * 1024 + 1), content_type="video/mp4")
        self.client.post("/videos/", {"file": big})
        self.assertFalse(VideoAsset.objects.filter(original_name="big.mp4").exists())

    @patch(STORAGE)
    def test_storage_failure_shows_an_error_and_saves_nothing(self, storage):
        storage.upload_fileobj.side_effect = RuntimeError("bucket unreachable")
        clip = SimpleUploadedFile("promo.mp4", b"0" * 64, content_type="video/mp4")
        response = self.client.post("/videos/", {"file": clip})
        self.assertContains(response, "bucket unreachable")
        self.assertFalse(VideoAsset.objects.filter(original_name="promo.mp4").exists())

    @patch(STORAGE)
    def test_cannot_delete_a_video_used_by_a_post(self, storage):
        ScheduledPost.objects.create(user=self.user, video=self.video, title="x", publish_at=timezone.now())
        self.client.post(f"/videos/{self.video.pk}/delete/")
        self.assertTrue(VideoAsset.objects.filter(pk=self.video.pk).exists())
        storage.delete_object.assert_not_called()

    @patch(STORAGE)
    def test_delete_unused_video_removes_the_file_too(self, storage):
        self.client.post(f"/videos/{self.video.pk}/delete/")
        self.assertFalse(VideoAsset.objects.filter(pk=self.video.pk).exists())
        storage.delete_object.assert_called_once_with("videos/1/a-demo.mp4")

    @patch(STORAGE)
    def test_library_only_lists_my_videos(self, storage):
        VideoAsset.objects.create(user=self.other, r2_key="videos/2/z.mp4", original_name="secret.mp4")
        html = self.client.get("/videos/").content.decode()
        self.assertIn("demo.mp4", html)
        self.assertNotIn("secret.mp4", html)


class ScheduleTests(SiteTestCase):
    def test_schedule_form_saves_a_pending_post_in_utc(self):
        response = self.client.post("/schedule/", self.post_data(publish_at="2099-01-01T10:00", thumbnail=self.photo.pk, product=self.product.pk))
        self.assertRedirects(response, "/")
        post = ScheduledPost.objects.get(title="Launch")
        self.assertEqual((post.user, post.status, post.product), (self.user, Status.PENDING, self.product))
        self.assertEqual(post.thumbnail_key, self.photo.r2_key)
        local = post.publish_at.astimezone(ZoneInfo(settings.TIME_ZONE))
        self.assertEqual((local.hour, local.minute), (10, 0))  # the time typed in the form is read in TIME_ZONE

    def test_past_time_is_rejected(self):
        response = self.client.post("/schedule/", self.post_data(publish_at="2020-01-01T10:00"))
        self.assertContains(response, "Pick a time in the future.")
        self.assertFalse(ScheduledPost.objects.exists())

    def test_cannot_use_someone_elses_video_product_or_photo(self):
        theirs = VideoAsset.objects.create(user=self.other, r2_key="videos/2/z.mp4")
        self.assertEqual(self.client.post("/schedule/", self.post_data(video=theirs.pk)).status_code, 200)
        other_product = Product.objects.create(user=self.other, name="P", title="P")
        other_photo = ProductImage.objects.create(product=other_product, r2_key="products/2/9/a.jpg")
        self.client.post("/schedule/", self.post_data(thumbnail=other_photo.pk))
        self.client.post("/schedule/", self.post_data(product=other_product.pk))
        self.assertFalse(ScheduledPost.objects.exists())

    def test_form_lists_products_for_autofill_and_preselects_video(self):
        html = self.client.get(f"/schedule/?video={self.video.pk}").content.decode()
        self.assertIn("Leather wallet", html)  # product data for the autofill script
        self.assertIn(f'value="{self.video.pk}" selected', html)

    def test_edit_pending_post(self):
        post = ScheduledPost.objects.create(user=self.user, video=self.video, title="Old", publish_at=timezone.now() + timedelta(hours=1))
        self.assertEqual(self.client.get(f"/schedule/{post.pk}/edit/").status_code, 200)
        self.client.post(f"/schedule/{post.pk}/edit/", self.post_data(title="New title", publish_at=when(90)))
        post.refresh_from_db()
        self.assertEqual(post.title, "New title")

    def test_cannot_edit_after_it_started_or_finished(self):
        for status in (Status.UPLOADING, Status.SUCCESS, Status.FAILED):
            post = ScheduledPost.objects.create(user=self.user, video=self.video, title="Keep", publish_at=timezone.now(), status=status)
            response = self.client.post(f"/schedule/{post.pk}/edit/", self.post_data(title="Changed"))
            self.assertRedirects(response, "/")
            post.refresh_from_db()
            self.assertEqual(post.title, "Keep", status)

    def test_other_users_get_404(self):
        post = ScheduledPost.objects.create(user=self.other, video=VideoAsset.objects.create(user=self.other, r2_key="k"), title="x", publish_at=timezone.now())
        for path in ("edit", "delete", "retry"):
            method = self.client.get if path == "edit" else self.client.post
            self.assertEqual(method(f"/schedule/{post.pk}/{path}/").status_code, 404, path)

    def test_cancel_removes_pending_but_not_uploading(self):
        waiting = ScheduledPost.objects.create(user=self.user, video=self.video, title="a", publish_at=timezone.now() + timedelta(hours=1))
        busy = ScheduledPost.objects.create(user=self.user, video=self.video, title="b", publish_at=timezone.now(), status=Status.UPLOADING)
        self.client.post(f"/schedule/{waiting.pk}/delete/")
        self.client.post(f"/schedule/{busy.pk}/delete/")
        self.assertFalse(ScheduledPost.objects.filter(pk=waiting.pk).exists())
        self.assertTrue(ScheduledPost.objects.filter(pk=busy.pk).exists())

    def test_retry_requeues_a_failed_post(self):
        post = ScheduledPost.objects.create(
            user=self.user, video=self.video, title="x", publish_at=timezone.now() - timedelta(days=1),
            status=Status.FAILED, attempts=3, last_error="boom", progress=40,
        )
        self.client.post(f"/schedule/{post.pk}/retry/")
        post.refresh_from_db()
        self.assertEqual((post.status, post.attempts, post.progress, post.last_error), (Status.PENDING, 0, 0, ""))
        self.assertLess(abs((post.publish_at - timezone.now()).total_seconds()), 30)

    def test_retry_ignores_posts_that_have_not_failed(self):
        post = ScheduledPost.objects.create(user=self.user, video=self.video, title="x", publish_at=timezone.now(), status=Status.SUCCESS)
        self.client.post(f"/schedule/{post.pk}/retry/")
        post.refresh_from_db()
        self.assertEqual(post.status, Status.SUCCESS)

    def test_dashboard_shows_the_right_buttons_for_each_status(self):
        for status in (Status.PENDING, Status.FAILED, Status.UPLOADING):
            ScheduledPost.objects.create(user=self.user, video=self.video, title=f"post-{status}", publish_at=timezone.now(), status=status)
        html = self.client.get("/partials/posts/").content.decode()
        self.assertEqual(html.count("/retry/"), 1)
        self.assertEqual(html.count("/edit/"), 1)
        self.assertEqual(html.count("/delete/"), 2)  # uploading rows have no remove button
        self.assertIn("csrfmiddlewaretoken", html)

    def test_pages_require_login(self):
        self.client.logout()
        for url in ("/products/", "/videos/", "/schedule/"):
            self.assertEqual(self.client.get(url).status_code, 302, url)
