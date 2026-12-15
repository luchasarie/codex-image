---
name: codex-image
description: Generate or edit raster images (photos, illustrations, posters, banners, product shots, mockups, transparent stickers, design reference images) with gpt-image-2 on the user's ChatGPT/Codex subscription via the `codex-image` CLI (no API key). Use when the user asks to create, edit, restyle or vary an image, or when a task (a landing page, deck, mockup, social post or design reference) needs a bitmap.
---

# codex-image

**Setup check.** If `codex-image` isn't on PATH, install it: `uv tool install git+https://github.com/luchasarie/codex-image` (or `pipx install git+https://github.com/luchasarie/codex-image`). Run `codex-image --doctor` once per machine; it reports what's missing. It needs a Codex CLI login with ChatGPT (`codex login`), and ImageMagick for `-s`, JPEG/WebP output and previews.

You are the art director **and** the prompt writer. `codex-image` sends your prompt verbatim to gpt-image-2 (Codex backend `images/generations` / `images/edits`, OAuth from `~/.codex/auth.json`, no API key) and saves the result. Image quality is decided almost entirely by the prompt you write, so each one is a deliberate piece of craft, never a pasted user sentence.

```bash
codex-image "PROMPT" -o out/hero.png -a 16:9            # aspect: 1:1 4:5 3:2 16:9 9:16 21:9 …
codex-image "PROMPT" -o banner.png -s 1200x628          # exact pixels (cover-crop locally)
codex-image "PROMPT" -o concept.png -a 1:1 -n 3         # 3 parallel variants: concept-1.png …
codex-image "PROMPT" -o sticker.png --transparent       # chroma key → real alpha (green subject: --key-color '#ff00ff')
codex-image "PROMPT" -i photo.jpg -o photo-v2.png       # edit / reference images (paths, URLs; up to 16)
codex-image - -o x.png -a 4:5 < prompt.txt              # long prompt from stdin/heredoc
```

Each image prints `<path>  <WxH>  <secs>s  preview=<512px jpg>`. ~15–30 s per image; `-n` runs in parallel. Bash timeout 600000; `run_in_background` for big batches. Every call is logged with its final prompt in `~/.cache/codex-image/history.jsonl`.

**Backend facts** (measured, not in any doc): the API ignores `size` and `quality`. It renders ~1.5 MP and **takes the aspect ratio from the prompt text**. `-a`/`-s` prepend the format line for you; without them you get whatever shape the prompt implies. For 4K or print sizes, generate at the right aspect and upscale outside this tool.

## Workflow

1. **Brief.** Pin down: purpose and placement (where the image will live), audience, aspect, exact text, must-haves, must-avoids, and any input images with their role. Ask only when a missing answer would waste a generation (e.g. the exact headline copy); otherwise choose and state your choice.
2. **Art direction.** Decide the one idea the image communicates and the visual language that sells it: medium, era/genre references, palette, light, camera, composition. Pick a specific direction over a safe average; when the brief is open, `-n 3` with three *different* directions beats three runs of one.
3. **Write the prompt** with the anatomy below. Re-read it as the model would: every noun will appear, every vague word becomes the model's default.
4. **Generate**, then **look**: Read the `preview=` file (cheap) for every output, and the full image only for fine text or detail checks. Check against the brief: subject, composition, exact text spelling and accents, hands/faces, artifacts, exclusions.
5. **Iterate** with one targeted change per round (edit the output with `-i`, or regenerate with a corrected prompt). Done when every brief item passes on the preview, or after 3 rounds with the remaining gap reported.
6. **Report** each final path, what you checked, and the final prompt in a collapsed or short form.

## Prompt anatomy

Write natural, concrete prose or short labeled lines, in this order: the model weighs early content most.

1. **Artifact + intent**: what the image *is* and where it is used ("Editorial hero photograph for a coffee subscription landing page").
2. **Subject**: who/what, with specific physical detail: material, age, wear, pose, expression, what the hands are doing.
3. **Setting**: environment, time, weather, props that are implied by the story only.
4. **Composition**: shot size, camera height/angle, subject placement, negative space ("empty upper third for headline"), depth.
5. **Light + color**: light source, direction, quality, time of day; a palette named by real colors or hex.
6. **Medium + style**: photograph (lens, film stock, aperture), or the concrete medium (risograph, gouache, clay render, isometric vector), plus period or genre references. Name movements and techniques, not living artists.
7. **Text** (if any): each string in quotes, exact case, typeface style, size rank, color and position; "exactly this text, no other words".
8. **Constraints**: the few exclusions that matter ("no watermark, no extra text, no logos"), phrased once at the end.

Craft rules:
- **Concrete beats adjectives.** "Steam curling from a chipped enamel mug, 6 a.m. window light" beats "beautiful cozy morning". Cut "masterpiece, 8k, ultra-detailed, trending": they pull toward generic gloss.
- **Specify the camera for photos**: lens (24 mm wide / 50 mm natural / 85–135 mm portrait / macro), aperture/depth, angle, and real-world texture (pores, fabric lint, scuffs, dust) for realism. Say "photorealistic" or "documentary photo" outright.
- **Text renders well when it is short and isolated**: under ~8 words per block, quoted, one typeface per block. Portuguese accents: write them exactly ("Promoção", "Você") and list each tricky word letter by letter when it misrenders.
- **Edits are about invariants.** "Image 1 is the edit target. Change only X. Keep Y, Z and everything else identical: framing, light, colors, text." Restate the invariants on every iteration.
- **Multiple inputs get roles by index**: "Image 1: product to feature (keep label exact). Image 2: style reference for palette and grain only."
- **Brand/product fidelity**: pass the real product/logo as an `-i` reference instead of describing it; the model copies far better than it imagines.
- **Consistency across a set** (carousel, storyboard, character): write one shared *style block* and paste it verbatim into every prompt; pass the first approved image as `-i` reference for the rest.
- **Placement in a layout**: state where copy will go and keep that area calm; use `-s` with the slot's exact pixels.

Use-case recipes, vocabulary banks (lenses, light, materials, styles), the symptom → fix table for iterating, and edit patterns are in [`references/prompt-craft.md`](references/prompt-craft.md). Read it before writing the first prompt of a session, and again whenever a result misses twice.

## Boundaries

- Vector logos, icon sets that must match existing SVGs, charts and diagrams: build them in SVG/code. Generate a raster only as exploration for them.
- Content refused by OpenAI's policy returns an HTTP 400 with the reason: rewrite the request honestly or tell the user. Real people's likeness goes only from photos the user supplied for that purpose.
- Auth errors (exit 3): ask the user to run `codex login` and pick "Sign in with ChatGPT"; `codex-image --doctor` shows which part is failing. HTTP 429 means the subscription's image limit: report it and stop.
- Existing outputs are kept unless `--force`; for revisions write `name-v2.png`.
