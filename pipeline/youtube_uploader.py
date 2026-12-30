#!/usr/bin/env python3
"""
Unified YouTube Data API v3 (videos.insert) uploader & scheduler for both
YouTube Shorts (VIDEO_TYPE=short) and Long-Form Videos (VIDEO_TYPE=long).

YouTube Scheduling Rule:
  To let YouTube hold a video for ~1 hour (HD processing + copyright checks)
  and automatically publish it at the exact target time, ALWAYS upload with:
    - status.privacyStatus = "private"
    - status.publishAt     = "YYYY-MM-DDTHH:MM:SS+01:00"  (WAT / Africa/Lagos)

Daily Schedule (WAT / UTC+1):
  Shorts (3/day):
    - 06:00 AM WAT (0 5 * * * UTC)  -> publishAt 07:00 AM WAT (PUBLISH_HOUR=07)
    - 11:00 AM WAT (0 10 * * * UTC) -> publishAt 12:00 PM WAT (PUBLISH_HOUR=12)
    - 02:00 PM WAT (0 13 * * * UTC) -> publishAt 03:00 PM WAT (PUBLISH_HOUR=15)
  Long-Form (2/day):
    - 05:00 AM WAT (0 4 * * * UTC)  -> publishAt 06:00 AM WAT (PUBLISH_HOUR=06)
    - 01:00 PM WAT (0 12 * * * UTC) -> publishAt 02:00 PM WAT (PUBLISH_HOUR=14)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from thumbnail_builder import upload_thumbnail_safe  # noqa: E402

# Fixed UTC+1 offset (Nigeria / Africa/Lagos has no DST; works on every OS without tzdata)
WAT_TZ = timezone(timedelta(hours=1), name="WAT")

ALLOWED_PUBLISH_HOURS: dict[str, tuple[int, ...]] = {
    "short": (7, 12, 15),
    "long": (6, 14),
}


def resolve_publish_hour(
    publish_hour: str | int | None = None,
    video_type: str = "",
    now_utc: datetime | None = None,
) -> int | None:
    """Resolve target WAT publish hour from explicit flag/env (`PUBLISH_HOUR`) or nearest slot for `video_type`."""
    raw = str(publish_hour if publish_hour is not None else os.getenv("PUBLISH_HOUR", "")).strip()
    if raw:
        try:
            hr = int(raw)
        except ValueError as exc:
            raise ValueError(f"Invalid PUBLISH_HOUR='{raw}'. Expected integer 0-23.") from exc
        if not (0 <= hr <= 23):
            raise ValueError(f"PUBLISH_HOUR={hr} out of range (expected 0-23).")
        return hr

    vtype = str(video_type or os.getenv("VIDEO_TYPE", "")).strip().lower()
    slots = ALLOWED_PUBLISH_HOURS.get(vtype)
    if not slots:
        return None
    now_wat = (now_utc or datetime.now(timezone.utc)).astimezone(WAT_TZ)
    for hr in slots:
        if hr > now_wat.hour or (hr == now_wat.hour and now_wat.minute < 55):
            return hr
    return slots[0]


def compute_wat_publish_at(
    publish_hour: str | int | None = None,
    video_type: str = "",
    now_utc: datetime | None = None,
) -> str:
    """
    Dynamically calculate today's date in WAT (UTC+1 / Africa/Lagos) and return
    an ISO-8601 `publishAt` timestamp string: `YYYY-MM-DDTHH:MM:SS+01:00`.

    If GitHub Actions ran late enough that the target hour already passed (or is < 2 min away),
    safely schedules 10 minutes ahead in WAT so YouTube never rejects a past timestamp.
    """
    now_wat = (now_utc or datetime.now(timezone.utc)).astimezone(WAT_TZ)
    target_hr = resolve_publish_hour(publish_hour=publish_hour, video_type=video_type, now_utc=now_wat)
    if target_hr is None:
        return ""

    target = now_wat.replace(hour=target_hr, minute=0, second=0, microsecond=0)
    if target <= now_wat + timedelta(minutes=2):
        # If delayed past the target hour on the same day, bump gently ahead so API accepts publishAt
        bumped = (now_wat + timedelta(minutes=10)).replace(second=0, microsecond=0)
        print(
            f"[youtube_schedule] Target {target.isoformat()} already passed/too close "
            f"(now={now_wat.strftime('%Y-%m-%dT%H:%M:%S+01:00')}); bumping publishAt to {bumped.isoformat()}.",
            file=sys.stderr,
            flush=True,
        )
        target = bumped

    return target.strftime("%Y-%m-%dT%H:%M:%S+01:00")


def parse_youtube_token_json(raw: str) -> dict[str, Any]:
    """Parse YOUTUBE_TOKEN_JSON flexibly (BOM, fences, prefixed paste, Python dict, or base64 JSON)."""
    import ast
    import base64
    import re

    cleaned = (raw or "").replace("\ufeff", "").replace("\u200b", "").replace("\u200c", "").replace("\u200d", "").strip()
    if not cleaned:
        raise ValueError("YOUTUBE_TOKEN_JSON is empty.")

    # Strip accidental markdown fences
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    # 1. Direct JSON parse (handles double-encoded JSON strings too)
    for candidate in (cleaned,):
        try:
            obj = json.loads(candidate)
            if isinstance(obj, str):
                obj = json.loads(obj)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass

    # 2. Extract first {...} object (handles pasting "YOUTUBE_TOKEN_JSON:\n{...}")
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        snippet = cleaned[start : end + 1]
        try:
            obj = json.loads(snippet)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
        try:
            obj = ast.literal_eval(snippet)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass

    # 3. Base64-encoded JSON fallback
    try:
        padded = cleaned + "=" * (-len(cleaned) % 4)
        decoded = base64.b64decode(padded, validate=True).decode("utf-8").strip()
        obj = json.loads(decoded)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass

    raise ValueError(
        f"YOUTUBE_TOKEN_JSON is not a valid JSON object (length={len(cleaned)}). "
        "Paste the single-line {...} JSON output from token.json, or leave it blank and set "
        "YOUTUBE_CLIENT_ID + YOUTUBE_CLIENT_SECRET + YOUTUBE_REFRESH_TOKEN."
    )


def load_youtube_credentials():
    """Load OAuth credentials for YouTube Data API v3 (`youtube.upload` scope)."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    scopes = ["https://www.googleapis.com/auth/youtube.upload"]
    raw_token = os.getenv("YOUTUBE_TOKEN_JSON", "").strip()
    token_err: Exception | None = None
    if raw_token:
        try:
            info = parse_youtube_token_json(raw_token)
            if info.get("refresh_token") and info.get("client_id") and info.get("client_secret"):
                creds = Credentials.from_authorized_user_info(info, scopes=scopes)
            else:
                creds = Credentials(
                    token=info.get("token"),
                    refresh_token=info.get("refresh_token"),
                    token_uri=info.get("token_uri") or "https://oauth2.googleapis.com/token",
                    client_id=info.get("client_id"),
                    client_secret=info.get("client_secret"),
                    scopes=scopes,
                )
            if not creds.valid and creds.refresh_token:
                creds.refresh(Request())
            return creds
        except Exception as exc:
            token_err = exc
            print(
                f"[youtube_auth] Warning: could not use YOUTUBE_TOKEN_JSON ({exc}); "
                "checking YOUTUBE_CLIENT_ID + YOUTUBE_CLIENT_SECRET + YOUTUBE_REFRESH_TOKEN fallback...",
                file=sys.stderr,
                flush=True,
            )

    client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    refresh_token = os.getenv("YOUTUBE_REFRESH_TOKEN", "").strip()
    if not (client_id and client_secret and refresh_token):
        if token_err:
            raise RuntimeError(str(token_err)) from token_err
        raise RuntimeError(
            "Provide YOUTUBE_TOKEN_JSON or YOUTUBE_CLIENT_ID + YOUTUBE_CLIENT_SECRET + YOUTUBE_REFRESH_TOKEN for upload."
        )
    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=scopes,
    )
    creds.refresh(Request())
    return creds


