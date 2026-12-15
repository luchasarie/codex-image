# App icon and favicon set

Use for an app icon, a site favicon or a PWA icon set from one generated glyph. For logo exploration first, see [logo-mark](logo-mark.md).

```bash
codex-image "PROMPT" -o brand/icon.png --preset app-icon --icon-set brand/icons/
```

`--preset app-icon` renders 1024x1024 and adds "one bold centered glyph, no text, full-bleed square, no rounded-corner mask". Platforms apply their own corner mask, so the artwork stays a full square. For a favicon-only glyph use `--preset favicon` (512x512, "simple bold silhouette that reads at 16 px, no text").

`--icon-set DIR` center-crops the final image to a square and writes `favicon.ico` (16/32/48), `favicon-16x16.png`, `favicon-32x32.png`, `apple-touch-icon.png` (180), `icon-192.png`, `icon-512.png` and `site.webmanifest`. It prints the `<link>` tags to paste into the page head.

## Prompt shape

```
App icon for [product], [what it does in 3 words]. One bold [symbol] glyph, centered, filling about 60 % of the square,
[flat / soft 3D / gradient] [color] on a solid [color] full-bleed background. Strong silhouette, 2–3 colors, no text,
no border, no drop shadow outside the glyph.
```

- One glyph and 2–3 colors. Detail disappears at 16 px.
- Keep the glyph inside the central 80 % so platform masks do not clip it.
- Judge the result small: `--inspect` shows detail, but also look at the 32 px file from the icon set. If the glyph turns to mush, simplify the prompt.
- Gradients and glow survive at 512 but not at 16. Prefer flat color for the favicon.
- Vector logos that must match existing SVGs belong in SVG, not here.
