from django.contrib import admin
from django.utils import timezone

from .models import Product, ProductImage, ScheduledPost, VideoAsset, YouTubeAccount


@admin.action(description="Retry now (reset to scheduled, publish time = now)")
def publish_now(modeladmin, request, queryset):
    queryset.exclude(status=ScheduledPost.Status.UPLOADING).update(
        status=ScheduledPost.Status.PENDING,
        publish_at=timezone.now(),
        retry_after=None,
        attempts=0,
        progress=0,
        last_error="",
    )


@admin.register(ScheduledPost)
class ScheduledPostAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "publish_at", "status", "attempts", "youtube_url")
    list_filter = ("status", "visibility")
    search_fields = ("title",)
    readonly_fields = ("started_at", "finished_at", "progress", "youtube_video_id", "youtube_privacy", "created_at")
    actions = [publish_now]


@admin.register(VideoAsset)
class VideoAssetAdmin(admin.ModelAdmin):
    list_display = ("__str__", "user", "size_bytes", "created_at")


@admin.register(YouTubeAccount)
class YouTubeAccountAdmin(admin.ModelAdmin):
    list_display = ("user", "channel_title", "status", "connected_at")
    exclude = ("refresh_token_enc",)  # never show the token, even encrypted

    def has_add_permission(self, request):
        return False  # accounts are created by the "Connect YouTube" flow only


class ProductImageInline(admin.TabularInline):
    model = ProductImage
    extra = 0


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "title", "created_at")
    inlines = [ProductImageInline]
