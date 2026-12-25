# Local Commercial-Safe Instrumental Music Beds
Only place **monetization-safe** instrumental tracks here from:
- **CC0 / Public Domain**
- **CC-BY** (commercial-safe attribution)
- **YouTube Audio Library**

Do **NOT** add `CC BY-NC-SA` or other non-commercial tracks — the Shorts pipeline automatically blocks any `NC`/`ND` or unlisted track and logs verified entries in `output/credits.txt`.

Log each file in `../credits_manifest.json` under `"music"`, for example:
```json
"music": {
  "curious_pulse.mp3": {
    "title": "Curious Pulse",
    "author": "Artist Name",
    "license": "YouTube Audio Library",
    "mood": "science curious upbeat",
    "url": "https://www.youtube.com/audiolibrary"
  }
}
```
If no safe local track is listed, the renderer omits background music and masters clean voiceover + transition SFX only (no FFmpeg synth pulse).