def build_video_status_body(
    privacy_status: str = "private",
    publish_at: str = "",
) -> dict[str, Any]:
    """
    Build YouTube `status` resource.
    When `publish_at` is set, ALWAYS enforces `privacyStatus: "private"` (never "unlisted")
    per YouTube Data API v3 scheduling rules.
    """
    if publish_at:
        return {
            "privacyStatus": "private",
            "publishAt": publish_at,
            "selfDeclaredMadeForKids": False,
        }
    allowed = {"private", "unlisted", "public"}
    safe_privacy = privacy_status if privacy_status in allowed else "private"
    return {
        "privacyStatus": safe_privacy,
        "selfDeclaredMadeForKids": False,
    }


# Suppress subscriber notifications during the 7-day launch window (2026-12-28 -> 2027-01-04 WAT).
# Override via env var NOTIFY_SUBSCRIBERS_QUIET_UNTIL (ISO-8601 timestamp or empty string to disable).
DEFAULT_NOTIFY_QUIET_UNTIL_WAT = "2027-01-04T23:59:59+01:00"


def should_notify_subscribers(requested: bool, now_utc: datetime | None = None) -> bool:
    """Return False during the initial 7-day quiet window; otherwise honor `requested`."""
    raw_until = os.getenv("NOTIFY_SUBSCRIBERS_QUIET_UNTIL", DEFAULT_NOTIFY_QUIET_UNTIL_WAT).strip()
    if raw_until:
        try:
            quiet_until = datetime.fromisoformat(raw_until.replace("Z", "+00:00"))
            if quiet_until.tzinfo is None:
                quiet_until = quiet_until.replace(tzinfo=WAT_TZ)
            now_wat = (now_utc or datetime.now(timezone.utc)).astimezone(WAT_TZ)
            if now_wat <= quiet_until:
                return False
        except ValueError:
            pass
    return bool(requested)


