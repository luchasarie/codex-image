# Social pack: one generation, several formats

Use when the user wants the same visual in an OG card, X card, Instagram post and story. One generation, then local center crops, so the sizes match and quota is spent once.

```bash
codex-image "PROMPT" -o campaign/hero.png -a 1:1 --export og,x-card,ig-post,story
```

`--export` takes WxH sizes and preset names. It writes `hero-og.png`, `hero-x-card.png`, `hero-ig-post.png`, `hero-story.png` next to the main file and prints one line per export. Add `--gravity north|south|east|west|center` to bias the crop (default `center`). The CLI also adds a prompt line asking for a centered subject with margin on every side.

Presets: `og` 1200x630, `x-card` 1200x675, `linkedin` 1200x627, `ig-post` 1080x1350, `ig-square` 1080x1080, `story` 1080x1920. List all with `codex-image --presets`.

## Prompt shape

```
[Artifact + idea]. Subject centered and compact, [setting], generous empty margin on every side and a calm
background so the image survives wide, square and tall crops. Palette [hex, hex]. [Text rules below.]
```

- Generate square (`-a 1:1`): a square keeps the most pixels for both wide and tall crops.
- Put the subject and any headline in the central 80 %. The wide crops cut the top and bottom, the tall crops cut the sides.
- Text inside the image must be short (one headline) and centered. For anything longer, set copy in code over the crop.
- Wide and tall crops from a square lose pixels. Check the printed sizes against the targets; if the story or the OG card matters most, generate that format on its own with `--preset story` or `--preset og`.

## Check

Read each export line's preview, and open the story and OG crops first: they are the most extreme. Look for a cut-off subject or clipped headline. Fix with a new generation that has more margin, not with a different gravity.
