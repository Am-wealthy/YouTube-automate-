# Optional CC0/CC-BY Low-Poly 3D Models
Place optional local `.glb` / `.gltf` models here and register them in `manifest.json` plus any CC-BY attribution in `../credits_manifest.json` under `"models"`:
```json
{
  "models": [
    {
      "id": "planet.glb",
      "file": "planet.glb",
      "label": "Low-poly Earth globe",
      "keywords": ["earth", "planet", "world", "gravity"],
      "license": "CC0-1.0",
      "author": "Artist Name"
    }
  ]
}
```
If a non-human prop/diagram model is missing, the Shorts pipeline automatically builds and validates a deterministic low-poly `.glb` under `generated/` (cached by SHA-256 hash). If a human/character beat has no rigged template in `../rigs/` or WebGL is unavailable on a CPU-only runner, Shorts fall back cleanly to 2D layered SVG/CSS silhouette/motif scene templates.
