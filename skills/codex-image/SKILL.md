---
name: codex-image
description: Generate or edit raster images (photos, illustrations, posters, banners, product shots, mockups, transparent stickers, app icons, social cards, design reference images) with gpt-image-2 on the user's ChatGPT/Codex subscription via the `codex-image` CLI (no API key). Use when the user asks to create, edit, restyle or vary an image, or when a task (a landing page, deck, mockup, social post, favicon set or design reference) needs a bitmap.
metadata:
  version: "3.0.0"
---

# codex-image

**Setup check.** If `codex-image` isn't on PATH, install it: `uv tool install git+https://github.com/luchasarie/codex-image` (or `pipx install git+https://github.com/luchasarie/codex-image`). Run `codex-image --doctor` once per machine; it reports what's missing. It needs a Codex CLI login with ChatGPT (`codex login`), and ImageMagick for `-s`, JPEG/WebP output, previews, contact sheets, exports and `--inspect`. `tesseract` is optional (`--expect-text`).

You are the art director **and** the prompt writer. `codex-image` sends your prompt verbatim to gpt-image-2 (Codex backend `images/generations` / `images/edits`, OAuth from `~/.codex/auth.json`, no API key) and saves the result. Image quality is decided almost entirely by the prompt you write, so each one is a deliberate piece of craft, never a pasted user sentence.

```bash
codex-image "PROMPT" -o out/hero.png -a 16:9            # aspect: 1:1 4:5 3:2 16:9 9:16 21:9 …
codex-image "PROMPT" -o banner.png -s 1200x628          # exact pixels (cover-crop locally)
codex-image "PROMPT" -o og.png --preset og              # named size: og, x-card, ig-post, story, app-icon … (--presets lists all)
codex-image "PROMPT" -o concept.png -a 1:1 -n 3         # 3 parallel variants: concept-1.png … plus a contact sheet
codex-image "PROMPT" -o sticker.png --transparent       # chroma key → real alpha (green subject: --key-color '#ff00ff')
codex-image "PROMPT" -i photo.jpg -o photo-v2.png       # edit / reference images (paths, URLs; up to 16)
codex-image - -o x.png -a 4:5 < prompt.txt              # long prompt from stdin/heredoc
codex-image "PROMPT" -o x.png -a 16:9 --dry-run         # print the final prompt and lint warnings, no network, no quota
```

Each image prints `<path>  <WxH>  <secs>s  preview=<512px jpg>`, plus `quota=NN%` when the backend reports it. ~15–30 s per image; `-n` runs in parallel, and a heartbeat line on stderr marks a long wait (`--quiet` silences it). Bash timeout 600000; `run_in_background` for big batches. Add `--json` when you parse the output: one JSON object per image on stdout, errors as `{"error": CODE, "message", "hint"}` on the same stream. Every call is logged with its final prompt in `~/.cache/codex-image/history.jsonl`.

**Backend facts** (measured, not in any doc): the API ignores `size` and `quality`. It renders ~1.5 MP and **takes the aspect ratio from the prompt text**. `-a`/`-s`/`--preset` prepend the format line for you; without them you get whatever shape the prompt implies. For 4K or print sizes, generate at the right aspect and upscale outside this tool.

## Routing: what to read

Load only the file the task needs. Paths are relative to this skill.

| Task | Read |
|---|---|
| Photo of a person, place or moment | [recipes/photoreal-lifestyle.md](references/recipes/photoreal-lifestyle.md) |
| Product shot, e-commerce | [recipes/product-packshot.md](references/recipes/product-packshot.md) |
| Food photo | [recipes/food.md](references/recipes/food.md) |
| Ad or social creative with copy | [recipes/ad-social-creative.md](references/recipes/ad-social-creative.md) |
| One visual in several social formats (OG, X, IG, story) | [recipes/social-pack.md](references/recipes/social-pack.md) |
| Poster, typography-led layout | [recipes/poster-typography.md](references/recipes/poster-typography.md) |
| Website section or UI reference | [recipes/website-ui-reference.md](references/recipes/website-ui-reference.md) |
| Infographic, explainer | [recipes/infographic.md](references/recipes/infographic.md) |
| Logo or mark exploration | [recipes/logo-mark.md](references/recipes/logo-mark.md) |
| App icon, favicon, PWA icon set | [recipes/app-icon.md](references/recipes/app-icon.md) |
| Illustration, children's book, editorial art | [recipes/illustration.md](references/recipes/illustration.md) |
| 3D icon, sticker, mascot, transparent cutout | [recipes/sticker-3d-icon.md](references/recipes/sticker-3d-icon.md) |
| Game asset, sprite, seamless texture | [recipes/game-asset.md](references/recipes/game-asset.md) |
| Architecture, interior | [recipes/architecture-interior.md](references/recipes/architecture-interior.md) |
| Same character across scenes | [recipes/character-consistency.md](references/recipes/character-consistency.md) |
| Same look across a site, campaign or product line | [recipes/brand-consistency.md](references/recipes/brand-consistency.md) |
| Edit, retouch, relight, swap, composite, restyle an existing image | [edit-patterns.md](references/edit-patterns.md) |
| Need words for shot, lens, light, color, material, medium | [vocabulary.md](references/vocabulary.md) |
| A result missed, or the CLI printed a warning or non-zero exit | [troubleshooting.md](references/troubleshooting.md) |

