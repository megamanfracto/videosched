from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("partials/posts/", views.posts_rows, name="posts_rows"),
    path("healthz", views.health, name="health"),
    path("register/", views.register, name="register"),
    path("products/", views.products, name="products"),
    path("products/<int:pk>/photos/", views.product_add_images, name="product_add_images"),
    path("products/<int:pk>/delete/", views.product_delete, name="product_delete"),
    path("photos/<int:pk>/delete/", views.product_image_delete, name="product_image_delete"),
    path("videos/", views.videos, name="videos"),
    path("videos/<int:pk>/delete/", views.video_delete, name="video_delete"),
    path("schedule/", views.post_create, name="post_create"),
    path("schedule/<int:pk>/edit/", views.post_edit, name="post_edit"),
    path("schedule/<int:pk>/delete/", views.post_delete, name="post_delete"),
    path("schedule/<int:pk>/retry/", views.post_retry, name="post_retry"),
    path("youtube/connect/", views.youtube_connect, name="youtube_connect"),
    path("youtube/callback/", views.youtube_callback, name="youtube_callback"),
    path("youtube/disconnect/", views.youtube_disconnect, name="youtube_disconnect"),
]