def upload_video_to_youtube(
    video_path: Path,
    title: str,
    description: str,
    tags: list[str] | None = None,
    category_id: str = "27",
    video_type: str = "",
    privacy_status: str = "private",
    publish_hour: str | int | None = None,
    publish_at: str = "",
    notify_subscribers: bool = False,
    thumbnail_path: Path | None = None,
    youtube_client: Any = None,
) -> dict[str, Any]:
    """Upload a Short or Long-Form video via `videos.insert` with optional WAT `publishAt` scheduling."""
    if not video_path.is_file():
        raise FileNotFoundError(f"Video file not found: {video_path}")

    resolved_vtype = str(video_type or os.getenv("VIDEO_TYPE", "long")).strip().lower()
    if resolved_vtype not in ("short", "long"):
        resolved_vtype = "long"

    effective_publish_at = str(publish_at or "").strip()
    if not effective_publish_at:
        raw_hr = publish_hour if publish_hour is not None else os.getenv("PUBLISH_HOUR", "")
        if str(raw_hr).strip():
            effective_publish_at = compute_wat_publish_at(publish_hour=raw_hr, video_type=resolved_vtype)

    status_body = build_video_status_body(privacy_status=privacy_status, publish_at=effective_publish_at)
    effective_notify = should_notify_subscribers(bool(notify_subscribers))

    safe_tags = list(tags or (
        ["shorts", "space", "earth", "science", "engineering", "mystery"]
        if resolved_vtype == "short"
        else ["documentary", "earth", "space", "science", "mystery"]
    ))[:20]

    body = {
        "snippet": {
            "title": str(title or "Untitled")[:100],
            "description": str(description or "")[:5000],
            "tags": safe_tags,
            "categoryId": str(category_id or "27"),
        },
        "status": status_body,
    }

    yt = youtube_client
    if yt is None:
        from googleapiclient.discovery import build
        creds = load_youtube_credentials()
        yt = build("youtube", "v3", credentials=creds)

    from googleapiclient.http import MediaFileUpload
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024)
    insert_kwargs: dict[str, Any] = {
        "part": "snippet,status",
        "body": body,
        "media_body": media,
        "notifySubscribers": effective_notify,
    }

    request = yt.videos().insert(**insert_kwargs)
    response = None
    while response is None:
        _, response = request.next_chunk()

    vid_id = response.get("id")
    thumb_uploaded = False
    if vid_id and thumbnail_path is not None and thumbnail_path.is_file():
        thumb_uploaded = upload_thumbnail_safe(yt, vid_id, thumbnail_path)
        print(f"[thumbnail] Upload for {vid_id}: {'OK' if thumb_uploaded else 'skipped/restricted'}", flush=True)

    watch_url = (
        f"https://www.youtube.com/shorts/{vid_id}"
        if (vid_id and resolved_vtype == "short")
        else (f"https://www.youtube.com/watch?v={vid_id}" if vid_id else "")
    )
    final_privacy = response.get("status", {}).get("privacyStatus", status_body["privacyStatus"])
    final_publish_at = response.get("status", {}).get("publishAt") or effective_publish_at or None

    print(
        f"[youtube_upload] Uploaded {resolved_vtype} {vid_id} | privacyStatus={final_privacy} | "
        f"notifySubscribers={effective_notify} | publishAt={final_publish_at or 'immediate/manual'} | url={watch_url}",
        flush=True,
    )
    return {
        "videoId": vid_id,
        "videoType": resolved_vtype,
        "privacyStatus": final_privacy,
        "notifySubscribers": effective_notify,
        "publishAt": final_publish_at,
        "watchUrl": watch_url,
        "thumbnailUploaded": thumb_uploaded,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload and schedule YouTube Shorts or Long-Form videos (WAT / UTC+1).")
    parser.add_argument("--video-path", required=True, help="Path to MP4 file.")
    parser.add_argument("--title", required=True, help="Video title (max 100 chars).")
    parser.add_argument("--description", default="", help="Video description text.")
    parser.add_argument("--description-file", default="", help="Optional path to description text file.")
    parser.add_argument("--video-type", default=os.getenv("VIDEO_TYPE", "long"), choices=("short", "long"))
    parser.add_argument("--publish-hour", default=os.getenv("PUBLISH_HOUR", ""), help="Target WAT publish hour (e.g. 07, 12, 15, 06, 14).")
    parser.add_argument("--privacy-status", default=os.getenv("YOUTUBE_PRIVACY_STATUS", "private"))
    parser.add_argument("--category-id", default=os.getenv("YOUTUBE_CATEGORY_ID", "27"))
    parser.add_argument("--thumbnail-path", default="", help="Optional JPEG thumbnail path.")
    parser.add_argument("--notify-subscribers", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Print computed WAT publishAt payload without uploading.")
    args = parser.parse_args()

    desc = args.description
    if args.description_file:
        dp = Path(args.description_file)
        if dp.is_file():
            desc = dp.read_text(encoding="utf-8")

    publish_at = compute_wat_publish_at(publish_hour=args.publish_hour, video_type=args.video_type) if str(args.publish_hour).strip() else ""
    if args.dry_run:
        payload = {
            "videoType": args.video_type,
            "title": args.title[:100],
            "status": build_video_status_body(privacy_status=args.privacy_status, publish_at=publish_at),
        }
        print(json.dumps(payload, indent=2), flush=True)
        return 0

    thumb = Path(args.thumbnail_path) if args.thumbnail_path else None
    result = upload_video_to_youtube(
        video_path=Path(args.video_path),
        title=args.title,
        description=desc,
        category_id=args.category_id,
        video_type=args.video_type,
        privacy_status=args.privacy_status,
        publish_hour=args.publish_hour,
        publish_at=publish_at,
        notify_subscribers=args.notify_subscribers,
        thumbnail_path=thumb,
    )
    print(json.dumps(result, indent=2), flush=True)

    summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(f"## YouTube Upload ({result['videoType']})\n")
            fh.write(f"- **URL:** {result['watchUrl']}\n")
            fh.write(f"- **Privacy Status:** `{result['privacyStatus']}`\n")
            fh.write(f"- **Scheduled Publish (WAT):** `{result['publishAt'] or 'manual'}`\n")
            fh.write(f"- **Custom Thumbnail:** {'Uploaded' if result['thumbnailUploaded'] else 'Skipped/Restricted'}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