Read the matching recipe before writing the first prompt of a session, and [troubleshooting.md](references/troubleshooting.md) whenever a result misses twice. [references/prompt-craft.md](references/prompt-craft.md) is a plain index of all of these.

## Workflow

1. **Brief.** Pin down: purpose and placement (where the image will live), audience, aspect, exact text, must-haves, must-avoids, and any input images with their role. Ask only when a missing answer would waste a generation (e.g. the exact headline copy); otherwise choose and state your choice.
2. **Art direction.** Decide the one idea the image communicates and the visual language that sells it: medium, era/genre references, palette, light, camera, composition. Pick a specific direction over a safe average; when the brief is open, `-n 3` with three *different* directions beats three runs of one.
3. **Write the prompt** with the anatomy below. Re-read it as the model would: every noun will appear, every vague word becomes the model's default. Run `--dry-run` when a style lock or preset is in play, and clear the lint warnings it prints.
4. **Generate**, then **look**: Read the `preview=` file (cheap) for every output (the `sheet` file for `-n`), and the full image only for fine text or detail checks. See Checking results. Check against the brief: subject, composition, exact text spelling and accents, hands/faces, artifacts, exclusions.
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
- **Concrete beats adjectives.** "Steam curling from a chipped enamel mug, 6 a.m. window light" beats "beautiful cozy morning". Cut "masterpiece, 8k, ultra-detailed, trending": they pull toward generic gloss (the CLI lints them).
- **Specify the camera for photos**: lens (24 mm wide / 50 mm natural / 85–135 mm portrait / macro), aperture/depth, angle, and real-world texture (pores, fabric lint, scuffs, dust) for realism. Say "photorealistic" or "documentary photo" outright.
- **Text renders well when it is short and isolated**: under ~8 words per block, quoted, one typeface per block. Portuguese accents: write them exactly ("Promoção", "Você") and list each tricky word letter by letter when it misrenders.
- **Edits are about invariants.** "Image 1 is the edit target. Change only X. Keep Y, Z and everything else identical: framing, light, colors, text." Restate the invariants on every iteration. Patterns: [edit-patterns.md](references/edit-patterns.md).
- **Multiple inputs get roles by index**: "Image 1: product to feature (keep label exact). Image 2: style reference for palette and grain only."
- **Brand/product fidelity**: pass the real product/logo as an `-i` reference instead of describing it; the model copies far better than it imagines.
- **Consistency across a set** (carousel, storyboard, character): write one shared *style block* and paste it verbatim into every prompt; pass the first approved image as `-i` reference for the rest. For a whole project, use the style lock below.
- **Placement in a layout**: state where copy will go and keep that area calm; use `-s` or `--preset` with the slot's exact pixels.

## Quota etiquette

Every generation spends the user's Codex usage window, which Codex itself may share.

- Run `codex-image --usage` before a batch or a long session. It spends no image. It shows the plan, window used %, reset time and a local ledger.
- Fix small problems with an `-i` edit, not a full regeneration. Use `-n 3` only for open briefs where the direction is unknown.
- The dedupe cache makes re-running the same command free (single images only; the line says `cached`). Use `--fresh` when you want a new sample of the same prompt.
- Preview cost before sending with `--dry-run`. Cap a session with `--max-per-day N` (or env `CODEX_IMAGE_DAILY_CAP`); env `CODEX_IMAGE_MAX_QUOTA_PCT` refuses when the last known used % is at or above it.
- On exit 4 (usage limit) or 5 (budget guard), stop, report the reset time or the guard that fired, and let the user decide. Retrying burns nothing but achieves nothing.

## Asset pipeline

Generate once, then derive sizes locally (ImageMagick):

- **Presets**: `--preset NAME` sets the exact size and a safe-area line. `codex-image --presets` lists them (og, x-card, linkedin, github-social, ig-post, ig-square, story, yt-thumb, slide, app-icon, favicon, a4-portrait). `--preset` conflicts with `-s` and `-a`.
- **One generation, many sizes**: `--export og,x-card,1080x1080 [--gravity north|south|east|west|center]` center-crops extra files named `<stem>-<WxH><suffix>` and prints a line for each. The CLI asks for a centered subject with margin so crops survive. Recipe: [social-pack.md](references/recipes/social-pack.md).
- **Web**: `--web --alt "TEXT"` writes WebP at 480/960/1600 (never above the source width), AVIF when supported, prints a `<picture>` snippet with srcset, width/height, lazy loading and alt text, and saves it to `<stem>.html` next to the output (an existing file is kept unless `--force`). Always pass `--alt`; the CLI warns without it.
- **Icons**: `--icon-set DIR` writes favicon.ico, PNG sizes, apple-touch-icon, 192/512 icons and `site.webmanifest`, and prints the `<link>` tags. Recipe: [app-icon.md](references/recipes/app-icon.md).

