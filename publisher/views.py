import time
import uuid

import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import get_valid_filename
from django.views.decorators.http import require_POST

from .forms import PostForm, ProductForm, RegisterForm, VideoUploadForm
from .models import Product, ProductImage, ScheduledPost, VideoAsset, YouTubeAccount
from .services import images, storage, youtube
from .services.crypto import decrypt, encrypt

ACTIVE = (ScheduledPost.Status.PENDING, ScheduledPost.Status.UPLOADING)


def _server_now_ms():
    return int(time.time() * 1000)


def _posts_for(user):
    """Upcoming/active posts first (soonest on top), then finished ones (newest on top)."""
    posts = list(ScheduledPost.objects.filter(user=user).select_related("video"))
    for post in posts:
        post.publish_ms = int(post.publish_at.timestamp() * 1000)  # the browser countdown reads this
    active = sorted((p for p in posts if p.status in ACTIVE), key=lambda p: p.publish_at)
    done = sorted((p for p in posts if p.status not in ACTIVE), key=lambda p: p.publish_at, reverse=True)
    return active + done


@login_required
def dashboard(request):
    context = {
        "posts": _posts_for(request.user),
        "account": YouTubeAccount.objects.filter(user=request.user).first(),
        "server_now_ms": _server_now_ms(),
    }
    return render(request, "publisher/dashboard.html", context)


@login_required
def posts_rows(request):
    """Just the table rows. The dashboard refreshes this every few seconds (HTMX)."""
    response = render(request, "publisher/_rows.html", {"posts": _posts_for(request.user)})
    response["X-Server-Now"] = str(_server_now_ms())  # lets the countdown correct for a wrong PC clock
    response["Cache-Control"] = "no-store"
    return response


# ---- Connect YouTube (Google OAuth) -------------------------------------------------
@login_required
def youtube_connect(request):
    if not (settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET):
        messages.error(request, "Google keys are missing. Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to .env.")
        return redirect("dashboard")
    flow = youtube.build_flow()
    url, state = flow.authorization_url(
        access_type="offline",  # we need a refresh token so uploads work while you are away
        prompt="consent",  # makes Google issue a new refresh token every time
        include_granted_scopes="true",
    )
    request.session["yt_oauth_state"] = state
    request.session["yt_code_verifier"] = getattr(flow, "code_verifier", None)
    return redirect(url)


@login_required
def youtube_callback(request):
    if request.GET.get("error"):
        messages.warning(request, "YouTube was not connected: access was not granted.")
        return redirect("dashboard")

    state = request.session.pop("yt_oauth_state", None)
    verifier = request.session.pop("yt_code_verifier", None)
    if not state or state != request.GET.get("state") or not request.GET.get("code"):
        messages.error(request, "The sign-in session expired. Click Connect YouTube to try again.")
        return redirect("dashboard")

    try:
        flow = youtube.build_flow(state=state, code_verifier=verifier)
        flow.fetch_token(code=request.GET["code"])
        credentials = flow.credentials
        channel = youtube.channel_info(credentials)
    except Exception as exc:  # noqa: BLE001
        messages.error(request, f"Google sign-in failed: {exc}")
        return redirect("dashboard")

    if not credentials.refresh_token:
        messages.error(
            request,
            "Google did not return a refresh token. Remove this app at myaccount.google.com/permissions, then connect again.",
        )
        return redirect("dashboard")
    if channel is None:
        messages.error(request, "That Google account has no YouTube channel. Create one on YouTube, then connect again.")
        return redirect("dashboard")

    YouTubeAccount.objects.update_or_create(
        user=request.user,
        defaults={
            "channel_id": channel["id"],
            "channel_title": channel["title"],
            "refresh_token_enc": encrypt(credentials.refresh_token),
            "status": YouTubeAccount.Status.CONNECTED,
            "connected_at": timezone.now(),
        },
    )
    messages.success(request, f"Connected to {channel['title']}.")
    return redirect("dashboard")


@login_required
@require_POST
def youtube_disconnect(request):
    account = YouTubeAccount.objects.filter(user=request.user).first()
    if account:
        try:  # best effort: also tell Google to forget this authorization
            requests.post(
                "https://oauth2.googleapis.com/revoke",
                params={"token": decrypt(account.refresh_token_enc)},
                timeout=5,
            )
        except Exception:  # noqa: BLE001
            pass
        account.delete()
        messages.success(request, "YouTube disconnected.")
    return redirect("dashboard")


