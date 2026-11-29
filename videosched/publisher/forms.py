import os
from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm
from django.utils import timezone

from .models import Product, ProductImage, ScheduledPost, VideoAsset

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}


class Styled:
    """Gives every field the Bootstrap look the rest of the site uses."""

    def style_fields(self):
        for field in self.fields.values():
            widget = field.widget
            css = "form-select" if isinstance(widget, forms.Select) else "form-control"
            widget.attrs["class"] = f"{widget.attrs.get('class', '')} {css}".strip()


class RegisterForm(Styled, UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = get_user_model()
        fields = ("username", "email")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.style_fields()


class ProductForm(Styled, forms.ModelForm):
    class Meta:
        model = Product
        fields = ["name", "title", "description", "tags"]
        labels = {"name": "Product name", "title": "Default video title"}
        help_texts = {"tags": "Comma-separated, e.g. leather, wallet, gift"}
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.style_fields()


class VideoUploadForm(Styled, forms.Form):
    file = forms.FileField(label="Video file", widget=forms.ClearableFileInput(attrs={"accept": "video/*"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.style_fields()

    def clean_file(self):
        f = self.cleaned_data["file"]
        ext = os.path.splitext(f.name)[1].lower()
        if ext not in VIDEO_EXTENSIONS:
            raise forms.ValidationError("Please choose a video file (mp4, mov, webm, mkv or avi).")
        limit = settings.MAX_VIDEO_MB * 1024 * 1024
        if f.size > limit:
            raise forms.ValidationError(f"That video is too large. The limit is {settings.MAX_VIDEO_MB} MB.")
        return f


class PostForm(Styled, forms.ModelForm):
    thumbnail = forms.ModelChoiceField(
        queryset=ProductImage.objects.none(),
        required=False,
        empty_label="No custom thumbnail",
        help_text="Pick one of your product photos. YouTube may need a verified channel to accept custom thumbnails.",
    )

    field_order = ["video", "product", "title", "description", "tags", "thumbnail", "visibility", "publish_at"]

    class Meta:
        model = ScheduledPost
        fields = ["video", "product", "title", "description", "tags", "visibility", "publish_at"]
        labels = {"publish_at": "Publish at (your local time)"}
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "publish_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["video"].queryset = VideoAsset.objects.filter(user=user)
        self.fields["video"].empty_label = "Choose an uploaded video"
        self.fields["product"].queryset = Product.objects.filter(user=user)
        self.fields["product"].required = False
        self.fields["product"].empty_label = "No product"
        images = ProductImage.objects.filter(product__user=user).select_related("product")
        self.fields["thumbnail"].queryset = images
        self.fields["thumbnail"].label_from_instance = lambda image: f"{image.product.name} - photo {image.pk}"
        if self.instance.pk and self.instance.thumbnail_key:
            self.fields["thumbnail"].initial = images.filter(r2_key=self.instance.thumbnail_key).first()
        self.style_fields()

    def clean_publish_at(self):
        when = self.cleaned_data["publish_at"]
        if when < timezone.now() - timedelta(minutes=1):
            raise forms.ValidationError("Pick a time in the future.")
        return when

    def save(self, commit=True):
        post = super().save(commit=False)
        post.user = self.user
        thumbnail = self.cleaned_data.get("thumbnail")
        post.thumbnail_key = thumbnail.r2_key if thumbnail else ""
        if commit:
            post.save()
        return post
