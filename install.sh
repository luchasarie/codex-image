#!/usr/bin/env bash
# codex-image installer: the CLI plus the skill for every agent it finds.
#   bash <(curl -fsSL https://raw.githubusercontent.com/luchasarie/codex-image/main/install.sh)
#   ./install.sh            from a clone: CLI + skill into detected agents
#   ./install.sh --all      skill into every supported agent, detected or not
#   ./install.sh --cli-only / --skill-only
set -euo pipefail

REPO="luchasarie/codex-image"
GIT_URL="git+https://github.com/$REPO"
ALL=0 DO_CLI=1 DO_SKILL=1
for a in "$@"; do
  case "$a" in
    --all) ALL=1 ;;
    --cli-only) DO_SKILL=0 ;;
    --skill-only) DO_CLI=0 ;;
    -h|--help) sed -n '2,7p' "$0" 2>/dev/null || true; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

have() { command -v "$1" >/dev/null 2>&1; }

# Source: this clone, or a fresh tarball of main (curl | bash path).
SRC="$(cd "$(dirname "${BASH_SOURCE[0]:-}")" 2>/dev/null && pwd || true)"
TMP=""
if [ -z "$SRC" ] || [ ! -f "$SRC/skills/codex-image/SKILL.md" ]; then
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  echo "Downloading $REPO…"
  curl -fsSL "https://codeload.github.com/$REPO/tar.gz/main" | tar -xz -C "$TMP" --strip-components=1
  SRC="$TMP"
fi

# ── CLI ─────────────────────────────────────────────────────────
if [ "$DO_CLI" = 1 ]; then
  # From a clone, install that checkout; from curl, install from GitHub so `uv tool upgrade` works later.
  if [ -n "$TMP" ]; then TARGET="$GIT_URL"; else TARGET="$SRC"; fi
  if have uv; then
    uv tool install --force --quiet "$TARGET"
    echo "CLI    → codex-image (uv tool)"
  elif have pipx; then
    pipx install --force "$TARGET" >/dev/null
    echo "CLI    → codex-image (pipx)"
  else
    have python3 || { echo "python3 is required" >&2; exit 1; }
    mkdir -p "$HOME/.local/bin"
    install -m 755 "$SRC/codex_image.py" "$HOME/.local/bin/codex-image"
    echo "CLI    → ~/.local/bin/codex-image (single file)"
  fi
  case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *)
    echo "note   ~/.local/bin is not on PATH; add it to your shell profile" ;;
  esac
fi

# ── Skill ───────────────────────────────────────────────────────
INSTALLED=()
put_skill() { # $1 = skills root, $2 = label
  rm -rf "$1/codex-image"
  mkdir -p "$1/codex-image/references"
  install -m 644 "$SRC/skills/codex-image/SKILL.md" "$1/codex-image/SKILL.md"
  install -m 644 "$SRC/skills/codex-image/references/prompt-craft.md" "$1/codex-image/references/prompt-craft.md"
  INSTALLED+=("$2 → $1/codex-image/")
}
want() { [ "$ALL" = 1 ] || [ -d "$1" ] || have "$2"; }

if [ "$DO_SKILL" = 1 ]; then
  OC="${XDG_CONFIG_HOME:-$HOME/.config}/opencode"
  want "$HOME/.claude"  claude   && put_skill "$HOME/.claude/skills"  "Claude Code"
  want "$HOME/.cursor"  cursor   && put_skill "$HOME/.cursor/skills"  "Cursor     "
  want "$OC"            opencode && put_skill "$OC/skills"            "opencode   "
  want "$HOME/.hermes"  hermes   && put_skill "$HOME/.hermes/skills"  "Hermes     "
  want "$HOME/.agents"  __none__ && put_skill "$HOME/.agents/skills"  "Agent Skills"
  # Codex itself already has native image_gen, so the skill isn't installed there.
  if [ "${#INSTALLED[@]}" = 0 ]; then
    echo "skill  no agent found; using ~/.agents/skills (run with --all to install everywhere)"
    put_skill "$HOME/.agents/skills" "Agent Skills"
  fi
  printf 'skill  %s\n' "${INSTALLED[@]}"
fi

# ── Check ───────────────────────────────────────────────────────
echo
if have codex-image; then
  codex-image --doctor || echo "Fix the items above (usually: install Codex CLI and run \`codex login\`)."
else
  echo "Open a new shell, then run: codex-image --doctor"
fi
