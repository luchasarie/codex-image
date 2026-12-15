# Examples

Every image in the main README was made with these exact prompt files, unedited. Run any of them yourself:

```bash
codex-image - -o hero.png      -a 21:9 < examples/hero-risograph.txt
codex-image - -o photo.png     -a 4:5  < examples/editorial-photo.txt
codex-image - -o photo-blue.png -i photo.png < examples/edit-blue-hour.txt
codex-image - -o sticker.png   -a 1:1 --transparent < examples/sticker.txt
codex-image - -o poster.png    -a 4:5  < examples/typography-poster.txt
codex-image - -o mug.png       -a 1:1  < examples/product-shot.txt
codex-image - -o site.png      -a 16:10 < examples/website-mockup.txt
```

The model samples fresh every run, so you'll get your own take on each one rather than a copy.

What they show:

| File | Technique |
|---|---|
| `editorial-photo.txt` | Photo realism: lens, aperture, light direction, film stock and real-world texture named outright |
| `edit-blue-hour.txt` | Editing with `-i`: one change, with every invariant restated |
| `sticker.txt` | `--transparent`: the CLI adds a chroma-key background and removes it locally |
| `typography-poster.txt` | Exact text: each string quoted, colors as hex, "exactly this text and no other words" |
| `product-shot.txt` | Catalog packshot: backdrop hex, key and rim light, contact shadow |
| `website-mockup.txt` | UI reference for coding agents: layout, type pairing, real copy, palette, "no browser chrome" |
| `hero-risograph.txt` | Wide banner: print medium named, a two-ink palette, left-to-right composition |
