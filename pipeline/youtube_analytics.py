#!/usr/bin/env python3
"""
YouTube Studio CTR / Retention analyzer & top-performer topic remake engine.

Supports two data sources cleanly:
  1. YouTube Analytics API v2 (`yt-analytics.readonly` scope via existing OAuth token)
  2. Manual YouTube Studio CSV export (`data/studio_export.csv` or `--import-csv <path>`)

Outputs ranked diagnostics & fresh iteration suggestions to `data/performance_metrics.json`,
which `short_topic_engine.py` reads (non-fatally) to iterate on winning themes without
ever duplicating past titles.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_METRICS_FILE = ROOT_DIR / "data" / "performance_metrics.json"
DEFAULT_STUDIO_CSV = ROOT_DIR / "data" / "studio_export.csv"

LOW_CTR_THRESHOLD_PCT = 4.5
LOW_RETENTION_LONG_PCT = 40.0
LOW_RETENTION_SHORT_PCT = 75.0


def _to_float(raw: Any, default: float = 0.0) -> float:
    if raw is None:
        return default
    s = str(raw).strip().replace(",", "").replace("%", "")
    if not s or s.lower() in ("—", "-", "n/a", "nan"):
        return default
    try:
        return float(s)
    except ValueError:
        return default


def _parse_duration_sec(raw: Any) -> float:
    s = str(raw or "").strip()
    if not s:
        return 0.0
    if ":" in s:
        parts = s.split(":")
        try:
            nums = [float(p) for p in parts]
        except ValueError:
            return 0.0
        if len(nums) == 3:
            return nums[0] * 3600 + nums[1] * 60 + nums[2]
        if len(nums) == 2:
            return nums[0] * 60 + nums[1]
    return _to_float(s, 0.0)


def _infer_video_type(title: str, duration_sec: float = 0.0) -> str:
    if "#shorts" in str(title or "").lower():
        return "short"
    if 0 < duration_sec <= 65.0:
        return "short"
    return "long"


def _infer_angle(title: str) -> str:
    low = str(title or "").lower()
    if any(k in low for k in ("red flag", "lies", "lying", "warning", "toxic", "dodge", "manipulat", "face down", "pause before")):
        return "Red Flags"
    if any(k in low for k in ("first date", "text", "call back", "cancel", "argument", "brought up", "ex ", "move on", "reply")):
        return "Specific Scenarios"
    return "Science of Attraction"


def evaluate_video_metrics(record: dict[str, Any]) -> dict[str, Any]:
    """Compute diagnostics, composite performance score, and concrete Studio action hints."""
    title = str(record.get("title") or "").strip()
    views = max(0.0, _to_float(record.get("views")))
    impressions = max(0.0, _to_float(record.get("impressions")))
    ctr = max(0.0, _to_float(record.get("ctrPct")))
    avg_dur = max(0.0, _parse_duration_sec(record.get("avgViewDurationSec")))
    ret_pct = max(0.0, _to_float(record.get("avgViewPercentage")))
    likes = max(0.0, _to_float(record.get("likes")))
    comments = max(0.0, _to_float(record.get("comments")))
    vtype = str(record.get("videoType") or _infer_video_type(title, avg_dur))
    angle = str(record.get("angle") or _infer_angle(title))

    low_ret_thresh = LOW_RETENTION_SHORT_PCT if vtype == "short" else LOW_RETENTION_LONG_PCT
    flags: list[str] = []
    actions: list[str] = []

    if impressions >= 100 and 0 < ctr < LOW_CTR_THRESHOLD_PCT:
        flags.append("LOW_CTR")
        actions.append("Test a higher-contrast thumbnail (2-3 bold words) and sharper curiosity title.")
    if views >= 50 and 0 < ret_pct < low_ret_thresh:
        flags.append("LOW_RETENTION")
        if vtype == "short":
            actions.append("Tighten the opening 3s hook, shorten beat pacing, and sharpen the closing loop.")
        else:
            actions.append("Inspect Studio retention graph for drop-offs; cut slow intros and add an earlier chapter hook.")
    if views >= 50 and comments == 0:
        flags.append("LOW_COMMENTS")
        actions.append("Pin a more polarized yes/no or personal-story question in the top comment.")

    # Composite ranking score emphasizing both reach and retention quality
    eng_bonus = 1.0 + min(0.5, (likes + comments * 2.5) / max(views, 1.0))
    ret_factor = max(0.25, min(1.5, (ret_pct / low_ret_thresh) if ret_pct > 0 else 0.7))
    ctr_factor = max(0.5, min(1.4, (ctr / LOW_CTR_THRESHOLD_PCT) if ctr > 0 else 0.85))
    score = round(views * ret_factor * ctr_factor * eng_bonus, 2)

    out = {
        "videoId": str(record.get("videoId") or ""),
        "title": title,
        "videoType": vtype,
        "angle": angle,
        "views": int(round(views)),
        "impressions": int(round(impressions)),
        "ctrPct": round(ctr, 2),
        "avgViewDurationSec": round(avg_dur, 1),
        "avgViewPercentage": round(ret_pct, 2),
        "likes": int(round(likes)),
        "comments": int(round(comments)),
        "performanceScore": score,
        "flags": flags,
        "actions": actions,
    }
    return out


def parse_studio_csv(csv_path: Path) -> list[dict[str, Any]]:
    """Parse a standard YouTube Studio export CSV (Analytics -> Content -> Export)."""
    if not csv_path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for raw in reader:
            if not raw:
                continue
            norm = {str(k or "").strip().lower(): v for k, v in raw.items()}
            title = str(norm.get("video title") or norm.get("title") or "").strip()
            vid_id = str(norm.get("content") or norm.get("video id") or "").strip()
            if not title or title.lower() == "total":
                continue
            if vid_id.lower() == "total":
                continue
            rows.append(evaluate_video_metrics({
                "videoId": vid_id,
                "title": title,
                "views": norm.get("views"),
                "impressions": norm.get("impressions"),
                "ctrPct": norm.get("impressions click-through rate (%)") or norm.get("ctr") or norm.get("ctr (%)"),
                "avgViewDurationSec": norm.get("average view duration"),
                "avgViewPercentage": norm.get("average percentage viewed (%)") or norm.get("avg percentage viewed"),
                "likes": norm.get("likes"),
                "comments": norm.get("comments added") or norm.get("comments"),
            }))
    return rows


def fetch_youtube_analytics_api(days: int = 28, max_results: int = 30) -> tuple[list[dict[str, Any]], str]:
    """Pull video CTR/retention stats via YouTube Analytics API v2 when OAuth scopes allow."""
    try:
        from googleapiclient.discovery import build
        SCRIPT_DIR = Path(__file__).resolve().parent
        if str(SCRIPT_DIR) not in sys.path:
            sys.path.insert(0, str(SCRIPT_DIR))
        from youtube_uploader import load_youtube_credentials

        creds = load_youtube_credentials()
        yt = build("youtube", "v3", credentials=creds)
        yta = build("youtubeAnalytics", "v2", credentials=creds)

        end_d = datetime.now(timezone.utc).date()
        start_d = end_d - timedelta(days=max(7, days))

        report = yta.reports().query(
            ids="channel==MINE",
            startDate=start_d.isoformat(),
            endDate=end_d.isoformat(),
            metrics="views,averageViewDuration,averageViewPercentage,likes,comments",
            dimensions="video",
            sort="-views",
            maxResults=max_results,
        ).execute() or {}

        raw_rows = report.get("rows") or []
        if not raw_rows:
            return [], "api_empty"

        vid_ids = [str(r[0]) for r in raw_rows if r]
        meta_by_id: dict[str, dict[str, Any]] = {}
        for i in range(0, len(vid_ids), 50):
            resp = yt.videos().list(part="snippet,contentDetails", id=",".join(vid_ids[i : i + 50])).execute() or {}
            for item in (resp.get("items") or []):
                meta_by_id[str(item.get("id") or "")] = item

        parsed: list[dict[str, Any]] = []
        for r in raw_rows:
            vid_id = str(r[0])
            meta = meta_by_id.get(vid_id) or {}
            sn = meta.get("snippet") or {}
            title = str(sn.get("title") or vid_id)
            parsed.append(evaluate_video_metrics({
                "videoId": vid_id,
                "title": title,
                "views": r[1] if len(r) > 1 else 0,
                "avgViewDurationSec": r[2] if len(r) > 2 else 0,
                "avgViewPercentage": r[3] if len(r) > 3 else 0,
                "likes": r[4] if len(r) > 4 else 0,
                "comments": r[5] if len(r) > 5 else 0,
            }))
        return parsed, "youtube_analytics_api"
    except Exception as exc:
        return [], f"api_unavailable: {str(exc)[:220]}"


_ANGLE_REMAKE_TEMPLATES: dict[str, tuple[str, ...]] = {
    "Red Flags": (
        "The quiet follow-up sign people miss after '{seed}'",
        "Part 2: What happens right after '{seed}' in real relationships",
        "How to tell if '{seed}' is a bad habit or a real warning sign",
    ),
    "Science of Attraction": (
        "The flip side of '{seed}': why calm people walk away fast",
        "What nobody admits about '{seed}' until months later",
        "Why '{seed}' feels stronger when you try to ignore it",
    ),
    "Specific Scenarios": (
        "Exactly what to say next when '{seed}' happens in front of you",
        "The mistake most people make the morning after '{seed}'",
        "What it actually means the second time '{seed}' happens",
    ),
}


_DANGLING_TAIL = frozenset({
    "the", "a", "an", "to", "of", "in", "on", "at", "for", "with", "from", "and", "or",
    "but", "when", "why", "how", "what", "who", "that", "this", "he", "she", "they", "you",
    "your", "her", "his", "their", "it", "is", "are", "was", "were",
})


def _short_seed_phrase(title: str) -> str:
    clean = re.sub(r"#\w+", "", str(title or "")).strip(" ?!.-—–")
    words = clean.split()
    if len(words) <= 9:
        picked = words
    else:
        picked = words[:8]
        while len(picked) > 3 and picked[-1].lower().strip("',.;:") in _DANGLING_TAIL:
            picked.pop()
    return " ".join(picked) if picked else clean


def suggest_remake_topics(
    videos: list[dict[str, Any]],
    used_topics: list[str] | None = None,
    max_items: int = 5,
) -> list[dict[str, str]]:
    """
    Generate fresh, non-duplicate iteration/remake topic concepts from top-performing videos.
    Never reuses an exact old title.
    """
    used_low = {re.sub(r"[^a-z0-9]+", " ", str(t or "").lower()).strip() for t in (used_topics or [])}
    ranked = sorted(videos, key=lambda v: float(v.get("performanceScore") or 0.0), reverse=True)
    out: list[dict[str, str]] = []
    seen_ideas: set[str] = set()

    for idx, vid in enumerate(ranked[: max_items * 2]):
        seed = _short_seed_phrase(str(vid.get("title") or ""))
        if not seed:
            continue
        angle = str(vid.get("angle") or _infer_angle(seed))
        templates = _ANGLE_REMAKE_TEMPLATES.get(angle, _ANGLE_REMAKE_TEMPLATES["Science of Attraction"])
        idea = templates[idx % len(templates)].format(seed=seed)
        idea_norm = re.sub(r"[^a-z0-9]+", " ", idea.lower()).strip()
        if idea_norm in used_low or idea_norm in seen_ideas:
            continue
        seen_ideas.add(idea_norm)
        out.append({
            "sourceVideoId": str(vid.get("videoId") or ""),
            "sourceTitle": str(vid.get("title") or ""),
            "angle": angle,
            "suggestedTopic": idea,
            "reason": f"Iterates on top performer ({vid.get('views', 0)} views, {vid.get('avgViewPercentage', 0)}% retention)",
        })
        if len(out) >= max_items:
            break
    return out


def analyze_youtube_performance(
    metrics_file: Path = DEFAULT_METRICS_FILE,
    csv_path: Path | None = None,
    days: int = 28,
    try_api: bool = True,
) -> dict[str, Any]:
    """Run performance analysis from API or Studio CSV and persist ranked JSON report."""
    videos: list[dict[str, Any]] = []
    source = "none"

    if csv_path is not None and csv_path.is_file():
        videos = parse_studio_csv(csv_path)
        source = f"csv:{csv_path.name}"
    elif try_api:
        videos, source = fetch_youtube_analytics_api(days=days)
        if not videos and DEFAULT_STUDIO_CSV.is_file():
            videos = parse_studio_csv(DEFAULT_STUDIO_CSV)
            source = f"csv:{DEFAULT_STUDIO_CSV.name}"
    elif DEFAULT_STUDIO_CSV.is_file():
        videos = parse_studio_csv(DEFAULT_STUDIO_CSV)
        source = f"csv:{DEFAULT_STUDIO_CSV.name}"

    ranked = sorted(videos, key=lambda v: float(v.get("performanceScore") or 0.0), reverse=True)
    top_performers = ranked[:5]
    low_ctr = [v for v in ranked if "LOW_CTR" in (v.get("flags") or [])]
    low_ret = [v for v in ranked if "LOW_RETENTION" in (v.get("flags") or [])]

    angle_totals: dict[str, dict[str, float]] = {}
    for v in ranked:
        ang = str(v.get("angle") or "Science of Attraction")
        bucket = angle_totals.setdefault(ang, {"count": 0.0, "scoreSum": 0.0, "views": 0.0})
        bucket["count"] += 1.0
        bucket["scoreSum"] += float(v.get("performanceScore") or 0.0)
        bucket["views"] += float(v.get("views") or 0.0)

    best_angles = sorted(
        (
            {
                "angle": ang,
                "videos": int(b["count"]),
                "totalViews": int(b["views"]),
                "avgScore": round(b["scoreSum"] / max(1.0, b["count"]), 2),
            }
            for ang, b in angle_totals.items()
        ),
        key=lambda x: x["avgScore"],
        reverse=True,
    )

    remake_suggestions = suggest_remake_topics(top_performers, used_topics=[v.get("title", "") for v in ranked])

    report = {
        "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": source,
        "windowDays": days,
        "videoCount": len(ranked),
        "thresholds": {
            "lowCtrPct": LOW_CTR_THRESHOLD_PCT,
            "lowRetentionLongPct": LOW_RETENTION_LONG_PCT,
            "lowRetentionShortPct": LOW_RETENTION_SHORT_PCT,
        },
        "bestAngles": best_angles,
        "topPerformers": top_performers,
        "needsAttention": {
            "lowCtrCount": len(low_ctr),
            "lowRetentionCount": len(low_ret),
            "lowCtrVideos": [v["title"] for v in low_ctr[:5]],
            "lowRetentionVideos": [v["title"] for v in low_ret[:5]],
        },
        "remakeSuggestions": remake_suggestions,
        "videos": ranked[:50],
    }

    metrics_file.parent.mkdir(parents=True, exist_ok=True)
    metrics_file.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def load_winning_theme_hints(metrics_file: Path = DEFAULT_METRICS_FILE, limit: int = 3) -> list[str]:
    """Return concise winning-topic hints from cached metrics (non-fatal if file missing)."""
    if not metrics_file.is_file():
        return []
    try:
        data = json.loads(metrics_file.read_text(encoding="utf-8"))
        hints: list[str] = []
        for item in (data.get("remakeSuggestions") or [])[:limit]:
            sug = str(item.get("suggestedTopic") or "").strip()
            if sug:
                hints.append(sug)
        return hints
    except Exception:
        return []


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze YouTube Studio CTR/retention metrics & suggest topic remakes.")
    parser.add_argument("--import-csv", default="", help="Path to exported YouTube Studio CSV file.")
    parser.add_argument("--metrics-file", default=str(DEFAULT_METRICS_FILE), help="Output JSON metrics file.")
    parser.add_argument("--days", type=int, default=28, help="Lookback window for YouTube Analytics API.")
    parser.add_argument("--no-api", action="store_true", help="Skip API query and read local CSV only.")
    parser.add_argument("--suggest-remakes", action="store_true", help="Print only remake/iteration topic ideas.")
    args = parser.parse_args()

    csv_p = Path(args.import_csv).resolve() if args.import_csv else None
    report = analyze_youtube_performance(
        metrics_file=Path(args.metrics_file),
        csv_path=csv_p,
        days=args.days,
        try_api=not args.no_api,
    )
    if args.suggest_remakes:
        print(json.dumps(report.get("remakeSuggestions") or [], indent=2, ensure_ascii=False))
    else:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