## Checking results

- **Contact sheet.** With `-n`, the final line is `sheet  <path>`: a labeled montage of all variants. Read it first and pick by number; open full previews only for the finalists.
- **Small text and detail.** `codex-image --inspect FILE --region center` (regions: top-left, top, top-right, left, center, right, bottom-left, bottom, bottom-right, or `x,y,w,h` pixels) writes a full-resolution crop and prints its path. Read that crop instead of the whole image.
- **Exact text.** Add `--expect-text "Promoção" --expect-text "Compre agora"` (repeatable). With tesseract installed, the line ends `text=ok` or `text=MISSING "…" (ocr: "…")`. It is a warning only; confirm on `--inspect` before an edit.
- **Warnings** print on stderr and in `--json` `warnings`:
  - `aspect drift: got X, asked Y`: the shape is off by more than 8 %. Restate the shape in words, remove conflicting words, or use `-s` / `--preset` to cover-crop.
  - `halo: …`: key-colour fringe on a `--transparent` cutout. Re-run with `--key-color '#ff00ff'`.
  - `edit drift: 3rd edit of an edit`: go back to the best source and apply the combined change in one prompt.
  - `lint: …`: a prompt problem (filler words, shape conflict, long quoted string, short prompt). Fix and `--dry-run`.
  More in [troubleshooting.md](references/troubleshooting.md).

## Provenance

- `codex-image --why FILE`: the prompt, flags, date, request id and parent chain behind an output (read from the PNG's embedded record, else from history).
- `codex-image --rerun FILE --append "TEXT" [-o OUT]`: repeat that call with one more instruction. The output defaults to `name-v2.png`, then `-v3`.
- `codex-image --history [N]`: the last N records (default 10). `--gallery [OUT.html]` builds a searchable HTML page of them.
- `--mcp` runs the CLI as an MCP stdio server (tools `generate_image`, `image_usage`, `why_image`) for hosts that prefer tools over a shell. Over MCP, `output` and local `images` must be inside the server's working directory and image URLs must be public https.

Every output PNG carries an AI-provenance record. Keep it: do not strip metadata from delivered images unless the user asks.

## Project style lock

A `.codex-image.json` in the project (found by walking up from the working directory) appends a shared `style` block and `palette` to every prompt, adds `references` as style inputs, and sets `output_dir` and `defaults`. Use it for brand consistency across many calls. `--dry-run` shows the prompt the lock produces; `--no-style` skips it for one call. `references` and `output_dir` must stay inside the folder holding the file (absolute paths, `..` and URLs are refused unless env `CODEX_IMAGE_STYLE_TRUST=1`). Schema and workflow: [brand-consistency.md](references/recipes/brand-consistency.md).

## Delegation

Image work fills a context fast: each preview is an image. When the host has subagents, hand multi-round work (more than one iteration, an `-n` batch, or an asset pipeline) to a subagent. Give it the brief, the output path, the aspect or preset, and this skill. Ask it to return only the final paths, the final prompt, what it checked and any open gap. Keep the previews out of the main context.

## Exit codes

| Code | Meaning | Do |
|---|---|---|
| 0 | ok | Check the result. |
| 1 | failure, including usage errors (bad flags) | Read the message and hint; `--doctor` if auth or network. |
| 2 | some `-n` variants failed | Use the ones that landed; regenerate only if needed. |
| 3 | auth | Ask the user to run `codex login` and pick "Sign in with ChatGPT". |
| 4 | usage limit (HTTP 429) | Report the reset time and stop. |
| 5 | local budget guard refused | Report which guard; the user decides. |
| 6 | content-policy refusal (HTTP 400) | Rewrite the request honestly or tell the user. |

With `--json`, errors carry `E_AUTH`, `E_QUOTA`, `E_BUDGET`, `E_POLICY`, `E_NETWORK`, `E_TIMEOUT`, `E_BAD_INPUT`, `E_HTTP` or `E_INTERNAL` plus a one-line `hint`.

## Boundaries

- Vector logos, icon sets that must match existing SVGs, charts and diagrams: build them in SVG/code. Generate a raster only as exploration for them.
- Real people's likeness goes only from photos the user supplied for that purpose.
- Existing outputs are kept unless `--force`; for revisions write `name-v2.png` (or use `--rerun`).
