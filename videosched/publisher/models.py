from django.conf import settings
from django.db import models
from django.utils import timezone


class YouTubeAccount(models.Model):
    """The YouTube channel a user connected. The refresh token is stored encrypted."""

    class Status(models.TextChoices):
        CONNECTED = "connected", "Connected"
        NEEDS_RECONNECT = "needs_reconnect", "Needs reconnect"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="youtube_account")
    channel_id = models.CharField(max_length=64, blank=True)
    channel_title = models.CharField(max_length=200, blank=True)
    refresh_token_enc = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CONNECTED)
    connected_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"{self.user} -> {self.channel_title or 'YouTube'}"


class VideoAsset(models.Model):
    """A video that lives in Cloudflare R2. Only its key is stored here, never the file."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="videos")
    r2_key = models.CharField(max_length=500, unique=True)
    original_name = models.CharField(max_length=255, blank=True)
    size_bytes = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.original_name or self.r2_key


class Product(models.Model):
    """What the seller is promoting. Its title, description and tags pre-fill the schedule form."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="products")
    name = models.CharField(max_length=120)
    title = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    tags = models.CharField(max_length=400, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name


class ProductImage(models.Model):
    """One photo of a product (any angle). Only its storage key is kept here."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="images")
    r2_key = models.CharField(max_length=500, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.product} image {self.pk}"


class ScheduledPost(models.Model):
    """One video to publish at one moment. The scheduler worker drives `status`."""

    class Status(models.TextChoices):
        PENDING = "pending", "Scheduled"
        UPLOADING = "uploading", "Uploading"
        SUCCESS = "success", "Published"
        FAILED = "failed", "Failed"

    class Visibility(models.TextChoices):
        PUBLIC = "public", "Public"
        UNLISTED = "unlisted", "Unlisted"
        PRIVATE = "private", "Private"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="posts")
    video = models.ForeignKey(VideoAsset, on_delete=models.PROTECT, related_name="posts")
    product = models.ForeignKey(Product, null=True, blank=True, on_delete=models.SET_NULL, related_name="posts")

    title = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    tags = models.CharField(max_length=400, blank=True, help_text="Comma-separated")
    visibility = models.CharField(max_length=10, choices=Visibility.choices, default=Visibility.PUBLIC)
    thumbnail_key = models.CharField(
        max_length=500, blank=True, help_text="Optional R2 key of an image to use as the thumbnail"
    )

    publish_at = models.DateTimeField(db_index=True, help_text="Entered in your local time zone, stored in UTC")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    retry_after = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    progress = models.PositiveSmallIntegerField(default=0)
    last_error = models.TextField(blank=True)

    youtube_video_id = models.CharField(max_length=32, blank=True)
    youtube_privacy = models.CharField(max_length=16, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["publish_at"]
        indexes = [models.Index(fields=["status", "publish_at"])]

    def __str__(self):
        return self.title

    @property
    def tag_list(self):
        return [t.strip() for t in self.tags.split(",") if t.strip()]

    @property
    def youtube_url(self):
        if not self.youtube_video_id:
            return ""
        return f"https://www.youtube.com/watch?v={self.youtube_video_id}"

    def reset_for_retry(self):
        """Put a failed post back in the queue to be published right away."""
        self.status = self.Status.PENDING
        self.publish_at = timezone.now()
        self.retry_after = None
        self.attempts = 0
        self.progress = 0
        self.last_error = ""
        self.save()
