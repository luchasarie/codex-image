# Social pack: one generation, several formats

Use when the user wants the same visual in an OG card, X card, Instagram post and story. One generation, then local center crops, so the sizes match and quota is spent once.

```bash
codex-image "PROMPT" -o campaign/hero.png -a 1:1 --export og,x-card,ig-post,story
```

`--export` takes WxH sizes and preset names. Each crop is named `<stem>-<WxH><suffix>` (so `hero-1200x630.png`, `hero-1200x675.png`, `hero-1080x1350.png`, `hero-1080x1920.png`) next to the main file, and the CLI prints one line per export: `<path>  <WxH>  export=<name>`. Crops are cut from the generation before any `-s` resize, so a wide `-s` does not shrink the pool of pixels. Add `--gravity north|south|east|west|center` to bias the crop (default `center`). The CLI also adds a prompt line asking for a centered subject with margin on every side.

Presets: `og` 1200x630, `x-card` 1200x675, `linkedin` 1200x627, `ig-post` 1080x1350, `ig-square` 1080x1080, `story` 1080x1920. List all with `codex-image --presets`.

## Prompt shape

```
[Artifact + idea]. Subject centered and compact, [setting], generous empty margin on every side and a calm
background so the image survives wide, square and tall crops. Palette [hex, hex]. [Text rules below.]
```

- Generate at a middle aspect, `-a 1:1` or `-a 4:5`, never at an extreme. A wide generation (for example a 1.9:1 `--preset og`) cropped to 9:16 keeps only a centre strip about a third of its width, cuts the subject or headline, and upscales roughly 2x. A square keeps the most pixels for both wide and tall crops.
- Put the subject and any headline in the central 80 %. The wide crops cut the top and bottom, the tall crops cut the sides.
- Text inside the image must be short (one headline) and centered. For anything longer, set copy in code over the crop.
- Wide and tall crops from a square lose pixels. Check the printed sizes against the targets; if the story or the OG card matters most, generate that format on its own with `--preset story` or `--preset og`.

## Check

Read each export line's preview, and open the story and OG crops first: they are the most extreme. Look for a cut-off subject or clipped headline. Fix with a new generation that has more margin, not with a different gravity.
