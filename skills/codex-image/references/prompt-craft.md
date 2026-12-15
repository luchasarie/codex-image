# Prompt craft for gpt-image-2

Recipes are starting shapes. Replace every bracket with specifics from the brief and drop lines that don't apply. More copy/paste specs, if Codex CLI is installed: `~/.codex/skills/.system/imagegen/references/sample-prompts.md` (Codex's own set).

## Recipes by use case

### Photoreal lifestyle / editorial
```
Documentary-style photograph for [use]. [Person: age, build, clothing with wear, expression, action with hands]
in [specific place, time of day, weather]. Shot on a [35mm/50mm] lens at eye level, [f/2] shallow depth of field,
natural [window/overcast/golden-hour] light from [direction]. Real texture: [skin pores, fabric creases, worn wood].
Candid, unposed moment; muted true-to-life color. No text, no watermark.
```

### Product packshot / e-commerce
```
Studio product photograph of [product: material, finish, color, size cues], [angle: three-quarter front / top-down / eye level],
on [seamless #F2EFEA backdrop / travertine slab / acrylic riser]. Key light [softbox upper left], [rim light] to separate edges,
soft contact shadow. Label text exactly as in Image 1, sharp and legible. Catalog-clean, color-accurate. No props, no extra text.
```
Lifestyle variant: place the product in use, product occupies [~40%] of frame, sharpest element in the image.

### Food
```
Overhead [or 45°] food photograph of [dish with ingredients visible: crumbs, sauce drips, steam], on [ceramic plate, linen, wood],
[side/back] light with soft shadows, [warm] tones, a few natural props implied by the dish only. Appetizing, real, slightly imperfect.
```

### Ad / social creative with copy
```
[Format: Instagram feed 4:5 / story 9:16] ad for [brand/product], audience [who], tone [playful/premium/urgent].
Visual: [one strong idea, e.g. the product as the hero object breaking out of its box].
Headline: "[≤6 words]" in [bold condensed sans], [color], top third, large.
Sub line: "[≤10 words]" smaller, below headline. CTA pill: "[2–3 words]" bottom center.
Palette: [#hex, #hex, #hex]. Clean margins (~6% each side). Exactly this text and no other words.
```
Keep logos out of generated pixels when brand accuracy matters; leave a clear area and composite the real logo in code.

### Poster / typography-led
```
[Style: Swiss International / risograph / 1970s psychedelic / Brutalist] poster. Main word "[TEXT]" set huge in
[typeface style], [layout: stacked, left-aligned, cropped off the edge]. Supporting graphic: [single motif].
[2–3 color] palette [hex]. Grid-based, generous whitespace, print grain.
```

### Website section / UI reference (for imagegen-frontend-web, image-to-code, ui-designer)
```
High-fidelity desktop website screenshot, [section name] of a landing page for [product] (audience [who]).
Layout: [columns, hero scale, where image sits, CTA placement]. Typography: [display serif headline + grotesk body], real readable copy:
headline "[…]", body "[…]", buttons "[…]". Palette [hex]. Imagery: [describe the photo/illustration inside the layout].
Flat screen capture, no browser chrome, no device frame, crisp pixel-aligned UI, realistic spacing.
```
One image per section (`-a 16:10`), shared style block across all sections. Mobile: `-a 9:19.5`, add "inside a subtle iPhone frame" only when asked.

### Infographic / explainer
```
Clean infographic for [audience] explaining [topic]. Layout: [title band, 3 numbered steps left→right, icons, arrows].
Title "[…]". Labels exactly: "[1 …]", "[2 …]", "[3 …]". Flat vector style, [palette], lots of whitespace, high contrast text.
```
Dense data or many labels: build in HTML/SVG instead and use the image only for illustration.

### Logo / mark exploration
```
Logo concept exploration for [name], [industry], personality [3 words]. A single [symbol idea] mark, [geometric/monoline/negative-space],
flat solid [color] on white, centered, strong silhouette that reads at 16 px. Wordmark "[Name]" in [style] beside it. No gradients, no mockup.
```
Treat results as direction: redraw the chosen one as SVG.

### Illustration / children's book / editorial illustration
```
[Medium: gouache / watercolor and ink / flat vector / linocut] illustration of [scene beat with clear action].
[Characters with consistent traits]. [Viewpoint]. Palette [..]. Texture [paper grain, visible brush strokes].
```

### 3D icon / sticker / mascot (pair with --transparent)
```
[Glossy clay / soft plastic / low-poly] 3D render of [object], [front / three-quarter] view, centered, whole object in frame
with margin, soft studio lighting, subtle ambient occlusion, [palette]. Single object, no base, no floor shadow.
```
Green object → `--key-color '#ff00ff'`. Fine hair/glass/smoke keys poorly; prefer solid silhouettes.

### Game asset / sprite / texture
```
[Pixel art 32×32 style / hand-painted] [asset] for a [genre] game, [orthographic side / top-down / isometric] view,
consistent [light from top-left], clean readable silhouette, [palette size]. Isolated, no scene.
```
Seamless texture: "seamless tileable [material] texture, flat even lighting, no perspective, no vignette".