# ---- Register -------------------------------------------------------------------------
def register(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        messages.success(request, "Welcome! Your account is ready. Connect YouTube to get started.")
        return redirect("dashboard")
    return render(request, "registration/register.html", {"form": form})


# ---- Products and their photos ---------------------------------------------------------
def _url(key):
    """A temporary link to a private file, or '' if storage is not set up (pages still load)."""
    try:
        return storage.presigned_url(key)
    except Exception:  # noqa: BLE001
        return ""


def _save_images(request, product):
    """Shrink and store every photo sent with the form. Bad files are skipped with a message."""
    saved = 0
    for upload in request.FILES.getlist("images")[: settings.MAX_IMAGES_PER_UPLOAD]:
        try:
            data = images.prepare_image(upload)
        except Exception:  # noqa: BLE001
            messages.warning(request, f"{upload.name} is not a usable image, so it was skipped.")
            continue
        key = f"products/{request.user.pk}/{product.pk}/{uuid.uuid4().hex[:10]}.jpg"
        try:
            storage.upload_fileobj(data, key, "image/jpeg")
        except Exception as exc:  # noqa: BLE001
            messages.error(request, f"Could not store {upload.name}: {exc}")
            continue
        ProductImage.objects.create(product=product, r2_key=key)
        saved += 1
    return saved


@login_required
def products(request):
    form = ProductForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        product = form.save(commit=False)
        product.user = request.user
        product.save()
        saved = _save_images(request, product)
        messages.success(request, f"Saved {product.name} with {saved} photo(s).")
        return redirect("products")
    items = list(Product.objects.filter(user=request.user).prefetch_related("images"))
    for product in items:
        for image in product.images.all():
            image.url = _url(image.r2_key)
    context = {"form": form, "products": items, "settings_max": settings.MAX_IMAGES_PER_UPLOAD}
    return render(request, "publisher/products.html", context)


@login_required
@require_POST
def product_add_images(request, pk):
    product = get_object_or_404(Product, pk=pk, user=request.user)
    saved = _save_images(request, product)
    if saved:
        messages.success(request, f"Added {saved} photo(s) to {product.name}.")
    elif not request.FILES.getlist("images"):
        messages.warning(request, "Choose at least one photo first.")
    return redirect("products")


@login_required
@require_POST
def product_image_delete(request, pk):
    image = get_object_or_404(ProductImage, pk=pk, product__user=request.user)
    storage.delete_object(image.r2_key)
    image.delete()
    messages.success(request, "Photo removed.")
    return redirect("products")


@login_required
@require_POST
def product_delete(request, pk):
    product = get_object_or_404(Product, pk=pk, user=request.user)
    for image in product.images.all():
        storage.delete_object(image.r2_key)
    name = product.name
    product.delete()  # its photos go too; scheduled posts keep working without the link
    messages.success(request, f"{name} deleted.")
    return redirect("products")


# ---- Video library ---------------------------------------------------------------------
@login_required
def videos(request):
    form = VideoUploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        upload = form.cleaned_data["file"]
        key = f"videos/{request.user.pk}/{uuid.uuid4().hex[:8]}-{get_valid_filename(upload.name)}"
        try:
            storage.upload_fileobj(upload, key, upload.content_type)
        except Exception as exc:  # noqa: BLE001
            messages.error(request, f"The upload to cloud storage failed: {exc}")
        else:
            VideoAsset.objects.create(user=request.user, r2_key=key, original_name=upload.name, size_bytes=upload.size)
            messages.success(request, f"{upload.name} uploaded. You can schedule it now.")
            return redirect("videos")
    items = list(VideoAsset.objects.filter(user=request.user).order_by("-created_at"))
    for video in items:
        video.url = _url(video.r2_key)
        video.in_use = video.posts.exists()
    return render(request, "publisher/videos.html", {"form": form, "videos": items})


@login_required
@require_POST
def video_delete(request, pk):
    video = get_object_or_404(VideoAsset, pk=pk, user=request.user)
    if video.posts.exists():
        messages.error(request, "This video is used by a scheduled post. Delete that post first.")
        return redirect("videos")
    storage.delete_object(video.r2_key)
    video.delete()
    messages.success(request, "Video deleted.")
    return redirect("videos")


# ---- Schedule, edit, cancel, retry -----------------------------------------------------
def _product_data(user):
    """Lets the schedule form copy a product's title, description and tags into the fields."""
    return {
        str(p.pk): {"title": p.title, "description": p.description, "tags": p.tags}
        for p in Product.objects.filter(user=user)
    }


def _post_form_page(request, form, editing):
    context = {"form": form, "editing": editing, "product_data": _product_data(request.user)}
    return render(request, "publisher/post_form.html", context)


@login_required
def post_create(request):
    initial = {"video": request.GET["video"]} if request.GET.get("video", "").isdigit() else {}
    form = PostForm(request.POST or None, user=request.user, initial=initial)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Scheduled. It will upload automatically at that time.")
        return redirect("dashboard")
    return _post_form_page(request, form, editing=False)


@login_required
def post_edit(request, pk):
    post = get_object_or_404(ScheduledPost, pk=pk, user=request.user)
    if post.status != ScheduledPost.Status.PENDING:
        messages.error(request, "Only posts that are still waiting can be edited.")
        return redirect("dashboard")
    form = PostForm(request.POST or None, instance=post, user=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Changes saved.")
        return redirect("dashboard")
    return _post_form_page(request, form, editing=True)


@login_required
@require_POST
def post_delete(request, pk):
    post = get_object_or_404(ScheduledPost, pk=pk, user=request.user)
    if post.status == ScheduledPost.Status.UPLOADING:
        messages.error(request, "This video is uploading right now and cannot be removed.")
    else:
        post.delete()
        messages.success(request, "Removed.")
    return redirect("dashboard")


@login_required
@require_POST
def post_retry(request, pk):
    post = get_object_or_404(ScheduledPost, pk=pk, user=request.user)
    if post.status != ScheduledPost.Status.FAILED:
        messages.error(request, "Only failed posts can be retried.")
    else:
        post.reset_for_retry()
        messages.success(request, "Queued again. It will upload within a minute if the scheduler is running.")
    return redirect("dashboard")


def health(request):
    """Open to everyone. A free uptime monitor opens this every few minutes so the host never puts the site to sleep."""
    return HttpResponse("ok", content_type="text/plain")
