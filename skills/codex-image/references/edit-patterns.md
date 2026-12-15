# Edit patterns (`-i`)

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

Drift accumulates over chained edits: after 2–3 edits of an edit, go back to the best source and apply the combined change in one prompt. The CLI tracks the chain and warns `edit drift` on the 3rd edit of an edit.

To repeat a previous call with one more instruction, use `codex-image --rerun FILE --append "TEXT"` (see Provenance in [SKILL.md](../SKILL.md#provenance)).
