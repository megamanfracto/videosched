"""Cloudflare R2 access. R2 speaks the S3 protocol, so boto3 works as-is."""
import logging
import os
import tempfile

import boto3
from botocore.config import Config
from django.conf import settings

log = logging.getLogger(__name__)


def client():
    return boto3.client(
        "s3",
        endpoint_url=settings.STORAGE_ENDPOINT_URL or f"https://{settings.R2_ACCOUNT_ID}.r2.cloudflarestorage.com",
        aws_access_key_id=settings.R2_ACCESS_KEY_ID,
        aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY,
        region_name=settings.STORAGE_REGION,
        config=Config(
            signature_version="s3v4",
            retries={"max_attempts": 5, "mode": "standard"},
            # boto3 1.36+ adds checksum headers that some S3-compatible services reject, so only send them if required.
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


def download_to_tempfile(key: str) -> str:
    """Copy an R2 object to a temp file and return its path. The caller deletes it."""
    fd, path = tempfile.mkstemp(suffix=os.path.splitext(key)[1], dir=settings.UPLOAD_TEMP_DIR)
    os.close(fd)
    try:
        client().download_file(settings.R2_BUCKET, key, path)
    except Exception:
        if os.path.exists(path):
            os.remove(path)
        raise
    return path


def upload_file(path: str, key: str, content_type: str | None = None) -> None:
    extra = {"ContentType": content_type} if content_type else None
    client().upload_file(path, settings.R2_BUCKET, key, ExtraArgs=extra)


def upload_fileobj(fileobj, key: str, content_type: str | None = None) -> None:
    """Stream an open file (e.g. a browser upload) into the bucket."""
    extra = {"ContentType": content_type} if content_type else None
    client().upload_fileobj(fileobj, settings.R2_BUCKET, key, ExtraArgs=extra)


def presigned_url(key: str, expires: int = 3600) -> str:
    """A temporary link so the browser can show a private image or play a private video."""
    return client().generate_presigned_url(
        "get_object", Params={"Bucket": settings.R2_BUCKET, "Key": key}, ExpiresIn=expires
    )


def delete_object(key: str) -> None:
    """Best effort: a leftover file in the bucket is harmless, so never raise."""
    try:
        client().delete_object(Bucket=settings.R2_BUCKET, Key=key)
    except Exception:  # noqa: BLE001
        log.warning("Could not delete %s from storage", key, exc_info=True)
