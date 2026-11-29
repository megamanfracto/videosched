"""Everything that talks to Google: the OAuth flow and the resumable video upload."""
import json
import mimetypes
from dataclasses import dataclass

import httplib2
from django.conf import settings
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from .crypto import decrypt

TOKEN_URI = "https://oauth2.googleapis.com/token"
AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
CHUNK_SIZE = 8 * 1024 * 1024  # must be a multiple of 256 KB


class NeedsReconnect(Exception):
    """Google no longer accepts the stored authorization (expired, revoked, or testing-mode limit)."""


class RetryableUploadError(Exception):
    """A temporary problem (network, 5xx, rate limit). Worth trying again later."""


class UploadFailed(Exception):
    """A permanent problem. Retrying will not help."""


@dataclass
class UploadResult:
    video_id: str
    privacy: str
    thumbnail_error: str = ""


# ---- OAuth (the "Connect YouTube" button) -----------------------------------------
def build_flow(state=None, code_verifier=None):
    config = {
        "web": {
            "client_id": settings.GOOGLE_CLIENT_ID,
            "client_secret": settings.GOOGLE_CLIENT_SECRET,
            "auth_uri": AUTH_URI,
            "token_uri": TOKEN_URI,
            "redirect_uris": [settings.YOUTUBE_REDIRECT_URI],
        }
    }
    flow = Flow.from_client_config(
        config, scopes=settings.YOUTUBE_SCOPES, state=state, code_verifier=code_verifier
    )
    flow.redirect_uri = settings.YOUTUBE_REDIRECT_URI
    return flow


def _service(credentials):
    return build("youtube", "v3", credentials=credentials, cache_discovery=False)


def channel_info(credentials):
    """Return {'id', 'title'} of the signed-in user's channel, or None if they have none."""
    response = _service(credentials).channels().list(part="snippet", mine=True).execute()
    items = response.get("items") or []
    if not items:
        return None
    return {"id": items[0]["id"], "title": items[0]["snippet"]["title"]}


# ---- Uploading -------------------------------------------------------------------
def _credentials(account):
    credentials = Credentials(
        token=None,
        refresh_token=decrypt(account.refresh_token_enc),
        token_uri=TOKEN_URI,
        client_id=settings.GOOGLE_CLIENT_ID,
        client_secret=settings.GOOGLE_CLIENT_SECRET,
        scopes=settings.YOUTUBE_SCOPES,
    )
    try:
        credentials.refresh(Request())  # trades the refresh token for a fresh access token
    except RefreshError as exc:
        raise NeedsReconnect(f"Google rejected the saved authorization: {exc}") from exc
    return credentials


def _reason(exc: HttpError) -> str:
    try:
        return json.loads(exc.content.decode())["error"]["errors"][0]["reason"]
    except Exception:
        return ""


def classify_http_error(exc: HttpError) -> Exception:
    status = getattr(exc, "status_code", None) or getattr(exc.resp, "status", 0)
    reason = _reason(exc)
    message = f"YouTube API error {status}" + (f" ({reason})" if reason else "")
    if status in (429, 500, 502, 503, 504):
        return RetryableUploadError(message)
    if status == 401:
        return NeedsReconnect(message)
    return UploadFailed(message)


def upload_video(
    account,
    video_path,
    *,
    title,
    description,
    tags,
    visibility,
    category_id="22",
    thumbnail_path=None,
    progress=None,
) -> UploadResult:
    """Upload one file to the account's channel with a resumable, chunked upload."""
    youtube = _service(_credentials(account))
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": tags,
            "categoryId": category_id,
        },
        "status": {"privacyStatus": visibility, "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(
        video_path,
        mimetype=mimetypes.guess_type(video_path)[0] or "video/*",
        chunksize=CHUNK_SIZE,
        resumable=True,
    )
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    try:
        while response is None:
            status, response = request.next_chunk(num_retries=5)
            if status is not None and progress:
                progress(status.progress())
    except HttpError as exc:
        raise classify_http_error(exc) from exc
    except (OSError, httplib2.HttpLib2Error) as exc:
        raise RetryableUploadError(f"Network problem during upload: {exc}") from exc

    video_id = response["id"]
    result = UploadResult(video_id=video_id, privacy=response.get("status", {}).get("privacyStatus", ""))

    if thumbnail_path:  # optional extra call; the video is already live, so a failure here is not fatal
        try:
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(
                    thumbnail_path, mimetype=mimetypes.guess_type(thumbnail_path)[0] or "image/jpeg"
                ),
            ).execute(num_retries=3)
        except Exception as exc:  # noqa: BLE001
            result.thumbnail_error = str(exc)
    return result
