# Local Character Rigs (`./assets/rigs/`)

Place optional CC0/CC-BY rigged human or character `.glb` / `.gltf` templates here (e.g., `astronaut.glb`, `scientist.glb`, `person.glb`).

- The Shorts pipeline checks `./assets/rigs/<model_id>.glb` for any human/character beat.
- Freeform procedural human anatomy generation is **disabled**.
- If no rigged file exists for a human/character beat, the renderer automatically falls back to a clean layered 2D silhouette/motif scene instead of failing.
