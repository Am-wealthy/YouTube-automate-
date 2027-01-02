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

from thumbnail_builder import build_seo_tags, upload_thumbnail_safe  # noqa: E402

CHANNEL_CONFIG_PATH = SCRIPT_DIR.parent / "config" / "channel_config.json"


def load_channel_config() -> dict[str, Any]:
    if CHANNEL_CONFIG_PATH.is_file():
        try:
            data = json.loads(CHANNEL_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def resolve_video_language(language: str = "") -> str:
    env_lang = os.getenv("YOUTUBE_LANGUAGE", "").strip()
    cfg_lang = str(load_channel_config().get("language") or "").strip()
    val = str(language or env_lang or cfg_lang or "en").strip()
    return val[:16] or "en"


def resolve_category_id(category_id: str = "", angle: str = "") -> str:
    cfg = load_channel_config()
    cat_map = cfg.get("categoryMap") if isinstance(cfg.get("categoryMap"), dict) else {}
    if angle:
        for k, v in cat_map.items():
            if str(k).strip().lower() == str(angle).strip().lower():
                return str(v)
    raw = str(category_id or os.getenv("YOUTUBE_CATEGORY_ID", "") or cfg.get("categoryId") or "27").strip()
    return raw if raw.isdigit() else "27"


def resolve_playlist_name(video_type: str = "long", angle: str = "", explicit_name: str = "") -> str:
    if str(explicit_name or "").strip():
        return str(explicit_name).strip()[:150]
    vtype = "short" if str(video_type or "").strip().lower() == "short" else "long"
    cfg = load_channel_config()
    pmap = ((cfg.get("playlistMap") or {}).get(vtype)) if isinstance(cfg.get("playlistMap"), dict) else {}
    if isinstance(pmap, dict):
        if angle:
            for k, v in pmap.items():
                if k != "default" and str(k).strip().lower() in str(angle).strip().lower():
                    return str(v)[:150]
        if pmap.get("default"):
            return str(pmap["default"])[:150]
    return "Love & Relationships Shorts" if vtype == "short" else "Love & Relationships Deep Dives"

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

    default_scopes = ["https://www.googleapis.com/auth/youtube.upload"]
    raw_token = os.getenv("YOUTUBE_TOKEN_JSON", "").strip()
    token_err: Exception | None = None
    if raw_token:
        try:
            info = parse_youtube_token_json(raw_token)
            token_scopes = info.get("scopes") if isinstance(info.get("scopes"), list) and info.get("scopes") else default_scopes
            if info.get("refresh_token") and info.get("client_id") and info.get("client_secret"):
                creds = Credentials.from_authorized_user_info(info, scopes=token_scopes)
            else:
                creds = Credentials(
                    token=info.get("token"),
                    refresh_token=info.get("refresh_token"),
                    token_uri=info.get("token_uri") or "https://oauth2.googleapis.com/token",
                    client_id=info.get("client_id"),
                    client_secret=info.get("client_secret"),
                    scopes=token_scopes,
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
    env_scopes_raw = os.getenv("YOUTUBE_OAUTH_SCOPES", "").strip()
    env_scopes = [s.strip() for s in env_scopes_raw.split(",") if s.strip()] if env_scopes_raw else default_scopes
    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=env_scopes,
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


def add_video_to_playlist_safe(
    youtube_client: Any,
    video_id: str,
    playlist_name: str,
    playlist_description: str = "",
) -> dict[str, Any]:
    """Find or create a YouTube playlist by title and insert `video_id`. Degrades cleanly if scope is missing."""
    name = str(playlist_name or "").strip()
    if not video_id or not name:
        return {"added": False, "playlistName": name, "reason": "skipped"}
    try:
        playlist_id = ""
        page_token: str | None = None
        for _ in range(4):
            req = youtube_client.playlists().list(
                part="snippet",
                mine=True,
                maxResults=50,
                **({"pageToken": page_token} if page_token else {}),
            )
            resp = req.execute() or {}
            for item in (resp.get("items") or []):
                sn = item.get("snippet") or {}
                if str(sn.get("title") or "").strip().lower() == name.lower():
                    playlist_id = str(item.get("id") or "")
                    break
            if playlist_id:
                break
            page_token = resp.get("nextPageToken")
            if not page_token:
                break

        if not playlist_id:
            created = youtube_client.playlists().insert(
                part="snippet,status",
                body={
                    "snippet": {
                        "title": name[:150],
                        "description": (playlist_description or f"Curated videos in {name}.").strip()[:5000],
                    },
                    "status": {"privacyStatus": "public"},
                },
            ).execute() or {}
            playlist_id = str(created.get("id") or "")

        if not playlist_id:
            return {"added": False, "playlistName": name, "reason": "playlist_id_missing"}

        youtube_client.playlistItems().insert(
            part="snippet",
            body={
                "snippet": {
                    "playlistId": playlist_id,
                    "resourceId": {"kind": "youtube#video", "videoId": video_id},
                }
            },
        ).execute()
        print(f"[playlist] Added {video_id} -> '{name}' ({playlist_id})", flush=True)
        return {"added": True, "playlistId": playlist_id, "playlistName": name}
    except Exception as exc:
        msg = str(exc)
        hint = " (Re-auth token with youtube.force-ssl scope to enable auto-playlists.)" if ("403" in msg or "insufficient" in msg.lower()) else ""
        print(f"[playlist] Skipped '{name}' for {video_id}: {msg}{hint}", flush=True)
        return {"added": False, "playlistName": name, "reason": msg[:240]}


def upload_captions_safe(
    youtube_client: Any,
    video_id: str,
    captions_path: Path | None,
    language: str = "en",
    track_name: str = "English",
) -> bool:
    """Upload SRT/VTT subtitles via `captions.insert`. Degrades cleanly if scope is missing."""
    if not video_id or captions_path is None or not captions_path.is_file():
        return False
    if captions_path.stat().st_size <= 0:
        return False
    try:
        from googleapiclient.http import MediaFileUpload

        media = MediaFileUpload(str(captions_path), mimetype="application/octet-stream", resumable=False)
        youtube_client.captions().insert(
            part="snippet",
            body={
                "snippet": {
                    "videoId": video_id,
                    "language": resolve_video_language(language),
                    "name": track_name[:60],
                    "isDraft": False,
                }
            },
            media_body=media,
        ).execute()
        print(f"[captions] Uploaded {captions_path.name} ({language}) for {video_id}.", flush=True)
        return True
    except Exception as exc:
        msg = str(exc)
        hint = " (Re-auth token with youtube.force-ssl scope to enable caption track upload.)" if ("403" in msg or "insufficient" in msg.lower()) else ""
        print(f"[captions] Skipped {captions_path.name} for {video_id}: {msg}{hint}", flush=True)
        return False


def post_comment_safe(
    youtube_client: Any,
    video_id: str,
    comment_text: str,
) -> dict[str, Any]:
    """
    Post the top-level engagement question comment via `commentThreads.insert`.
    Note: YouTube Data API v3 does not expose a 'pin comment' endpoint; pin with 1 click in Studio.
    """
    text = str(comment_text or "").strip()
    if not video_id or not text:
        return {"posted": False, "reason": "skipped"}
    try:
        resp = youtube_client.commentThreads().insert(
            part="snippet",
            body={
                "snippet": {
                    "videoId": video_id,
                    "topLevelComment": {
                        "snippet": {"textOriginal": text[:1000]}
                    },
                }
            },
        ).execute() or {}
        cid = str(resp.get("id") or "")
        print(f"[comment] Posted top-level comment {cid} on {video_id} (pin it in YouTube Studio).", flush=True)
        return {"posted": True, "commentId": cid, "text": text}
    except Exception as exc:
        msg = str(exc)
        hint = " (Re-auth token with youtube.force-ssl scope, or post & pin manually from pinned_comment.txt.)" if ("403" in msg or "insufficient" in msg.lower()) else ""
        print(f"[comment] Skipped comment post on {video_id}: {msg}{hint}", flush=True)
        return {"posted": False, "text": text, "reason": msg[:240]}


def upload_video_to_youtube(
    video_path: Path,
    title: str,
    description: str,
    tags: list[str] | None = None,
    category_id: str = "",
    video_type: str = "",
    privacy_status: str = "private",
    publish_hour: str | int | None = None,
    publish_at: str = "",
    notify_subscribers: bool = False,
    thumbnail_path: Path | None = None,
    youtube_client: Any = None,
    language: str = "",
    playlist_name: str = "",
    angle: str = "",
    hashtags: list[str] | None = None,
    topic: str = "",
    captions_path: Path | None = None,
    pinned_comment: str = "",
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

    safe_tags = build_seo_tags(
        title=title,
        topic=topic,
        hashtags=hashtags,
        raw_tags=tags,
        video_type=resolved_vtype,
        angle=angle,
    )
    resolved_lang = resolve_video_language(language)
    resolved_category = resolve_category_id(category_id=category_id, angle=angle)
    resolved_playlist = resolve_playlist_name(video_type=resolved_vtype, angle=angle, explicit_name=playlist_name)

    body = {
        "snippet": {
            "title": str(title or "Untitled")[:100],
            "description": str(description or "")[:5000],
            "tags": safe_tags,
            "categoryId": resolved_category,
            "defaultLanguage": resolved_lang,
            "defaultAudioLanguage": resolved_lang,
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

    playlist_result = {"added": False, "playlistName": resolved_playlist, "reason": "skipped"}
    if vid_id and resolved_playlist:
        playlist_result = add_video_to_playlist_safe(yt, vid_id, resolved_playlist)

    captions_uploaded = False
    if vid_id and captions_path is not None and captions_path.is_file():
        captions_uploaded = upload_captions_safe(yt, vid_id, captions_path, language=resolved_lang)

    comment_result = {"posted": False, "text": str(pinned_comment or "").strip(), "reason": "skipped"}
    if vid_id and str(pinned_comment or "").strip():
        comment_result = post_comment_safe(yt, vid_id, str(pinned_comment).strip())

    watch_url = (
        f"https://www.youtube.com/shorts/{vid_id}"
        if (vid_id and resolved_vtype == "short")
        else (f"https://www.youtube.com/watch?v={vid_id}" if vid_id else "")
    )
    final_privacy = response.get("status", {}).get("privacyStatus", status_body["privacyStatus"])
    final_publish_at = response.get("status", {}).get("publishAt") or effective_publish_at or None

    print(
        f"[youtube_upload] Uploaded {resolved_vtype} {vid_id} | privacyStatus={final_privacy} | "
        f"cat={resolved_category} | lang={resolved_lang} | tags={len(safe_tags)} | "
        f"playlist={'OK' if playlist_result.get('added') else 'pending/scope'} | "
        f"captions={'OK' if captions_uploaded else 'none/scope'} | "
        f"comment={'OK' if comment_result.get('posted') else 'manual/scope'} | "
        f"notifySubscribers={effective_notify} | publishAt={final_publish_at or 'immediate/manual'} | url={watch_url}",
        flush=True,
    )
    return {
        "videoId": vid_id,
        "videoType": resolved_vtype,
        "privacyStatus": final_privacy,
        "categoryId": resolved_category,
        "language": resolved_lang,
        "tags": safe_tags,
        "tagsCount": len(safe_tags),
        "playlist": playlist_result,
        "captionsUploaded": captions_uploaded,
        "comment": comment_result,
        "notifySubscribers": effective_notify,
        "publishAt": final_publish_at,
        "watchUrl": watch_url,
        "thumbnailUploaded": thumb_uploaded,
    }


def _parse_cli_tags(raw_tags: str, tags_file: str) -> list[str]:
    out: list[str] = []
    if tags_file:
        tp = Path(tags_file)
        if tp.is_file():
            txt = tp.read_text(encoding="utf-8").strip()
            try:
                loaded = json.loads(txt)
                if isinstance(loaded, list):
                    out.extend(str(x) for x in loaded)
                elif isinstance(loaded, dict) and isinstance(loaded.get("tags"), list):
                    out.extend(str(x) for x in loaded["tags"])
            except Exception:
                out.extend(p.strip() for p in txt.replace("\n", ",").split(",") if p.strip())
    if raw_tags:
        out.extend(p.strip() for p in raw_tags.split(",") if p.strip())
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload and schedule YouTube Shorts or Long-Form videos (WAT / UTC+1).")
    parser.add_argument("--video-path", required=True, help="Path to MP4 file.")
    parser.add_argument("--title", required=True, help="Video title (max 100 chars).")
    parser.add_argument("--description", default="", help="Video description text.")
    parser.add_argument("--description-file", default="", help="Optional path to description text file.")
    parser.add_argument("--tags", default="", help="Comma-separated YouTube Studio tags.")
    parser.add_argument("--tags-file", default="", help="Optional JSON or comma-separated tags file.")
    parser.add_argument("--video-type", default=os.getenv("VIDEO_TYPE", "long"), choices=("short", "long"))
    parser.add_argument("--angle", default="", help="Optional niche angle (Red Flags / Science of Attraction / Specific Scenarios).")
    parser.add_argument("--playlist-name", default="", help="Optional YouTube playlist title.")
    parser.add_argument("--language", default=os.getenv("YOUTUBE_LANGUAGE", ""), help="Video/audio language code (default: en).")
    parser.add_argument("--captions-path", default="", help="Optional SRT subtitle file to upload.")
    parser.add_argument("--pinned-comment", default="", help="Optional engagement question comment to post.")
    parser.add_argument("--pinned-comment-file", default="", help="Optional file containing engagement question comment.")
    parser.add_argument("--publish-hour", default=os.getenv("PUBLISH_HOUR", ""), help="Target WAT publish hour (e.g. 07, 12, 15, 06, 14).")
    parser.add_argument("--privacy-status", default=os.getenv("YOUTUBE_PRIVACY_STATUS", "private"))
    parser.add_argument("--category-id", default=os.getenv("YOUTUBE_CATEGORY_ID", ""))
    parser.add_argument("--thumbnail-path", default="", help="Optional JPEG thumbnail path.")
    parser.add_argument("--notify-subscribers", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Print computed WAT publishAt payload without uploading.")
    args = parser.parse_args()

    desc = args.description
    if args.description_file:
        dp = Path(args.description_file)
        if dp.is_file():
            desc = dp.read_text(encoding="utf-8")

    comment_text = args.pinned_comment
    if args.pinned_comment_file:
        cp = Path(args.pinned_comment_file)
        if cp.is_file():
            comment_text = cp.read_text(encoding="utf-8").strip()

    cli_tags = _parse_cli_tags(args.tags, args.tags_file)
    resolved_tags = build_seo_tags(title=args.title, raw_tags=cli_tags, video_type=args.video_type, angle=args.angle)
    resolved_lang = resolve_video_language(args.language)
    resolved_cat = resolve_category_id(args.category_id, angle=args.angle)
    resolved_playlist = resolve_playlist_name(video_type=args.video_type, angle=args.angle, explicit_name=args.playlist_name)

    publish_at = compute_wat_publish_at(publish_hour=args.publish_hour, video_type=args.video_type) if str(args.publish_hour).strip() else ""
    if args.dry_run:
        payload = {
            "videoType": args.video_type,
            "title": args.title[:100],
            "categoryId": resolved_cat,
            "language": resolved_lang,
            "playlist": resolved_playlist,
            "tags": resolved_tags,
            "pinnedComment": comment_text,
            "status": build_video_status_body(privacy_status=args.privacy_status, publish_at=publish_at),
        }
        print(json.dumps(payload, indent=2), flush=True)
        return 0

    thumb = Path(args.thumbnail_path) if args.thumbnail_path else None
    cap = Path(args.captions_path) if args.captions_path else None
    result = upload_video_to_youtube(
        video_path=Path(args.video_path),
        title=args.title,
        description=desc,
        tags=resolved_tags,
        category_id=resolved_cat,
        video_type=args.video_type,
        privacy_status=args.privacy_status,
        publish_hour=args.publish_hour,
        publish_at=publish_at,
        notify_subscribers=args.notify_subscribers,
        thumbnail_path=thumb,
        language=resolved_lang,
        playlist_name=resolved_playlist,
        angle=args.angle,
        captions_path=cap,
        pinned_comment=comment_text,
    )
    print(json.dumps(result, indent=2), flush=True)

    summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(f"## YouTube Upload ({result['videoType']})\n")
            fh.write(f"- **URL:** {result['watchUrl']}\n")
            fh.write(f"- **Privacy Status:** `{result['privacyStatus']}`\n")
            fh.write(f"- **Scheduled Publish (WAT):** `{result['publishAt'] or 'manual'}`\n")
            fh.write(f"- **Category ID / Language:** `{result['categoryId']}` / `{result['language']}`\n")
            fh.write(f"- **Tags ({result['tagsCount']}):** {', '.join(result['tags'])}\n")
            fh.write(f"- **Playlist:** `{result['playlist'].get('playlistName')}` ({'Added' if result['playlist'].get('added') else 'Needs Studio/scope'})\n")
            fh.write(f"- **Captions Track:** {'Uploaded' if result['captionsUploaded'] else 'Skipped/scope'}\n")
            fh.write(f"- **Custom Thumbnail:** {'Uploaded' if result['thumbnailUploaded'] else 'Skipped/Restricted'}\n")
            if comment_text:
                fh.write(f"- **Comment Prompt (pin in Studio):** {comment_text}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
