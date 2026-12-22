# DocuStream Studio — Reference Architecture

This document records the permanent system architecture for automated YouTube long-form documentary production.

## 1. Control Plane (Web Studio + Express Backend)
- **Frontend (`src/`)**: Clean studio dashboard to manage:
  - Channel niche (default: `Business, Technology & Wealth Psychology`)
  - Daily video generation target (`1` to `3` videos per day)
  - Automatic daily scheduling toggle
  - 5-chapter / 25–30 scene documentary script review, inline narration edits, word-count pacing checks (25–35 words ≈ 8–11s per clip), pure JSON export matching the FFmpeg engine schema, and clickable YouTube chapter timestamp preview
  - Render pipeline runner, cloud workflow inspector, and job history
- **Shared Config (`config/channel_config.json`)**: Single source of truth written by the Express API (`PUT /api/config`) and read by the GitHub Actions workflow.
- **Backend (`server.ts`)**: Express server hosting:
  - `POST /api/scripts/generate` → Server-side `@google/genai` call using `gemini-2.5-flash` with the elite investigative documentary director prompt and strict JSON schema
  - `POST /api/pipeline/render` → Exports exact pure JSON schema (`toExportDocumentaryJson`) and spawns `pipeline/render_video.py` safely (argv array, no shell interpolation, confined output paths)
  - `GET /api/artifacts/*` → Streams live copies of the workflow YAML, Python scripts, and this architecture doc

## 2. Scripting Engine & Exact JSON Schema (`gemini-2.5-flash`)
- **Role**: Elite YouTube Documentary Director & Investigative Storyteller (Business, Technology & Wealth Psychology)
- **Anti-Flagging & Retention Rules**:
  1. Never open with generic intros; launch immediately into a dramatic turning point, paradox, or high-stakes mystery within 15 seconds.
  2. Conversational investigative narration (rhetorical questions, contrast, vivid storytelling).
  3. **5 distinct chapters**, **5 to 6 fast-paced scenes per chapter (25–30 scenes total)**, **25–35 words per scene** (roughly 8–11 seconds of speech).
  4. Exact **2-word concrete landscape** `visual_keyword` (e.g., `"server room"`, `"stock market"`, `"cargo ship"`, `"stressed businessman"`).
  5. Alternate `camera_motion` (`"zoom_in"` vs `"zoom_out"`) and `transition` (`"fade"`, `"dissolve"`, `"wipeleft"`, `"smoothup"`) across consecutive scenes.
  6. **Automatic deduplication**: Every generation call injects all previously published titles (`{past_titles_list}`) from the studio library / `data/published_titles.json` so no topic repeats or overlaps.
- **Exact Exported JSON Keys**:
```json
{
  "video_title": "Under 65 characters",
  "youtube_description": "2-sentence engaging summary",
  "tags": ["business documentary", "tech history", "finance explained", "how it happened"],
  "chapters": [
    {
      "chapter_number": 1,
      "chapter_title": "The Hook & The Turning Point",
      "scenes": [
        {
          "scene_number": 1,
          "narration": "25-35 spoken words...",
          "visual_keyword": "two words",
          "camera_motion": "zoom_in",
          "transition": "fade"
        }
      ]
    }
  ]
}
```

## 3. Python / FFmpeg Rendering Pipeline (`pipeline/`)
1. **Voiceover**: `edge-tts` synthesizes natural speech per scene; `ffprobe` measures exact audio duration.
2. **Footage**: Pexels Videos API fetches unique 16:9 HD landscape MP4 clips matched to each scene's 2-word `visual_keyword`.
3. **Motion**: FFmpeg scales clips to 1920×1080 @ 30fps and applies alternating `zoom_in` / `zoom_out` motion via `zoompan`.
4. **Assembly**: FFmpeg stitches clips using `xfade` video transitions (`fade`, `dissolve`, `wipeleft`, `smoothup`) + `acrossfade` audio transitions and mixes low-volume background music (`BGM_VOLUME`, default `0.08`) with trailing fade-out.
5. **Chapters**: Clickable YouTube chapter timestamps (`00:00 ...`) are computed mathematically from actual scene durations minus `xfade` overlaps and written to `description.txt` and `chapters.json`.
6. **Upload**: YouTube Data API v3 resumable upload sets `status.privacyStatus = "private"` and `selfDeclaredMadeForKids = false` so every automated documentary passes human quality checks before going public.

## 4. Cloud Scheduling (GitHub Actions)
- **Workflow**: `.github/workflows/daily-youtube-automation.yml`
- **Trigger**: Daily cron (`0 13 * * *`) plus manual `workflow_dispatch` with optional count override and `dry_run`.
- **Required Repository Secrets**: `GEMINI_API_KEY`, `PEXELS_API_KEY`, `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`.
