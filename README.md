# Automated YouTube Pipeline

Dual-format automated YouTube pipeline supporting both **16:9 long-form documentaries** (`format == "long"`) and **9:16 animated explainer Shorts** (`format == "short"`) with **$0** paid video/animation APIs.

## One-Tap Google Colab T4 GPU Renderer (Shorts)

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/boboike/YouTube-automate-/blob/main/render_colab.ipynb)

Direct launch link:
`https://colab.research.google.com/github/boboike/YouTube-automate-/blob/main/render_colab.ipynb`

*(Replace `boboike` with your exact GitHub username if your fork/repository lives under a different account.)*

### Quick Setup in Colab
1. Open the link above and select **Runtime → Change runtime type → T4 GPU**.
2. Add your secrets under **🔑 Secrets** (never commit keys):
   - `GEMINI_API_KEY` *(required for script generation)*
   - `YOUTUBE_TOKEN_JSON` *(optional — only required when `upload_to_youtube = True`)*
3. Run Cells **1 → 5** with `test_render = True` and `upload_to_youtube = False` first to preview the first 3 beats inline.
4. Once the matte editorial preview looks right, set `test_render = False` (and optionally `upload_to_youtube = True`).

## GitHub Actions (Unattended Long-Form & Shorts)
Existing GitHub Actions workflows (`.github/workflows/daily_video.yml` and `.github/workflows/daily-youtube-automation.yml`) remain fully intact:
- `format: long` — 16:9 (`1920x1080`, `30fps`, `yuv420p`) documentary pipeline with Pexels → Pixabay → Wikimedia Commons fallback and FFmpeg assembly.
- `format: short` — 9:16 (`1080x1920`, `30fps`, `yuv420p`) local Remotion + Three.js explainer pipeline with `test_render` (first 3 beats) and `dry_run` gates.

## Local Audio & 3D Assets
- `./assets/music/` — Place **CC0 / Public Domain / CC BY 4.0 / YouTube Audio Library** tracks ONLY and log licenses in `./assets/credits_manifest.json` (`CC BY-NC-SA` and `ND` tracks are blocked automatically; if empty, Shorts render clean voiceover + transition SFX with no FFmpeg synth pulse).
- `./assets/models/` — Optional pre-made `.glb` / `.gltf` props (or `.blend` hero scenes for Colab Blender EEVEE GPU rendering).
- `./assets/rigs/` — Optional rigged character `.glb` / `.gltf` templates (falls back cleanly to a layered 2D silhouette/motif scene when missing).
- `./output/credits.txt` — Auto-generated attributions for every render.
