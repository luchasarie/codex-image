# Brand consistency: style lock and references

Use when several images must share one look (a site, a campaign, a product line). Two levers: a project style lock that every call picks up, and reference images that carry the look.

## `.codex-image.json`

Put the file at the project root. The CLI finds it by walking up from the current directory (it stops at `$HOME` or the filesystem root).

```json
{
  "style": "Flat editorial illustration, soft grain, generous negative space, no gradients.",
  "palette": ["#14213d", "#fca311", "#e5e5e5"],
  "references": ["brand/style-ref-1.png"],
  "output_dir": "public/img",
  "defaults": { "aspect": "16:9", "preset": "og" }
}
```

- `style` is appended to every prompt.
- `palette` is appended as `Palette: …`.
- `references` are added as `-i` inputs with the role line "Image N: brand style reference — palette, texture and mood only, not content". Pick references that show the look, not a subject you do not want repeated.
- `output_dir` is the base for relative `-o` paths.
- `defaults` fill in flags you did not pass (`aspect`, `preset`).

See what the lock does before spending a generation:

```bash
codex-image "PROMPT" -o hero.png --dry-run
```

`--dry-run` prints the exact final prompt (style, palette and reference role lines included) and the lint warnings. Use `--no-style` for a one-off image that should ignore the lock.

## Workflow

1. Generate two or three style candidates for the brand without a lock (`-n 3`, three different directions).
2. Pick one. Save it as the reference and write its look into `style` and `palette`.
3. Run each new image with `--dry-run` once, check the prompt reads right, then generate.
4. Keep the subject description in the prompt and the look in the lock. A prompt that restates the style fights the lock.
5. Check a new image against the reference on the preview. If drift creeps in, tighten `style` with the specific trait that drifted.

For a character or product that must look the same across scenes, also pass the approved image as `-i` with a role line; see [character-consistency](character-consistency.md).
