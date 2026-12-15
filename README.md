<div align="center">

<img src="assets/hero.jpg" alt="A terminal line '$ codex-image' dissolving into a risograph print of a mountain lake with a paper crane" width="100%">

# codex-image

**gpt-image-2 for your coding agent, on the ChatGPT plan you already pay for.**<br>
No API key, no per-image billing. A CLI, a skill and an MCP server that know your quota, check their own output and remember how every image was made.

[![CI](https://github.com/luchasarie/codex-image/actions/workflows/ci.yml/badge.svg)](https://github.com/luchasarie/codex-image/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-2B59FF)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-2B59FF)](pyproject.toml)
[![Zero dependencies](https://img.shields.io/badge/dependencies-0-FF5A1F)](codex_image.py)
[![Agent Skills](https://img.shields.io/badge/format-Agent%20Skills-FF5A1F)](https://agentskills.io)
[![MCP](https://img.shields.io/badge/MCP-built%20in-0E0E10)](#mcp-server)

[Quickstart](#quickstart) · [Gallery](#gallery) · [Features](#features) · [Comparison](#how-it-compares) · [Install](#install) · [How it works](#how-it-works) · [The skill](#the-skill) · [CLI reference](#cli-reference) · [Troubleshooting](#troubleshooting) · [FAQ](#faq)

</div>

---

## Why

Codex has a great image tool built in, but only Codex can use it. `codex-image` makes that backend route available to every other agent, to MCP clients and to your shell, and adds the things an agent actually needs around each generation.

- **Uses your subscription.** It signs in with the ChatGPT login the Codex CLI already saved. You don't need an API key, a billing account or a per-image price.
- **Knows your quota.** Every result line shows how much of your Codex usage window is used. `--usage` shows the live window, a ledger and what the same images would have cost on the API. Budget guards stop runaway agent loops before they spend anything.
- **Checks its own output.** The CLI flags vague prompts before sending them. It warns when the returned shape is wrong or a transparent cutout has a halo, and it can confirm with OCR that the requested text appears in the image. For `-n` variants the agent gets one contact sheet instead of n images.
- **Remembers every image.** The prompt, flags and parent chain are embedded in each PNG. `--why hero.png` tells you how any image in your repo was made, and `--rerun` makes it again.
- **Ships assets, not just images.** Exact platform presets, one generation exported to several social sizes, web-ready WebP/AVIF with a `<picture>` snippet, and a complete favicon set.
- **One file with no dependencies.** It runs on the Python standard library only. ImageMagick and tesseract add features when you have them installed.

## Quickstart

```bash
# 1. Log in to Codex once with your ChatGPT account (skip if you already use Codex)
npm i -g @openai/codex && codex login

# 2. Install the CLI and the skill for every agent on this machine
bash <(curl -fsSL https://raw.githubusercontent.com/luchasarie/codex-image/main/install.sh)

# 3. Make something
codex-image "A paper crane folded from a blueprint, flat vector sticker, thick white outline" -o crane.png --transparent
```

Then ask your agent for an image in plain words, such as *"make an OG image for the pricing page"*. The skill takes it from there.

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
      <p><b>Real transparency</b><br><code>-a 1:1 --transparent &lt; examples/sticker.txt</code><br><sub>Generated on a chroma key and keyed out locally to a true alpha channel, then checked for halos.</sub></p>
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

## Features

<table>
<tr><th>Area</th><th>Feature</th><th>How</th></tr>

<tr><td rowspan="6"><b>Quota and cost</b></td>
<td>Live usage window</td><td><code>--usage</code> shows plan, % used, window length and reset time. It reads these from the backend's own headers and doesn't spend an image</td></tr>
<tr><td>Quota on every result</td><td>Each output line ends with <code>quota=11%</code>, so the agent always knows how much is left</td></tr>
<tr><td>Local ledger + sparkline</td><td>Images today, last 7 days, last 30 days and all time, a 14-day sparkline, cached hits and average render time</td></tr>
<tr><td>API-equivalent savings</td><td>Shows what the same images would have cost on the paid API (estimate, set by <code>CODEX_IMAGE_API_PRICE</code>)</td></tr>
<tr><td>Budget guards</td><td><code>--max-per-day N</code>, <code>CODEX_IMAGE_DAILY_CAP</code>, <code>CODEX_IMAGE_MAX_QUOTA_PCT</code>: refuse <i>before</i> sending (exit 5)</td></tr>
<tr><td>Dedupe cache</td><td>Running the identical command again (after a timeout or crash) returns the existing image marked <code>cached</code> and spends nothing. <code>--fresh</code> forces a new sample</td></tr>

<tr><td rowspan="6"><b>Agent ergonomics</b></td>
<td>MCP server</td><td><code>codex-image --mcp</code>: <code>generate_image</code>, <code>image_usage</code> and <code>why_image</code> tools that return inline previews, for hosts without a shell</td></tr>
<tr><td>JSON output + error codes</td><td><code>--json</code>: one object per image on stdout. Errors look like <code>E_QUOTA</code> or <code>E_POLICY</code> and come with a one-line hint and a distinct exit code</td></tr>
<tr><td>Low-token previews</td><td>A 512 px preview for every image, so the agent never has to load a 2 MB PNG to check it</td></tr>
<tr><td>Contact sheet</td><td><code>-n 3</code> also writes one labeled sheet: the agent compares variants in one look instead of three</td></tr>
<tr><td>Region inspect</td><td><code>--inspect FILE --region top-left</code> writes a full-resolution crop, so the agent can read small text cheaply</td></tr>
<tr><td>Heartbeat</td><td>A <code>rendering… 15s</code> line on stderr, so host timeouts don't kill a silent process</td></tr>

<tr><td rowspan="6"><b>Quality checks</b></td>
<td>Prompt lint</td><td>Flags filler words, a shape that fights the aspect, long text blocks, prompts that are too short, and background wording with <code>--transparent</code></td></tr>
<tr><td>Dry run</td><td><code>--dry-run</code> prints the exact final prompt and the lint warnings, with no network and no quota</td></tr>
<tr><td>Aspect drift check</td><td>Warns when the backend returns a different shape than you asked for</td></tr>
<tr><td>Text check (OCR)</td><td><code>--expect-text "Learn to sail"</code> reports <code>text=ok</code> or what tesseract actually read</td></tr>
<tr><td>Smart chroma key + halo check</td><td>Green subjects switch to a magenta key automatically, and leftover key color on the edges is measured</td></tr>
<tr><td>Edit drift guard</td><td>Warns on the 3rd edit of an edit, when it's time to go back to the source</td></tr>

<tr><td rowspan="5"><b>Asset pipeline</b></td>
<td>Platform presets</td><td><code>--preset og</code>: 12 presets (OG, X, LinkedIn, GitHub, Instagram, story, YouTube, slide, app icon, favicon, A4) with safe-area wording added to the prompt</td></tr>
<tr><td>One generation, many sizes</td><td><code>--export ig-square,story,1200x630</code> crops one generation into a whole social set</td></tr>
<tr><td>Web snippet</td><td><code>--web --alt "…"</code> writes WebP/AVIF at 480/960/1600 px plus a ready-to-paste <code>&lt;picture&gt;</code> with srcset</td></tr>
<tr><td>Icon set</td><td><code>--icon-set public/</code> writes favicon.ico, the PNG sizes, apple-touch-icon, 192/512 icons, the webmanifest and the <code>&lt;link&gt;</code> tags</td></tr>
<tr><td>Project style lock</td><td>A <code>.codex-image.json</code> file adds a shared style block, palette, brand reference images and defaults to every prompt, for any agent and any session</td></tr>

<tr><td rowspan="4"><b>Provenance</b></td>
<td>Prompt embedded in the image</td><td>The PNG <code>iTXt</code> chunk holds the prompt, flags, request ID and parent chain, plus the IPTC <code>trainedAlgorithmicMedia</code> label</td></tr>
<tr><td>Why was this made?</td><td><code>--why hero.png</code> shows the prompt, flags, date and edit chain of any image, even one a teammate committed</td></tr>
<tr><td>Rerun</td><td><code>--rerun hero.png --append "warmer light"</code> regenerates with the same settings</td></tr>
<tr><td>History + gallery</td><td><code>--history</code> in the terminal. <code>--gallery</code> writes a searchable HTML page of everything you've made</td></tr>

<tr><td rowspan="3"><b>Trust</b></td>
<td>Token allowlist</td><td>The bearer token is only ever sent to <code>chatgpt.com</code>. Any other <code>CODEX_IMAGE_BASE_URL</code> is refused</td></tr>
<tr><td>Doctor</td><td><code>--doctor</code> checks login, ImageMagick, tesseract, endpoint, quota and which agents have the skill installed</td></tr>
<tr><td>Tests + CI</td><td>180+ offline tests against a mock backend, run on Linux, macOS and Windows with Python 3.9 and 3.13</td></tr>
</table>

## How it compares

Based on each project's README as of 2026-12-15 (star counts change). ✅ yes · ➖ partial · ❌ no · ❔ not documented. Found a mistake? A PR fixing the table is welcome.

| | **codex-image** | [GPT-Image2-Skill](https://github.com/wuyoscar/GPT-Image2-Skill) | [openai/skills imagegen](https://github.com/openai/skills) | [nanobanana-mcp-server](https://github.com/zhongweili/nanobanana-mcp-server) | [nanobanana-mcp](https://github.com/YCSE/nanobanana-mcp) | [Image-Generation-MCP-Server](https://github.com/GongRzhe/Image-Generation-MCP-Server) | [claude-code-image-generation](https://github.com/mishagavura/claude-code-image-generation) |
|---|---|---|---|---|---|---|---|
| Model | gpt-image-2 | GPT Image 2.x + OpenRouter models | Codex built-in | Gemini Nano Banana | Gemini Nano Banana | Flux (Replicate) | gpt-image-2 |
| How you pay | **ChatGPT plan, no key** | OpenRouter key, per image | Codex plan (inside Codex only) | Gemini API key, per image | Google AI key, per image | Replicate token, per run | ChatGPT plan, no key |
| Works in | Claude Code, Cursor, opencode, Hermes, MCP clients, shell | Claude Code, Codex, Hermes, OpenClaw | Codex | Claude Code, Cursor, Desktop, Codex | Claude Desktop, Claude Code, Cursor | MCP clients | Claude Code |
| Edit with reference images | ✅ up to 16 | ❔ | ✅ | ✅ | ✅ | ❔ | ✅ |
| True transparent output | ✅ + halo check | ❔ | ➖ | ✅ | ❔ | ❔ | ✅ |
| Exact pixel sizes / platform presets | ✅ 12 presets | ➖ size flags | ❔ | ✅ | ❔ | ➖ aspect only | ❔ |
| Parallel variants + contact sheet | ✅ + sheet | ❔ | ➖ batch | ➖ | ❔ | ➖ | ➖ up to 4 |
| Quota / cost tracking | ✅ live window + ledger | ❔ | ❔ | ✅ price list | ❔ | ❔ | ❔ |
| Budget guard before spending | ✅ | ❔ | ❔ | ✅ | ❔ | ❔ | ❌ |
| Dedupe cache (free re-runs) | ✅ | ❔ | ❔ | ❔ | ❔ | ❔ | ❔ |
| Provenance embedded in the file | ✅ PNG iTXt + IPTC | ❔ | ❔ | ➖ separate JSON | ❔ | ❔ | ❔ |
| History, why and rerun | ✅ | ❔ | ➖ versioned names | ✅ image handles | ✅ history | ❔ | ❔ |
| Prompt guidance | ✅ 16 recipes + lint + dry-run | ✅ 191-prompt gallery | ➖ per-type rules | ➖ companion skill | ❔ | ❔ | ❔ |
| Text check (OCR) | ✅ optional | ❔ | ❔ | ❔ | ❔ | ❔ | ❔ |
| Web / social / icon export | ✅ | ❔ | ❔ | ❔ | ❔ | ❔ | ❔ |
| MCP server | ✅ built in | ❔ | ❌ | ✅ | ✅ | ✅ | ❌ |
| One-line install | ✅ | ❔ | built in | ✅ | ➖ | ✅ | ✅ |
| Dependencies | none (stdlib) | ❔ | ❔ | Python packages | Node packages | Node packages | Codex CLI |
| Tests + CI | ✅ 3 OSes | ❔ | ❔ | ❔ | ❔ | ❔ | ❔ |
| License | MIT | MIT | — | MIT | MIT | MIT | MIT |

**Where others are ahead**, honestly:
- **Model and size choice.** The Codex endpoint ignores `model`, `size` and `quality`. You get about 1.5 MP and whatever model OpenAI serves. API-key tools let you pick models, resolutions up to 4K/8K and quality tiers. GPT-Image2-Skill can also switch to other models through OpenRouter.
- **Mask inpainting.** nanobanana-mcp-server and some OpenAI-API MCPs support masked region edits. This endpoint's mask support is unverified, so codex-image does whole-image edits with invariants instead.
- **Prompt libraries.** GPT-Image2-Skill ships a 191-entry prompt gallery. codex-image teaches the craft (16 recipes plus a lint) rather than shipping a catalog.
- **No ChatGPT plan?** Then an API-key tool is the only option, since codex-image needs a ChatGPT login with Codex access.

## Install

**Requirements**

- A ChatGPT plan with Codex access. Image generation counts against that plan's usage window.
- The [Codex CLI](https://github.com/openai/codex), logged in with **Sign in with ChatGPT** (`codex login`). Only `~/.codex/auth.json` is used; Codex doesn't need to be running.
- Python 3.9+
- *Optional:* ImageMagick, for `-s` exact sizes, presets, exports, `--web`, `--icon-set`, contact sheets, previews and halo checks. Plain PNG output works without it.
- *Optional:* tesseract, for `--expect-text`.
- macOS, Linux or Windows. CI runs on all three.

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

### MCP server

For hosts without a shell, or if you prefer tools to skills:

```bash
claude mcp add codex-image -- codex-image --mcp          # Claude Code
```

For any other MCP client, add this to its config:

```json
{ "mcpServers": { "codex-image": { "command": "codex-image", "args": ["--mcp"] } } }
```

Tools: `generate_image` (prompt, output, aspect, size, preset, export, n, transparent, images), `image_usage` and `why_image`. Each image comes back as JSON plus an inline JPEG preview.

The tool arguments come from a model that untrusted text can steer, so the server validates their types and restricts them: `output` and local `images` paths must resolve inside the server's working directory (or `CODEX_IMAGE_MCP_ROOT`), and image URLs must be `https` and resolve only to public addresses (private, loopback and link-local hosts are refused). Set `CODEX_IMAGE_MCP_UNRESTRICTED=1` to lift the path and URL limits.

### Let your agent install it

Paste this into Claude Code, Cursor, opencode, Hermes or any agent with a shell:

```text
Install codex-image from https://github.com/luchasarie/codex-image:
run `bash <(curl -fsSL https://raw.githubusercontent.com/luchasarie/codex-image/main/install.sh)`,
then `codex-image --doctor`. If it says I'm not logged in, tell me to run `codex login`.
Then make a small test image and show it to me.
```

Restart the agent session afterwards so it loads the skill.

### Check your setup and quota

```console
$ codex-image --doctor
codex-image 3.0.0
ok    login: ChatGPT token in ~/.codex/auth.json (plan: plus)
ok    ImageMagick: /usr/bin/magick
ok    tesseract: /usr/bin/tesseract
ok    endpoint: https://chatgpt.com/backend-api/codex reachable, auth accepted
ok    quota: Codex usage window: plan plus, 11% of 7d used, resets Tue 2026-12-22 14:03 (in 6d 4h)
ok    skill: ~/.claude/skills/codex-image: version 3.0.0
ready

$ codex-image --usage
Codex usage window (live; may be shared with Codex use, not an image count)
  plan: plus   active limit: premium
  primary: 11% used of a 7d window; resets Tue 2026-12-22 14:03 (in 6d 4h)
Local ledger (this machine)
  images: today 11 · 7 days 16 · 30 days 400 · all time 558   cached hits: 2
  last 14 days: █▇▅▁▁▂▁▂▁▁▁▁▂▃
  average: 27s per image
  API-equivalent: $117.74 (estimate, 558 × $0.211)
```

Neither command generates anything or uses image quota.

## How it works

```mermaid
flowchart LR
    U(["You: make an OG image<br/>for the pricing page"]) --> A
    subgraph agent [Your agent + codex-image skill]
        A[Brief → art direction<br/>→ written prompt]
        L[Look at preview / sheet<br/>vs. brief]
    end
    A -->|codex-image PROMPT --preset og| G{lint · budget ·<br/>dedupe cache}
    G -->|cached| L
    G -->|send| C[codex-image CLI]
    C -->|token from<br/>~/.codex/auth.json| B[(Codex backend<br/>images/generations<br/>images/edits)]
    B -->|gpt-image-2 PNG<br/>+ quota headers| C
    C -->|crop · key · export · web<br/>provenance chunk · ledger<br/>path + preview + quota| L
    L -->|one targeted fix| A
    L -->|passes| D([Final asset])
```

1. **The skill** turns the request into a brief (purpose, placement, aspect, exact text, things to include and avoid), picks a visual direction and writes a structured prompt. Its routing table loads only the recipe the task needs.
2. **Before sending**, the CLI applies the project style lock and the preset wording, lints the prompt, checks the budget guards and looks for an identical earlier run in the dedupe cache.
3. **The call** goes to `images/generations`, or `images/edits` when you pass `-i`. It uses your Codex login, refreshes the token if it has expired, and records the quota headers.
4. **Post-processing happens locally**: exact sizes, chroma key and halo check, exports, web files, icons and OCR. The provenance chunk is written into the file and the ledger entry is added.
5. **The agent looks** at the preview or contact sheet, compares it with the brief, and either accepts it or makes one targeted fix, for up to three rounds.

## The skill

[`skills/codex-image/SKILL.md`](skills/codex-image/SKILL.md) makes your agent work like an art director:

- **Workflow:** brief → art direction → write the prompt → generate → look at the preview → iterate with one change per round → report the path and final prompt.
- **Routing table:** each task points to one file, so the agent reads only what it needs. There are [16 recipes](skills/codex-image/references/recipes/): photo, product, food, ad with copy, poster, website section, infographic, logo exploration, illustration, 3D icon, game asset, architecture, character consistency, social pack, app icon and brand consistency. Edit patterns, vocabulary and a troubleshooting table live in their own files.
- **Quota etiquette:** check `--usage` before batches, prefer `-i` edits over full regenerations, use `-n` only for open briefs, and stop on exit 4 or 5.
- **Checking results:** contact sheets, region inspect, OCR, and what to do about each warning.
- **Delegation:** in hosts with subagents, hand multi-round image work to a subagent that returns paths and the final prompt, so previews stay out of the main context.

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

You can also use the skill without the CLI. It's good prompting guidance for any image model.

## CLI reference

```bash
codex-image "PROMPT" -o out/hero.png -a 16:9            # aspect ratio
codex-image "PROMPT" -o banner.png -s 1200x628          # exact pixels (cover-cropped locally)
codex-image "PROMPT" -o og.png --preset og              # platform preset (see --presets)
codex-image "PROMPT" -o hero.png -a 1:1 --export og,ig-square,story   # one generation, many sizes
codex-image "PROMPT" -o hero.png --web --alt "…"        # WebP/AVIF + <picture> snippet
codex-image "PROMPT" -o icon.png --preset app-icon --icon-set public/
codex-image "PROMPT" -o concept.png -n 3                # 3 parallel variants + contact sheet
codex-image "PROMPT" -o sticker.png --transparent       # real alpha via chroma key
codex-image "PROMPT" -i a.jpg -i b.png -o out.png       # edit / reference images
codex-image "PROMPT" -o poster.png --expect-text "WORDS IN"   # OCR check
codex-image - -o x.png -a 4:5 < prompt.txt              # long prompt from stdin
codex-image "PROMPT" --dry-run                          # final prompt + lint, no network
codex-image --usage | --doctor | --history | --gallery | --presets
codex-image --why hero.png | --rerun hero.png --append "warmer light"
codex-image --inspect poster.png --region bottom-left
codex-image --mcp                                       # MCP stdio server
```

### Generation flags

| Flag | Meaning |
|---|---|
| `PROMPT` | The full prompt, sent exactly as written, or `-` to read it from stdin |
| `-o, --output` | Output path: `.png`, `.jpg` or `.webp`. Gets `-1`, `-2`… suffixes when `-n > 1` |
| `-a, --aspect` | `1:1` `4:5` `3:2` `16:9` `9:16` `21:9`…, or `square` `landscape` `portrait` `wide` `tall` |
| `-s, --size` | Exact final `WxH`. Sets the aspect, then resizes and crops locally |
| `--preset NAME` | Platform size plus safe-area wording (`--presets` lists them). Can't be combined with `-a`/`-s` |
| `-i, --image` | Input image: a path, URL or data URL. Repeat it for up to 16 images. Switches to the edits endpoint |
| `-n` | Independent variants, run in parallel (1–8). Also writes a contact sheet |
| `--transparent` | Generate on a flat chroma-key color, remove it (PNG/WebP), check for halos |
| `--key-color` | Chroma-key color (default `#00ff00`; switches to `#ff00ff` on its own for green subjects) |
| `--export LIST` | Extra crops from the same generation: `WxH` and/or preset names, saved as `<stem>-<WxH>` |
| `--gravity` | Crop anchor for `--export`: `center` (default), `north`, `south`, `east`, `west` |
| `--web` / `--alt TEXT` | WebP (and AVIF if supported) at 480/960/1600 px, plus a `<picture>` snippet saved to `<stem>.html` |
| `--icon-set DIR` | favicon.ico, 16/32 PNGs, apple-touch-icon, 192/512 icons, `site.webmanifest` and `<link>` tags |
| `--expect-text TEXT` | OCR check (repeatable); needs tesseract, never fails the run |
| `--no-style` | Ignore `.codex-image.json` |
| `--no-format-line` | Don't add the aspect-ratio line to the prompt |
| `--fresh` | Skip the dedupe cache and render a new sample |
| `--max-per-day N` | Refuse (exit 5) when N images were already made in the last 24 h |
| `--force` | Overwrite existing files (by default it refuses) |
| `--timeout` | Seconds per request (default 300) |
| `--json` | One JSON object per image (or error) on stdout |
| `--quiet` | Silence the heartbeat, lint and warnings on stderr (they stay in `--json`) |
| `--dry-run` | Print the exact final prompt and the lint warnings. No network, no login read |

### Modes (no image made)

| Flag | Meaning |
|---|---|
| `--usage` | Live Codex usage window and the local ledger, with the API-equivalent estimate |
| `--doctor` | Login, ImageMagick, tesseract, endpoint, quota and installed skills |
| `--history [N]` | The last N (default 10) generations |
| `--why FILE` | Prompt, flags, date, request ID and parent chain of FILE (from the embedded chunk or the history) |
| `--rerun FILE [--append TEXT]` | Repeat the call that made FILE (a fresh sample, so it uses quota). Writes `name-v2.png`, `-v3`… |
| `--inspect FILE [--region R]` | Full-resolution crop: `top-left` … `bottom-right` (thirds) or `x,y,w,h` |
| `--gallery [OUT.html]` | A searchable HTML page of your history (default `~/.cache/codex-image/gallery.html`) |
| `--presets` | List the platform presets |
| `--mcp` | Run as an MCP stdio server |
| `--version` | Print the version |

All modes accept `--json`.

### Output

One line per image on stdout:

```text
/abs/path/og.png  1200x630  16s  preview=~/.cache/codex-image/previews/og-3c509005.jpg  quota=11%  text=ok
/abs/path/og-1080x1080.png  1080x1080  export=ig-square
sheet  ~/.cache/codex-image/sheets/sheet-5e039793.jpg
```

With `--json`:

```json
{"path": "/abs/path/og.png", "width": 1200, "height": 630, "seconds": 14.6, "preview": "…", "quota_pct": 11,
 "cached": false, "warnings": [], "id": "81822633", "request_id": "…",
 "exports": [{"path": "/abs/path/og-1080x1080.png", "width": 1080, "height": 1080, "name": "ig-square"}]}
```

`quota=` is the primary Codex usage window the backend reports with every response. That window may be shared with your Codex use; it is not an image count. An identical call (same final prompt, inputs and settings, `-n 1`) is served from the dedupe cache and prints `cached` instead of the seconds.

### Exit codes

| Code | Meaning | `--json` error |
|---|---|---|
| 0 | ok | |
| 1 | failure, including usage errors (bad flags) | `E_BAD_INPUT`, `E_NETWORK`, `E_TIMEOUT`, `E_HTTP`, `E_INTERNAL` |
| 2 | some `-n` variants failed | |
| 3 | auth problem: run `codex login` | `E_AUTH` |
| 4 | usage limit hit (HTTP 429): wait for the reset shown | `E_QUOTA` |
| 5 | local budget guard refused | `E_BUDGET` |
| 6 | refused by the content policy | `E_POLICY` |

### Project style lock

Put a `.codex-image.json` at your repo root, and every agent and every session gets the same look:

```json
{
  "style": "Risograph print, two inks, visible grain, generous paper margins.",
  "palette": ["#2B59FF", "#FF5A1F", "#F3EFE6"],
  "references": ["brand/moodboard.png"],
  "output_dir": "assets/generated",
  "defaults": { "aspect": "16:9" }
}
```

Reference images are attached as style-only inputs. `--dry-run` shows exactly what gets added, and `--no-style` turns it off for one call.

The file can come from a cloned repo, so `references` and `output_dir` must resolve inside the folder that holds `.codex-image.json`. Absolute paths, `~`, `..` escapes and URLs are refused with a note unless you set `CODEX_IMAGE_STYLE_TRUST=1`.

### History and provenance

Every image gets a line in `~/.cache/codex-image/history.jsonl` with: ID, prompt, final prompt, flags, input and output hashes, sizes, timing, request ID, quota headers, parent and depth for edit chains, and status. PNGs carry the same record in an `iTXt` chunk (`codex-image`), plus `Software` and `DigitalSourceType` (IPTC `trainedAlgorithmicMedia`) text chunks. JPEG and WebP files get a comment via ImageMagick.

### Environment

| Variable | Default | Use |
|---|---|---|
| `CODEX_HOME` | `~/.codex` | Where `auth.json` lives |
| `CODEX_IMAGE_BASE_URL` | `https://chatgpt.com/backend-api/codex` | Override the endpoint (the host allowlist still applies) |
| `CODEX_IMAGE_ALLOW_ANY_HOST` | unset | `1` lets the token go to a host other than chatgpt.com |
| `CODEX_IMAGE_DAILY_CAP` | unset | Same as `--max-per-day` |
| `CODEX_IMAGE_MAX_QUOTA_PCT` | unset | Refuse when the last known usage is at or above this percent |
| `CODEX_IMAGE_API_PRICE` | `0.211` | USD per image for the API-equivalent estimate (gpt-image-2 high, 1024²) |
| `CODEX_IMAGE_LINT_IGNORE` | unset | Lint codes to silence: `filler shape quote short transparent-bg green` |
| `CODEX_IMAGE_STYLE_TRUST` | unset | `1` lets `.codex-image.json` reference files and write to `output_dir` outside its own folder, and use URLs |
| `CODEX_IMAGE_MCP_ROOT` | server's working directory | Folder that MCP `output` and local `images` paths must stay inside |
| `CODEX_IMAGE_MCP_UNRESTRICTED` | unset | `1` turns off the MCP path and URL restrictions |
| `XDG_CACHE_HOME` | `~/.cache` | History, previews, sheets and the gallery |

## What the backend does

None of this is documented. It was measured by sending real requests:

- **`size`, `quality` and `model` are ignored.** Every image is about 1.5 MP (for example 1254×1254, 1122×1402 or 1914×822), and OpenAI picks the quality and model version on the server.
- **The aspect ratio comes from the prompt text.** That's why `-a`, `-s` and `--preset` add a line like `Image format: 16:9 landscape (wider than tall) aspect ratio`. If you get the wrong shape, fix the prompt, not the size. The aspect drift warning catches this.
- **Every response carries quota headers**, even an empty request: `x-codex-primary-used-percent`, the window length (7 days on the plans tested) and the reset time. `--usage` and `--doctor` read them for free.
- **Speed:** about 15–30 s for a new image and longer for edits. `-n` variants run in parallel.
- **Limits:** HTTP 429 means the usage window is used up. The CLI exits 4 with the reset time instead of retrying.
- **Retries:** a generation that reached the server may already be billed, so the CLI retries at most once, only after HTTP 500/503 or a connection failure before anything was sent (it prints `retrying once (HTTP 503)`). 502/504, resets and read errors are not retried: check `--usage`, then rerun yourself.
- **For 4K or print:** generate at the right aspect ratio, then upscale with a dedicated tool.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `auth.json not found` / exit 3 | Install the Codex CLI and run `codex login`, choosing **Sign in with ChatGPT** |
| `auth_mode=…` (API-key login) | You're logged in to Codex with an API key, but this route needs the ChatGPT login. Run `codex logout && codex login` |
| `token refresh failed` | The refresh token expired or was revoked. Run `codex login` again |
| Exit 4 / `E_QUOTA` | The usage window is used up. `codex-image --usage` shows when it resets |
| Exit 5 / `E_BUDGET` | Your own budget guard refused the call. Raise `--max-per-day` / the env cap, or wait |
| Exit 6 / `E_POLICY` | The prompt was refused by OpenAI's content policy. Rewrite it honestly; don't try to get around the policy |
| `cached` when you wanted a new image | That's the dedupe cache. Add `--fresh` |
| `aspect drift` warning | The prompt describes a different shape. Remove the conflicting wording or pass `-a` |
| `halo:` warning after `--transparent` | Pick a key color the subject doesn't contain (`--key-color '#ff00ff'`) and ask for crisp edges |
| `text=MISSING` | Shorten and quote the text, or spell the word letter by letter. Very large display type can also fool OCR, so look at the image with `--inspect` |
| `ImageMagick not found` | `brew install imagemagick` / `sudo apt install imagemagick` / `winget install ImageMagick.ImageMagick` |
| `refusing to send the token to …` | `CODEX_IMAGE_BASE_URL` points to a host other than chatgpt.com. Unset it, or set `CODEX_IMAGE_ALLOW_ANY_HOST=1` if you really mean it |
| `post-processing failed` / `raw image saved: …` | The image was generated but converting it failed (usually ImageMagick). The raw PNG is kept under `~/.cache/codex-image/raw/`; the path is in the error and the history record |
| `… exists, skipped` warning | Derived files (`--export`, `--web`, `--icon-set`) never overwrite without `--force`; rename or delete them, or add `--force` |
| `codex-image: command not found` | Add `~/.local/bin` to your PATH, then open a new shell |

## FAQ

**Is this the OpenAI Images API?**
No. It calls the endpoint the Codex CLI uses for its built-in image tool, signed in with your ChatGPT account. You can't choose the model, size or quality (see [What the backend does](#what-the-backend-does)).

**Does it cost extra?**
No per-image charge. It uses your ChatGPT plan's Codex usage window, and `--usage` shows how much is left.

**What does the "API-equivalent" number mean?**
Image count × $0.211, roughly the gpt-image-2 API list price for one high-quality 1024² image (Dec 2026, from secondary sources). It's an estimate of what the same images would have cost on the paid API. Set your own price with `CODEX_IMAGE_API_PRICE`.

**Does it work in Codex?**
It would, but Codex already has native image generation, so the installer doesn't add the skill there.

**Can I use it in scripts or CI?**
Yes. Use `--json` for stable output, the exit codes, and `--max-per-day` as a safety cap. It needs a machine with a valid `~/.codex/auth.json`.

**Is my login sent anywhere besides OpenAI?**
No. The token goes only to `chatgpt.com` (generation) and `auth.openai.com` (refresh), and other hosts are refused by default. Nothing reaches the history, the JSON output or the MCP responses. There's no telemetry. The source is [one readable file](codex_image.py).

**Why are prompts stored inside my PNGs?**
So any image in a repo can be explained (`--why`) and reproduced (`--rerun`). If you'd rather not share a prompt, strip the chunk with any optimizer (for example `magick in.png -strip out.png`) before publishing.

## Update and uninstall

```bash
uv tool upgrade codex-image           # or: pipx upgrade codex-image
# or re-run the one-line installer to update the CLI and the skill together

uv tool uninstall codex-image         # or: pipx uninstall codex-image
rm -rf ~/.claude/skills/codex-image ~/.cursor/skills/codex-image \
       ~/.config/opencode/skills/codex-image ~/.hermes/skills/codex-image ~/.agents/skills/codex-image
```

## Contributing

Issues and PRs are welcome. The most useful are new recipes in `skills/codex-image/references/recipes/` (bring a before/after), backend behavior you've measured, fixes to the comparison table, and Windows testing. Run the tests with `python -m unittest discover -s tests`; they're offline and use a mock backend.

## Disclaimer

This is an unofficial tool, not affiliated with or endorsed by OpenAI. It calls an undocumented endpoint with your own ChatGPT login, and that endpoint can change or break without notice. Usage counts against your plan's limits. Check that your use fits [OpenAI's terms](https://openai.com/policies/).

## License

[MIT](LICENSE). The art in this README was made with codex-image.
