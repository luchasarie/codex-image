# Troubleshooting: symptom → fix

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
| Transparent cutout has halo (`halo:` warning) | Use a key color absent from the subject (`--key-color '#ff00ff'`), ask for "crisp hard edges", avoid wispy elements. |
| Set looks inconsistent | One verbatim style block in every prompt + first approved image as `-i` reference. |

## CLI warnings and errors

| Message | Fix |
|---|---|
| `lint: …` (filler words, shape conflict, long quoted string, short prompt, transparent with background wording) | Fix the prompt, then re-run with `--dry-run` to confirm the lint is clean. Silence a known false positive with env `CODEX_IMAGE_LINT_IGNORE=code,code`. |
| `aspect drift: got 1.33, asked 1.78` | The model ignored the shape. Restate it in words ("wide 16:9 landscape banner"), drop conflicting words (portrait, tall), or let `-s`/`--preset` cover-crop. |
| `halo: N% key-coloured edge pixels` | Re-run with `--key-color '#ff00ff'` (or another color absent from the subject). |
| `edit drift: 3rd edit of an edit` | Go back to the best source image and apply all changes in one prompt. |
| `text=MISSING "…" (ocr: "…")` | Shorten the string, spell it letter by letter, or edit only that word with `-i`. Check with `--inspect` before trusting OCR on stylized type. |
| `text=unverified (tesseract not installed)` | Read the text yourself with `--inspect`, or install `tesseract`. |
| Exit 3 / `E_AUTH` | Ask the user to run `codex login` (Sign in with ChatGPT); `codex-image --doctor` shows which part fails. |
| Exit 4 / `E_QUOTA` | Usage limit. Report the reset time from the message and stop. |
| Exit 5 / `E_BUDGET` | Local budget guard (`--max-per-day`, `CODEX_IMAGE_DAILY_CAP`, `CODEX_IMAGE_MAX_QUOTA_PCT`) refused. Report; the user decides whether to raise it. |
| Exit 6 / `E_POLICY` | Content-policy refusal. Rewrite the request honestly or tell the user. |
| `E_NETWORK`, `E_TIMEOUT`, `E_HTTP` | The CLI already retried once where that is safe (500/503, connect failures); a reset or 502/504 may still have been billed, so check `--usage` before retrying by hand. With `-n`, exit 2 means only some variants failed. If it repeats, run `--doctor`. |
| `raw image saved: PATH` | The image was generated but post-processing failed; the raw PNG is at PATH. Convert it yourself or fix the cause (install ImageMagick) and rerun. |
| `… exist, skipped` / `exists (use --force)` | Exports, web files and icon sets never overwrite without `--force`. |
| Usage error (bad flag) | Exits 1 with `E_BAD_INPUT`, not 2; exit 2 only means some `-n` variants failed. |
