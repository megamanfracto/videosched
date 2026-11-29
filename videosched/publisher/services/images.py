"""Product photos are shrunk and saved as JPEG so they are small enough to use as YouTube thumbnails (limit 2 MB)."""
from io import BytesIO

from PIL import Image, ImageOps

MAX_SIZE = (1920, 1080)


def prepare_image(uploaded) -> BytesIO:
    """Return a JPEG copy of an uploaded image. Raises if the file is not a real image."""
    image = Image.open(uploaded)
    image.load()
    image = ImageOps.exif_transpose(image).convert("RGB")  # exif_transpose fixes sideways phone photos
    image.thumbnail(MAX_SIZE)
    out = BytesIO()
    image.save(out, "JPEG", quality=85, optimize=True)
    out.seek(0)
    return out
