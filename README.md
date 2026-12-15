<div align="center">

<img src="assets/hero.jpg" alt="A terminal line '$ codex-image' dissolving into a risograph print of a mountain lake with a paper crane" width="100%">

# codex-image

**gpt-image-2 for your coding agent, on the ChatGPT plan you already pay for.**<br>
No API key, no per-image billing. One CLI plus one skill that teaches your agent to art-direct.

[![License: MIT](https://img.shields.io/badge/license-MIT-2B59FF)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-2B59FF)](pyproject.toml)
[![Zero dependencies](https://img.shields.io/badge/dependencies-0-FF5A1F)](codex_image.py)
[![Agent Skills](https://img.shields.io/badge/format-Agent%20Skills-FF5A1F)](https://agentskills.io)
[![Works with](https://img.shields.io/badge/works%20with-Claude%20Code%20·%20Cursor%20·%20opencode%20·%20Hermes%20·%20any%20shell-0E0E10)](#install)

[Quickstart](#quickstart) · [Gallery](#gallery) · [Install](#install) · [How it works](#how-it-works) · [The skill](#the-skill) · [CLI reference](#cli-reference) · [Troubleshooting](#troubleshooting) · [FAQ](#faq)

</div>

---

## Why

Codex has a great image tool built in, but only Codex can use it. `codex-image` makes the same backend route available to every other agent and to your shell.

- **Uses your subscription.** It signs in with the ChatGPT login the Codex CLI already saved in `~/.codex/auth.json`. You don't need an OpenAI API key or a billing account.
- **The skill teaches prompting.** gpt-image-2 does what the prompt says, so a vague prompt gets a generic image. The bundled skill gives your agent an art-direction workflow, a prompt structure, recipes for 13 use cases and a symptom → fix table. The agent writes the prompt; the CLI only delivers it.
- **The output is built for agents.** Each image prints one line: the path, the size, the time taken and a 512 px preview, so the agent can check its own work without loading a 2 MB PNG. Errors use clear exit codes, and a `--doctor` command finds setup problems before you spend quota.
- **One file with no dependencies.** It runs on the Python standard library only. ImageMagick is optional; it adds exact sizes, JPEG/WebP output and previews.

## Quickstart

```bash
# 1. Log in to Codex once with your ChatGPT account (skip if you already use Codex)
npm i -g @openai/codex && codex login

# 2. Install the CLI and the skill for every agent on this machine
bash <(curl -fsSL https://raw.githubusercontent.com/luchasarie/codex-image/main/install.sh)

# 3. Make something
codex-image "A paper crane folded from a blueprint, flat vector sticker, thick white outline" -o crane.png --transparent
```

Then ask your agent for an image in plain words, such as *"make a hero image for the pricing page"*. The skill takes it from there.

## Gallery

Every image here, including the banner, came from `codex-image` in one shot, with no retouching. The exact prompts are in [`examples/`](examples/), so you can run them yourself.

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="assets/gallery/editorial-photo.jpg" alt="Close-up of a ceramicist's clay-covered hands shaping a terracotta bowl on a wheel in window light">
      <p><b>Editorial photo</b><br><code>-a 4:5 &lt; examples/editorial-photo.txt</code><br><sub>Lens, aperture, light direction, film stock and real texture, all named.</sub></p>
    </td>
    <td width="50%" valign="top">
      <img src="assets/gallery/typography-poster.jpg" alt="Swiss-style poster reading WORDS IN PICTURES OUT with a cobalt circle and arrow">
      <p><b>Exact typography</b><br><code>-a 4:5 &lt; examples/typography-poster.txt</code><br><sub>Quoted strings, hex colors, "exactly this text and no other words".</sub></p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="assets/gallery/edit-before-after.jpg" alt="The pottery photo before and after an edit that relights it to blue hour with a warm lamp">
      <p><b>Edits with <code>-i</code>: before → after</b><br><code>-i photo.png &lt; examples/edit-blue-hour.txt</code><br><sub>One change (relight to blue hour). Hands, bowl, framing and props stay the same because the prompt lists them as things to keep.</sub></p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="assets/gallery/sticker-transparent.png" alt="Die-cut sticker of a smiling paper crane made of blueprint paper, on a transparent background">
      <p><b>Real transparency</b><br><code>-a 1:1 --transparent &lt; examples/sticker.txt</code><br><sub>Generated on a chroma key and keyed out locally to a true alpha channel.</sub></p>
    </td>
    <td width="50%" valign="top">
      <img src="assets/gallery/product-shot.jpg" alt="Sage green speckled stoneware mug with steam, on a travertine slab">
      <p><b>Product packshot</b><br><code>-a 1:1 &lt; examples/product-shot.txt</code><br><sub>Backdrop hex, key and rim light, contact shadow, macro lens.</sub></p>
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <img src="assets/gallery/website-mockup.jpg" alt="Landing page hero for a sailing school called Tidepool, headline 'Learn to sail in two weekends'">
      <p><b>UI reference for coding agents</b><br><code>-a 16:10 &lt; examples/website-mockup.txt</code><br><sub>Layout, type pairing, real copy and palette, for an agent to rebuild in code.</sub></p>
    </td>
  </tr>
</table>

## Install

**Requirements**

- A ChatGPT plan with Codex access. Image generation counts against that plan's limits.
- The [Codex CLI](https://github.com/openai/codex), logged in with **Sign in with ChatGPT** (`codex login`). Only `~/.codex/auth.json` is used; Codex doesn't need to be running.
- Python 3.9+
- *Optional:* ImageMagick, for `-s` exact sizes, `.jpg`/`.webp` output, previews and the transparency fallback. Plain PNG output works without it.
- macOS or Linux. Windows should work but is untested.

### One line: CLI + skill for every agent found

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/luchasarie/codex-image/main/install.sh)
```

The installer:

1. Installs the CLI with `uv tool`, falling back to `pipx`, then to a single file in `~/.local/bin`.
2. Copies the skill to each agent it finds:

   | Agent | Skill folder |
   |---|---|
   | Claude Code | `~/.claude/skills/codex-image/` |
   | Cursor | `~/.cursor/skills/codex-image/` |
   | opencode | `~/.config/opencode/skills/codex-image/` |
   | Hermes Agent | `~/.hermes/skills/codex-image/` |
   | Any Agent Skills host | `~/.agents/skills/codex-image/` |

3. Runs `codex-image --doctor` and tells you what's missing, if anything.

Flags: `--all` (install the skill for every agent above, found or not), `--cli-only`, `--skill-only`. Codex itself is skipped on purpose because it already has native image generation.

### Piece by piece

| What | Command |
|---|---|
| CLI with uv | `uv tool install git+https://github.com/luchasarie/codex-image` |
| CLI with pipx | `pipx install git+https://github.com/luchasarie/codex-image` |
| CLI as one file | `curl -fsSL https://raw.githubusercontent.com/luchasarie/codex-image/main/codex_image.py -o ~/.local/bin/codex-image && chmod +x ~/.local/bin/codex-image` |
| Skill, any agent ([skills CLI](https://github.com/vercel-labs/skills)) | `npx skills add luchasarie/codex-image` |
| Skill as a Claude Code plugin | `/plugin marketplace add luchasarie/codex-image`<br>`/plugin install codex-image@codex-image` |

The skill can't generate images by itself; the CLI has to be on your PATH. If the agent finds it missing, the skill tells it how to install it.

### Let your agent install it

Paste this into Claude Code, Cursor, opencode, Hermes or any agent with a shell:

```text
Install codex-image from https://github.com/luchasarie/codex-image:
run `bash <(curl -fsSL https://raw.githubusercontent.com/luchasarie/codex-image/main/install.sh)`,
then `codex-image --doctor`. If it says I'm not logged in, tell me to run `codex login`.
Then make a small test image and show it to me.
```

Restart the agent session afterwards so it loads the skill.

### Check your setup

```console
$ codex-image --doctor
codex-image 3.0.0
ok    login: ChatGPT token in ~/.codex/auth.json (plan: plus)
ok    ImageMagick: /usr/bin/magick
ok    tesseract: /usr/bin/tesseract
ok    endpoint: https://chatgpt.com/backend-api/codex reachable, auth accepted
ok    quota: Codex usage window: plan plus, 11% of 7d used, resets Tue 2026-12-22 14:03 (in 3d 4h)
ok    skill: ~/.claude/skills/codex-image: version 3.0.0
ready
```

The doctor doesn't generate anything and doesn't use any of your image quota.

## How it works

```mermaid
flowchart LR
    U(["You: make a hero image<br/>for the pricing page"]) --> A
    subgraph agent [Your agent + codex-image skill]
        A[Brief → art direction<br/>→ written prompt]
        L[Look at preview<br/>vs. brief]
    end
    A -->|codex-image PROMPT -o hero.png -a 16:9| C[codex-image CLI]
    C -->|token from<br/>~/.codex/auth.json| B[(Codex backend<br/>images/generations<br/>images/edits)]
    B -->|gpt-image-2 PNG| C
    C -->|crop · chroma key · convert<br/>path + 512px preview| L
    L -->|one targeted fix| A
    L -->|passes| D([Final image])
```

1. **The skill** turns the request into a brief (purpose, placement, aspect, exact text, things to include and avoid), picks a visual direction and writes a structured prompt.
2. **The CLI** reads your Codex login and refreshes the token if it has expired, the same way Codex does. It adds a line stating the aspect ratio, because the backend takes the shape from the prompt text, then calls `images/generations`, or `images/edits` when you pass `-i`.
3. **Post-processing happens locally**: an exact-size crop for `-s`, keying out the background for `--transparent`, format conversion and a small preview.
4. **The agent looks** at the preview, compares it with the brief, and either accepts it or makes one targeted fix, for up to three rounds.

## The skill

[`skills/codex-image/SKILL.md`](skills/codex-image/SKILL.md) makes your agent work like an art director. Its main ideas:

**Workflow:** brief → art direction → write the prompt → generate → look at the preview → iterate with one change per round → report the path and final prompt.

**Prompt structure** (the model weighs early content most):

| # | Part | Example |
|---|---|---|
| 1 | Artifact + intent | *Editorial hero photograph for a coffee subscription landing page* |
| 2 | Subject | *weathered hands, slip running between the fingers* |
| 3 | Setting | *small sunlit studio, dust in the air* |
| 4 | Composition | *eye level, subject left third, empty upper third for the headline* |
| 5 | Light + color | *late-afternoon window light from the left; palette #F3EFE6 #2B59FF* |
| 6 | Medium + style | *50 mm f/2, Kodak Portra 400* or *risograph, two inks* |
| 7 | Text | *"Learn to sail" in a display serif, top left; exactly this text* |
| 8 | Constraints | *no watermark, no extra text, no logos* |

[`references/prompt-craft.md`](skills/codex-image/references/prompt-craft.md) adds 13 recipes (photo, product, food, ad with copy, poster, website section, infographic, logo exploration, illustration, 3D icon, game asset, architecture, character consistency…), nine edit patterns, vocabulary for lenses, light, materials and illustration media, and a symptom → fix table for when results miss.

You can also use the skill without the CLI. It's good prompting guidance for any image model.

## CLI reference

```bash
codex-image "PROMPT" -o out/hero.png -a 16:9        # aspect ratio
codex-image "PROMPT" -o banner.png -s 1200x628      # exact pixels (cover-cropped locally)
codex-image "PROMPT" -o concept.png -n 3            # 3 parallel variants: concept-1.png …
codex-image "PROMPT" -o sticker.png --transparent   # real alpha via chroma key
codex-image "PROMPT" -i a.jpg -i b.png -o out.png   # edit / reference images
codex-image - -o x.png -a 4:5 < prompt.txt          # long prompt from stdin
codex-image --doctor                                # setup check, no image
```

| Flag | Meaning |
|---|---|
| `PROMPT` | The full prompt, sent exactly as written, or `-` to read it from stdin |
| `-o, --output` | Output path: `.png`, `.jpg` or `.webp`. Gets `-1`, `-2`… suffixes when `-n > 1` |
| `-a, --aspect` | `1:1` `4:5` `3:2` `16:9` `9:16` `21:9`…, or `square` `landscape` `portrait` `wide` `tall` |
| `-s, --size` | Exact final `WxH`. Sets the aspect, then resizes and crops locally |
| `-i, --image` | Input image: a path, URL or data URL. Repeat it for up to 16 images. Switches to the edits endpoint |
| `-n` | Independent variants, run in parallel (1–8) |
| `--transparent` | Generate on a flat chroma-key color and remove it (PNG/WebP) |
| `--key-color` | Chroma-key color for `--transparent` (default `#00ff00`; switches to `#ff00ff` on its own when the prompt has green-subject words and you didn't set it) |
| `--no-format-line` | Don't add the aspect-ratio line to the prompt |
| `--force` | Overwrite existing files (by default it refuses) |
| `--timeout` | Seconds per request (default 300) |
| `--doctor` | Check login, ImageMagick, tesseract, endpoint, quota and installed skills, then exit |
| `--usage` | Show the Codex usage window (live, free) and your local ledger: images today / 7 / 30 days, a 14-day sparkline, cached hits and an API-equivalent estimate |
| `--history [N]` | The last N (default 10) generations: id, date, status, seconds, path, start of the prompt |
| `--why FILE` | Show how a file was made: prompt, flags, date, request id and the parent chain. Reads the PNG chunk, falls back to the history |
| `--rerun FILE [--append TEXT] [-o OUT]` | Repeat the call that made FILE (a fresh sample), optionally with more prompt text. Writes `name-v2.png`, `-v3`… |
| `--dry-run` | Print the exact final prompt and the lint warnings. No network, no login read |
| `--json` | One JSON object per image (or error) on stdout: `path width height seconds preview request_id quota_pct cached warnings id`. Also works with `--usage`, `--doctor`, `--why`, `--history` |
| `--quiet` | Silence the heartbeat, lint and warnings on stderr (they stay in `--json`) |
| `--fresh` | Skip the dedupe cache and render a new sample |
| `--max-per-day N` | Refuse (exit 5) when N images were already made in the last 24 h |
| `--version` | Print the version |

**Output:** one line per image on stdout:

```text
/abs/path/hero.png  1914x822  27s  preview=~/.cache/codex-image/previews/hero-3c509005.jpg  quota=11%
```

`quota=` is the primary Codex usage window the backend reports with every response. That window may be shared with your Codex use; it is not an image count. A repeat of an identical call (same final prompt, inputs and settings, `-n 1`) is served from the dedupe cache and prints `cached` instead of the seconds, spending nothing.

**Exit codes:** `0` ok · `1` failure · `2` some `-n` variants failed · `3` auth · `4` usage limit (HTTP 429) · `5` local budget guard refused · `6` content-policy refusal. With `--json`, errors are `{"error": "E_QUOTA", "message": …, "hint": …, "exit_code": 4}` on stdout. Codes: `E_AUTH E_QUOTA E_BUDGET E_POLICY E_NETWORK E_TIMEOUT E_BAD_INPUT E_HTTP E_INTERNAL`.

**History:** every image is appended to `~/.cache/codex-image/history.jsonl`: id, prompt, final prompt, flags, input hashes, output hash, sizes, timing, request id, all `x-codex-*` quota headers, parent/depth for edit chains, status and error code. Each PNG also carries the same provenance in an `iTXt` chunk (`codex-image`) plus `Software` and `DigitalSourceType` text chunks; JPEG/WebP get a comment via ImageMagick.

**Prompt lint:** warnings on stderr as `codex-image: lint: …` for filler words, a shape that fights the aspect, quoted text over 8 words, prompts under 15 words and background wording with `--transparent`. Silence codes with `CODEX_IMAGE_LINT_IGNORE=filler,short` (codes: `filler shape quote short transparent-bg green`). Other warnings: `aspect drift: got 1.33, asked 1.78` when the returned shape is off by more than 8 %, and `edit drift` on the 3rd edit of an edit.

**Budget guard:** `--max-per-day N` / `CODEX_IMAGE_DAILY_CAP` count non-cached images in the last 24 h (`-n` counts n). `CODEX_IMAGE_MAX_QUOTA_PCT` refuses when the last known primary usage is at or above the value. Both refuse before sending, exit 5.

**Security:** the bearer token is only sent to `https://chatgpt.com` (and `http://127.0.0.1` / `localhost` for tests). Any other `CODEX_IMAGE_BASE_URL` is refused unless `CODEX_IMAGE_ALLOW_ANY_HOST=1`.

**Environment:**

| Variable | Default | Use |
|---|---|---|
| `CODEX_HOME` | `~/.codex` | Where `auth.json` lives |
| `CODEX_IMAGE_BASE_URL` | `https://chatgpt.com/backend-api/codex` | Override the endpoint (host allowlist applies) |
| `CODEX_IMAGE_ALLOW_ANY_HOST` | unset | `1` lets the token go to a non-chatgpt.com host |
| `CODEX_IMAGE_DAILY_CAP` | unset | Same as `--max-per-day` |
| `CODEX_IMAGE_MAX_QUOTA_PCT` | unset | Refuse when the last known usage is at or above this percent |
| `CODEX_IMAGE_API_PRICE` | `0.211` | USD per image for the "API-equivalent" estimate in `--usage` |
| `CODEX_IMAGE_LINT_IGNORE` | unset | Comma list of lint codes to silence |
| `XDG_CACHE_HOME` | `~/.cache` | History log and previews |

## What the backend does

None of this is documented. It was measured by sending real requests:

- **`size`, `quality` and `model` are ignored.** Every image is about 1.5 MP (for example 1254×1254, 1122×1402 or 1914×822), and OpenAI picks the quality and model version on the server.
- **The aspect ratio comes from the prompt text.** That's why `-a`/`-s` add a line like `Image format: 16:9 landscape (wider than tall) aspect ratio`. If you get the wrong shape, fix the prompt, not the size.
- **Speed:** about 20–30 s for a new image and longer for edits. `-n` variants run in parallel.
- **Limits:** HTTP 429 means you've hit your plan's image limit. The CLI says so and stops instead of retrying.
- **For 4K or print:** generate at the right aspect ratio, then upscale with a dedicated tool.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `auth.json not found` / exit 3 | Install the Codex CLI and run `codex login`, choosing **Sign in with ChatGPT** |
| `auth_mode=…` (API-key login) | You're logged in to Codex with an API key, but this route needs the ChatGPT login. Run `codex logout && codex login` |
| `token refresh failed` | The refresh token expired or was revoked. Run `codex login` again |
| `HTTP 429 … limit` | You've used your plan's image allowance for now. Wait for the window to reset |
| `HTTP 400` with a policy message | The prompt was refused by OpenAI's content policy. Rewrite it honestly; don't try to get around the policy |
| Wrong shape | Pass `-a` or `-s`, and make sure the prompt doesn't describe a different shape |
| `ImageMagick not found` | `brew install imagemagick` / `sudo apt install imagemagick`, or stick to `.png` without `-s` |
| Halo around a `--transparent` cutout | Pick a key color the subject doesn't contain (`--key-color '#ff00ff'`) and ask for crisp edges |
| Misspelled text in the image | Keep strings under about 8 words and quoted; spell difficult words letter by letter, or add the text in code |
| `codex-image: command not found` | Add `~/.local/bin` to your PATH, then open a new shell |

## FAQ

**Is this the OpenAI Images API?**
No. It calls the endpoint the Codex CLI uses for its built-in image tool, signed in with your ChatGPT account. You can't choose the model, size or quality (see [What the backend does](#what-the-backend-does)).

**Does it cost extra?**
No per-image charge. It uses your ChatGPT plan's Codex image allowance.

**Does it work in Codex?**
It would, but Codex already has native image generation, so the installer doesn't add the skill there.

**Can I use it in scripts or CI?**
Yes. It's a normal CLI with stable output lines and exit codes. It needs a machine with a valid `~/.codex/auth.json`.

**Is my login sent anywhere besides OpenAI?**
No. The token goes only to `chatgpt.com` (generation) and `auth.openai.com` (refresh). There's no telemetry. The source is [one readable file](codex_image.py).

**Why does it print a preview path?**
So agents can check results cheaply: a 512 px JPEG costs a fraction of the tokens of the full PNG.

## Update and uninstall

```bash
uv tool upgrade codex-image           # or: pipx upgrade codex-image
# or re-run the one-line installer to update the CLI and the skill together

uv tool uninstall codex-image         # or: pipx uninstall codex-image
rm -rf ~/.claude/skills/codex-image ~/.cursor/skills/codex-image \
       ~/.config/opencode/skills/codex-image ~/.hermes/skills/codex-image ~/.agents/skills/codex-image
```

## Contributing

Issues and PRs are welcome, especially new prompt recipes in `references/prompt-craft.md` (bring a before/after), backend behavior you've measured, and Windows testing.

## Disclaimer

This is an unofficial tool, not affiliated with or endorsed by OpenAI. It calls an undocumented endpoint with your own ChatGPT login, and that endpoint can change or break without notice. Usage counts against your plan's limits. Check that your use fits [OpenAI's terms](https://openai.com/policies/).

## License

[MIT](LICENSE). The art in this README was made with codex-image.