### Architecture / interior
```
Architectural photograph of [space: style, materials, furniture], [two-point perspective, verticals corrected], [24mm],
[time + light: late afternoon sun raking through tall windows], lived-in details, magazine quality.
```

### Character / series consistency
First generate a character sheet ("front, side and back views of [character], neutral pose, plain background, same outfit"). Then pass the approved sheet as `-i` with "Image 1: character reference, keep face, hair, outfit and proportions identical" in every scene prompt, plus the verbatim shared style block.

## Edit patterns (`-i`)

| Goal | Prompt core |
|---|---|
| Object swap / recolor | "Image 1 is the edit target. Change only the [object] to [new]. Keep composition, light, shadows, background and all text identical." |
| Background replace | "Keep the subject pixel-identical, including edges and hair. Replace only the background with [scene]; match light direction and color temperature; add a natural contact shadow." |
| Relight / time of day | "Change only lighting to [golden hour from right / overcast / night with warm windows]. Keep geometry, framing, materials and identity unchanged." |
| Text localization | "Replace only the text: '[old]' → '[new]'. Keep typeface, size, color, position, alignment and everything else identical." |
| Identity-preserve (person in new scene, try-on) | "Image 1: the person, keep face, skin tone, hair, body shape exactly. Image 2: the garment, keep its cut, color, pattern exactly. Show the person wearing it in [setting], natural fit and folds." |
| Style transfer | "Redraw Image 1's scene in the style of Image 2 (palette, brushwork, texture only). Keep Image 1's composition and subjects; add nothing." |
| Compositing | "Place the [object] from Image 2 into Image 1 on [surface], matching scale, perspective, light direction and shadow softness. Keep Image 1 unchanged elsewhere." |
| Sketch → render | "Image 1 is a sketch. Render it as [photoreal / 3D product render] keeping exact layout, proportions and perspective; materials: [..]." |
| Reframe to new aspect | Regenerate with `-a NEW` and Image 1 as reference: "Same scene, subject and style as Image 1, recomposed for [9:16]; extend the environment naturally." |

Drift accumulates over chained edits: after 2–3 edits of an edit, go back to the best source and apply the combined change in one prompt.

## Vocabulary banks

- **Shot / angle**: extreme close-up, close-up, medium, cowboy, full body, wide establishing; eye level, low angle (heroic), high angle, overhead flat lay, Dutch tilt, over-the-shoulder, aerial.
- **Lens / camera**: 14–24 mm wide (space, drama), 35 mm (street, context), 50 mm (natural), 85–135 mm (portrait compression, creamy bokeh), 100 mm macro, tilt-shift (miniature), anamorphic (cinematic flares, 2.39:1). Film: Kodak Portra 400 (warm skin), Ektachrome (saturated), Tri-X (gritty B&W), CineStill 800T (night halation). Medium format, disposable flash, Polaroid.
- **Light**: soft window light, golden hour backlight, blue hour, overcast diffuse, hard noon sun, rim/edge light, Rembrandt, butterfly, split, practicals (lamps, neon), volumetric haze, dappled through leaves, on-camera flash.
- **Color**: monochrome + one accent, analogous warm, complementary teal/orange, muted pastel, high-key white, low-key dark, desaturated film, name hex codes for brand work.
- **Materials**: brushed aluminum, anodized, frosted glass, ribbed glass, matte ceramic, raw linen, boucle, travertine, terrazzo, walnut, cork, vellum, kraft paper, holographic foil.
- **Illustration media**: gouache, watercolor wash, ink linework, risograph (grain, misregistration), screenprint, linocut, woodcut, collage, flat vector, isometric, line art, charcoal, pastel, ukiyo-e, Art Deco, Bauhaus, Memphis, mid-century modern, Y2K.
- **3D looks**: clay render, soft plastic toy, glossy vinyl, low-poly, voxel, octane-style studio, claymation, paper craft, miniature diorama.

## Symptom → fix

| Symptom | Fix |
|---|---|
| Generic stock look | Replace adjectives with one concrete story detail + specific light + lens + texture; name a medium/era. |
| Wrong aspect / cramped subject | Use `-a`/`-s`; state placement and margin ("subject in left third, small in frame"). |
| Misspelled or extra text | Shorten the string, quote it, "exactly this text, no other words", spell hard words letter by letter, or remove text from the image and set it in code. |
| Accents dropped (ç, ã, é) | Spell the word letter by letter with the accented letter called out; or edit with `-i`: "fix only the word '[x]' to '[y]'". |
| Extra objects / clutter | Describe the empty space positively ("bare plaster wall, nothing else on the table"), then one short exclusion line. |
| Hands/faces off | Make hands do a specific simple action; reduce people count; closer framing; or edit only that region. |
| Plastic, over-smoothed skin | "documentary photo, natural skin texture, visible pores, no retouching, slight film grain". |
| Edit changed too much | Restate invariants explicitly and list what must not move; ask for one change per edit. |
| Product/logo inaccurate | Pass the real asset as `-i` and say "reproduce exactly from Image N"; composite the real logo afterwards if still off. |
| Transparent cutout has halo | Use a key color absent from the subject (`--key-color '#ff00ff'`), ask for "crisp hard edges", avoid wispy elements. |
| Set looks inconsistent | One verbatim style block in every prompt + first approved image as `-i` reference. |
