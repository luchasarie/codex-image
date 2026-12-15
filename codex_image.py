#!/usr/bin/env python3
"""Generate or edit images with gpt-image-2 on the ChatGPT/Codex subscription.

Calls the Codex backend's native images endpoints (the route Codex's own image_gen tool and
Hermes' openai-codex provider use) with the OAuth login in ~/.codex/auth.json. No API key.
The prompt you pass is sent as written: prompt craft is the caller's job (see the codex-image skill).
Unofficial: not affiliated with OpenAI. The endpoint is undocumented and may change.

  codex-image "PROMPT" -o out.png [-a 16:9 | -s 1920x1080] [-n 3] [-i ref.png ...] [--transparent]
  codex-image - -o out.png < prompt.txt
  codex-image --doctor                      # check login, ImageMagick and the endpoint (no image made)

With -i the request goes to images/edits; label each image's role in the prompt
("Image 1: edit target ..., Image 2: style reference ...").

Backend behaviour (measured 2026-10-28): it ignores `size` and `quality`, picks ~1.5 MP and its own
quality, and takes the aspect ratio from the prompt text. So -a/-s prepend an explicit format line
to the prompt, and -s then cover-crops/resizes locally to the exact pixels.

stdout, one line per image:  <path>  <WxH>  <seconds>s  preview=<small jpg>
Errors go to stderr with a non-zero exit. History: ~/.cache/codex-image/history.jsonl
"""
import argparse
import base64
import concurrent.futures as cf
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

try:
    import fcntl  # POSIX only; token refresh is unlocked on Windows
except ImportError:
    fcntl = None
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
AUTH_FILE = CODEX_HOME / "auth.json"
BASE_URL = os.environ.get("CODEX_IMAGE_BASE_URL", "https://chatgpt.com/backend-api/codex")
TOKEN_URL = "https://auth.openai.com/oauth/token"
CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"  # Codex CLI's public OAuth client
CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "codex-image"
CHROMA_SCRIPT = CODEX_HOME / "skills/.system/imagegen/scripts/remove_chroma_key.py"
__version__ = "2.1.0"
UA = f"codex-image/{__version__}"

ASPECTS = {"square": "1:1", "landscape": "3:2", "portrait": "2:3", "wide": "16:9", "tall": "9:16"}


def die(msg, code=1):
    print(f"codex-image: {msg}", file=sys.stderr)
    sys.exit(code)


# ---------- auth ----------

def jwt_claims(token):
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except Exception:
        return {}


def refresh_tokens():
    """Refresh the Codex OAuth tokens in place, like the Codex CLI does. Locked + atomic write."""
    with open(AUTH_FILE.with_suffix(".json.lock"), "w") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        data = json.loads(AUTH_FILE.read_text())
        tokens = data.get("tokens") or {}
        # Another process may have refreshed while we waited for the lock.
        if jwt_claims(tokens.get("access_token", "")).get("exp", 0) > time.time() + 300:
            return tokens["access_token"]
        rt = tokens.get("refresh_token")
        if not rt:
            die("no refresh token in ~/.codex/auth.json; run `codex login`", 3)
        body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": rt,
                                       "client_id": CLIENT_ID}).encode()
        req = urllib.request.Request(TOKEN_URL, data=body, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            new = json.loads(urllib.request.urlopen(req, timeout=60).read())
        except urllib.error.HTTPError as e:
            die(f"token refresh failed (HTTP {e.code}); run `codex login`", 3)
        for k in ("access_token", "id_token", "refresh_token"):
            if new.get(k):
                tokens[k] = new[k]
        data["tokens"] = tokens
        data["last_refresh"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        tmp = AUTH_FILE.with_name(f".auth.json.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=2))
        os.chmod(tmp, 0o600)
        os.replace(tmp, AUTH_FILE)
        return tokens["access_token"]


def access_token(force_refresh=False):
    if not AUTH_FILE.is_file():
        die("~/.codex/auth.json not found; run `codex login` (ChatGPT sign-in)", 3)
    data = json.loads(AUTH_FILE.read_text())
    if data.get("auth_mode") not in (None, "chatgpt"):
        die(f"Codex is logged in with auth_mode={data.get('auth_mode')}; image_gen needs `codex login` with ChatGPT", 3)
    tok = (data.get("tokens") or {}).get("access_token")
    if not tok:
        die("no ChatGPT access token in ~/.codex/auth.json; run `codex login`", 3)
    if force_refresh or jwt_claims(tok).get("exp", 0) < time.time() + 120:
        tok = refresh_tokens()
    return tok


def headers(tok):
    auth = jwt_claims(tok).get("https://api.openai.com/auth", {})
    h = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json",
         "User-Agent": UA, "originator": "codex-image", "x-codex-image-turn-id": str(uuid.uuid4())}
    if auth.get("chatgpt_account_id"):
        h["ChatGPT-Account-ID"] = auth["chatgpt_account_id"]
    res = auth.get("chatgpt_data_residency") or auth.get("chatgpt_compute_residency")
    if res:
        h["x-openai-internal-codex-residency"] = res
    return h


# ---------- request ----------

def error_message(raw):
    try:
        err = json.loads(raw).get("error")
        if isinstance(err, dict) and err.get("message"):
            return err["message"]
        if isinstance(err, str):
            return err
    except Exception:
        pass
    return raw[:400].decode(errors="replace") if isinstance(raw, bytes) else str(raw)[:400]


def call_api(prompt, size, images, timeout):
    path = "images/edits" if images else "images/generations"
    body = {"prompt": prompt, "model": "gpt-image-2", "n": 1, "quality": "high", "size": size,
            "background": "opaque"}
    if images:
        body["images"] = [{"image_url": u} for u in images]
    data = json.dumps(body).encode()
    refreshed = False
    for attempt in range(4):
        req = urllib.request.Request(f"{BASE_URL}/{path}", data=data, method="POST",
                                     headers=headers(access_token(force_refresh=refreshed)))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                payload = json.loads(r.read())
                payload["_request_id"] = r.headers.get("x-codex-imagegen-request-id")
                return payload
        except urllib.error.HTTPError as e:
            msg = error_message(e.read())
            if e.code == 401 and not refreshed:
                refreshed = True
                continue
            if e.code == 429:
                if attempt == 0 and "limit" not in msg.lower():
                    time.sleep(15)
                    continue
                raise RuntimeError(f"rate/usage limit (HTTP 429): {msg}")
            if e.code >= 500 and attempt < 3:
                time.sleep(3 * (attempt + 1))
                continue
            raise RuntimeError(f"HTTP {e.code}: {msg}")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            raise RuntimeError(f"network error: {e}")
    raise RuntimeError("gave up after retries")


# ---------- geometry ----------

def parse_ratio(text):
    text = ASPECTS.get(text.lower(), text)
    for sep in (":", "x", "/"):
        if sep in text:
            w, h = text.split(sep, 1)
            return Fraction(int(w), int(h))
    die(f"bad aspect/size: {text}")


def describe_ratio(r):
    shape = "square" if r == 1 else ("landscape (wider than tall)" if r > 1 else "portrait (taller than wide)")
    num, den = (r.numerator, r.denominator)
    if max(num, den) > 32:  # e.g. 1920x1080 -> 16:9 already reduced; odd sizes -> decimal
        return f"{float(r):.2f}:1 {shape}"
    return f"{num}:{den} {shape}"


def api_size(r):
    return "1024x1024" if abs(math.log(float(r))) < 0.15 else ("1536x1024" if r > 1 else "1024x1536")


def png_size(raw):
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", raw[16:24])
    return None


def magick(*args):
    exe = shutil.which("magick") or shutil.which("convert")
    if not exe:
        raise RuntimeError("ImageMagick not found (needed for -s, --transparent fallback, non-PNG output, previews)")
    subprocess.run([exe, *map(str, args)], check=True, capture_output=True)


def identify(path):
    try:
        out = subprocess.run([shutil.which("magick") or "identify", *(["identify"] if shutil.which("magick") else []),
                              "-format", "%wx%h", f"{path}[0]"], capture_output=True, text=True, check=True)
        return out.stdout.strip()
    except Exception:
        return "?"


# ---------- inputs ----------

def to_data_url(spec):
    if spec.startswith("data:image/"):
        return spec
    if spec.startswith(("http://", "https://")):
        req = urllib.request.Request(spec, headers={"User-Agent": UA})
        raw = urllib.request.urlopen(req, timeout=60).read()
    else:
        p = Path(spec).expanduser()
        if not p.is_file():
            die(f"image not found: {spec}")
        raw = p.read_bytes()
    if len(raw) > 25 * 1024 * 1024:
        die(f"image over 25 MB: {spec}")
    mime = ("image/png" if raw[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg" if raw[:3] == b"\xff\xd8\xff"
            else "image/webp" if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP" else "image/gif" if raw[:4] == b"GIF8"
            else None)
    if not mime:  # convert anything else (avif, heic, tiff, svg...) to PNG
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp, "in"), Path(tmp, "out.png")
            src.write_bytes(raw)
            magick(src, dst)
            raw, mime = dst.read_bytes(), "image/png"
    return f"data:{mime};base64,{base64.b64encode(raw).decode()}"


# ---------- post-processing ----------

def remove_key(src, dst, key):
    uv = shutil.which("uv")
    if uv and CHROMA_SCRIPT.is_file():
        try:
            subprocess.run([uv, "run", "-q", "--no-project", "--with", "pillow", "python", "-I", str(CHROMA_SCRIPT),
                            "--input", str(src), "--out", str(dst), "--auto-key", "border", "--soft-matte",
                            "--despill", "--force"], check=True, capture_output=True, timeout=180)
            return
        except Exception as e:
            print(f"codex-image: chroma script failed ({e}); using ImageMagick key", file=sys.stderr)
    magick(src, "-alpha", "set", "-fuzz", "22%", "-transparent", key, dst)


def preview(path):
    CACHE.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(f"{path}:{path.stat().st_mtime_ns}".encode()).hexdigest()[:8]
    pv = CACHE / "previews" / f"{path.stem}-{digest}.jpg"
    pv.parent.mkdir(exist_ok=True)
    try:
        magick(f"{path}[0]", "-background", "#d8d8d8", "-alpha", "remove", "-resize", "512x512>",
               "-quality", "78", pv)
        return pv
    except Exception:
        return None


def finalize(raw, dst, exact, transparent, key, keep=None):
    """Write raw PNG bytes to dst, applying transparency, exact size and format conversion."""
    with tempfile.TemporaryDirectory(prefix="codex-image-") as tmp:
        cur = Path(tmp, "raw.png")
        cur.write_bytes(raw)
        if transparent:
            keyed = Path(tmp, "keyed.png")
            remove_key(cur, keyed, key)
            cur = keyed
        if keep:  # assets: un-resized (keyed) source for --export crops
            shutil.copyfile(cur, keep)
        if exact:
            w, h = exact
            sized = Path(tmp, "sized.png")
            magick(cur, "-background", "none", "-resize", f"{w}x{h}^", "-gravity", "center",
                   "-extent", f"{w}x{h}", sized)
            cur = sized
        if dst.suffix.lower() in (".png", ""):
            shutil.copyfile(cur, dst)
        else:
            if transparent and dst.suffix.lower() in (".jpg", ".jpeg"):
                print("codex-image: JPEG has no alpha; transparency flattened onto white", file=sys.stderr)
            magick(cur, *(["-background", "white", "-alpha", "remove"] if dst.suffix.lower() in (".jpg", ".jpeg") else []),
                   "-quality", "92", dst)


# ---------- doctor ----------

def doctor():
    """Check everything a generation needs, without generating. Exit 0 when ready."""
    ok = True
    print(f"codex-image {__version__}")
    if not AUTH_FILE.is_file():
        print(f"FAIL  login: {AUTH_FILE} not found. Install Codex CLI and run `codex login` (Sign in with ChatGPT)")
        ok = False
    else:
        try:
            tok = access_token()
            claims = jwt_claims(tok).get("https://api.openai.com/auth", {})
            plan = claims.get("chatgpt_plan_type") or "unknown"
            print(f"ok    login: ChatGPT token in {AUTH_FILE} (plan: {plan})")
        except SystemExit:
            ok = False
    exe = shutil.which("magick") or shutil.which("convert")
    if exe:
        print(f"ok    ImageMagick: {exe}")
    else:
        print("warn  ImageMagick not found: plain .png output works; -s, .jpg/.webp, previews and the "
              "--transparent fallback need it (apt/brew install imagemagick)")
    if ok:
        req = urllib.request.Request(f"{BASE_URL}/images/generations", data=b"{}", method="POST",
                                     headers=headers(access_token()))
        try:
            urllib.request.urlopen(req, timeout=30)
            print(f"ok    endpoint: {BASE_URL} reachable")
        except urllib.error.HTTPError as e:
            if e.code in (400, 422):  # empty body rejected = route exists and auth passed
                print(f"ok    endpoint: {BASE_URL} reachable, auth accepted")
            elif e.code in (401, 403):
                print(f"FAIL  endpoint: HTTP {e.code} (is this ChatGPT plan allowed to use Codex image generation?)")
                ok = False
            else:
                print(f"warn  endpoint: HTTP {e.code}: {error_message(e.read())}")
        except Exception as e:
            print(f"FAIL  endpoint: {e}")
            ok = False
    print("ready" if ok else "not ready")
    sys.exit(0 if ok else 3)


# ---------- assets: shared helpers ----------
# Everything between here and "# ---------- main ----------" belongs to the v3 asset pipeline (presets, exports,
# web snippet, icon set, contact sheet, inspect, style lock, OCR check, halo check, gallery, MCP server).
# Each function takes what it needs as arguments so the core branch can call it (e.g. from --dry-run).

ASSET_RESULTS = {}  # str(path) -> {"extra_outputs": [...], "warnings": [...], "suffix": "", "lines": [...]}
IMG_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".avif", ".gif", ".tif", ".tiff", ".bmp"}


def _res(path):
    return ASSET_RESULTS.setdefault(str(path), {"extra_outputs": [], "warnings": [], "suffix": "", "lines": []})


def assets_extra_outputs(path):
    """Extra files written next to `path` ([{kind, path, width, height, ...}]); for core's --json."""
    return list(ASSET_RESULTS.get(str(path), {}).get("extra_outputs", []))


def assets_warnings(path):
    return list(ASSET_RESULTS.get(str(path), {}).get("warnings", []))


def a_say(args, text):
    """Result line on stdout (stderr when core's --json owns stdout)."""
    print(text, file=sys.stderr if getattr(args, "json", False) else sys.stdout, flush=True)


def a_warn(args, msg, path=None):
    if path is not None:
        _res(path)["warnings"].append(msg)
    if not getattr(args, "quiet", False):
        print(f"codex-image: warning: {msg}", file=sys.stderr)


def im_cmd(tool="convert"):
    """argv prefix for an ImageMagick tool (IM7 `magick [tool]`, IM6 `convert`/`identify`/`montage`), or None."""
    if shutil.which("magick"):
        return ["magick"] if tool == "convert" else ["magick", tool]
    return [shutil.which(tool)] if shutil.which(tool) else None


def have_magick():
    return im_cmd() is not None


def need_magick(what):
    if not have_magick():
        die(f"{what} needs ImageMagick (apt/brew install imagemagick)")


def im_run(*args, tool="convert", binary=False, timeout=180):
    cmd = im_cmd(tool)
    if not cmd:
        raise RuntimeError("ImageMagick not found")
    r = subprocess.run([*cmd, *map(str, args)], capture_output=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode(errors="replace").strip()[:300] or f"{tool} failed")
    return r.stdout if binary else r.stdout.decode(errors="replace")


def image_dims(path):
    """(w, h) of the first frame via ImageMagick, or None."""
    try:
        w, h = im_run("-format", "%w %h", f"{path}[0]", tool="identify").split()
        return int(w), int(h)
    except Exception:
        return None


def im_write(src, dst, *ops):
    """Run ops on src and write dst; JPEG gets flattened on white, lossy formats get a quality."""
    dst = Path(dst)
    ext = dst.suffix.lower()
    flat = ["-background", "white", "-alpha", "remove"] if ext in (".jpg", ".jpeg") else []
    q = ["-quality", "92"] if ext in (".jpg", ".jpeg", ".webp") else []
    im_run(f"{src}[0]", *ops, *flat, *q, dst)


# ---------- assets: presets ----------

SAFE_AREA = "Keep the key subject and any text inside the central 80% of the frame."
PRESETS = {
    "og": {"size": (1200, 630), "note": "Open Graph / link preview"},
    "x-card": {"size": (1200, 675), "note": "X (Twitter) summary card, 16:9"},
    "linkedin": {"size": (1200, 627), "note": "LinkedIn share image"},
    "github-social": {"size": (1280, 640), "note": "GitHub social preview, 2:1"},
    "ig-post": {"size": (1080, 1350), "note": "Instagram portrait post, 4:5"},
    "ig-square": {"size": (1080, 1080), "note": "Instagram square post"},
    "story": {"size": (1080, 1920), "note": "Stories / Reels / TikTok, 9:16"},
    "yt-thumb": {"size": (1280, 720), "note": "YouTube thumbnail, 16:9"},
    "slide": {"size": (1920, 1080), "note": "presentation slide, 16:9"},
    "app-icon": {"size": (1024, 1024), "note": "app store icon",
                 "extra": "App icon: one bold centered glyph, no text, full-bleed square, no rounded-corner mask."},
    "favicon": {"size": (512, 512), "note": "favicon / small mark",
                "extra": "Simple bold silhouette that reads at 16 px, no text."},
    "a4-portrait": {"size": None, "aspect": "707:1000", "note": "A4 portrait page, aspect 1:1.414 (no exact size)"},
}


def get_preset(name):
    p = PRESETS.get((name or "").lower())
    if not p:
        die(f"unknown preset {name!r}; available: {', '.join(PRESETS)} (see --presets)")
    return p


def list_presets(as_json=False):
    if as_json:
        print(json.dumps([{"name": k, "width": v["size"][0] if v["size"] else None,
                           "height": v["size"][1] if v["size"] else None, "aspect": v.get("aspect"),
                           "note": v["note"]} for k, v in PRESETS.items()]))
        return
    for k, v in PRESETS.items():
        dims = f"{v['size'][0]}x{v['size'][1]}" if v["size"] else "1:1.414"
        print(f"{k:<14}{dims:<11}{v['note']}")


def parse_exports(text):
    """'ig-square,1200x630,story' -> [(label, (w, h))] or [(label, Fraction)] for ratio-only presets."""
    out = []
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\d{1,5})[xX](\d{1,5})", part)
        if m:
            w, h = int(m.group(1)), int(m.group(2))
            if not (w and h):
                die(f"bad --export size {part!r}")
            out.append((part.lower(), (w, h)))
        else:
            p = get_preset(part)
            out.append((part.lower(), p["size"] or parse_ratio(p["aspect"])))
    if not out:
        die("--export needs a comma list of WxH sizes and/or preset names")
    return out


def export_dims(spec, src_dims):
    """Concrete (w, h) for one export spec given the source (w, h); ratio specs take the largest crop."""
    if isinstance(spec, tuple):
        return spec
    sw, sh = src_dims
    if Fraction(sw, sh) > spec:
        return int(sh * spec), sh
    return sw, int(sw / spec)


# ---------- assets: project style lock ----------
# `.codex-image.json`, found by walking up from the current directory (stops after $HOME or at the filesystem
# root). Disabled with --no-style. Every key is optional:
#   {
#     "style":      "text block appended to every prompt",
#     "palette":    ["#0b1020", "#ff5a36"],       # appended as "Palette: #0b1020, #ff5a36"
#     "references": ["brand/ref1.png"],           # added as -i inputs (paths relative to this file) with a role line
#                                                 #   "Image N: brand style reference - palette, texture and mood only, not content"
#     "output_dir": "art",                        # relative -o paths are placed here (relative to this file)
#     "defaults":   {"aspect": "16:9", "preset": "og"}   # used only when -a/-s/--preset are all absent
#   }

STYLE_FILE = ".codex-image.json"


def find_style_file(start=None):
    cur = Path(start or Path.cwd()).resolve()
    home = Path.home().resolve()
    while True:
        f = cur / STYLE_FILE
        if f.is_file():
            return f
        if cur == home or cur.parent == cur:
            return None
        cur = cur.parent


def apply_style_lock(prompt, args):
    """-> (prompt, extra_inputs, notes). Appends style/palette/reference lines and applies defaults and output_dir
    onto `args` (aspect/preset/output). `extra_inputs` are the reference paths to add to args.image."""
    if getattr(args, "no_style", False):
        return prompt, [], []
    f = find_style_file()
    if not f:
        return prompt, [], []
    try:
        cfg = json.loads(f.read_text())
        if not isinstance(cfg, dict):
            raise ValueError("top level must be an object")
    except Exception as e:
        die(f"{f}: {e}")
    notes, used = [], []
    base = f.parent
    style = cfg.get("style")
    if isinstance(style, str) and style.strip():
        prompt += f"\n\n{style.strip()}"
        used.append("style")
    palette = [c for c in (cfg.get("palette") or []) if isinstance(c, str) and c.strip()]
    if palette:
        prompt += f"\n\nPalette: {', '.join(palette)}."
        used.append("palette")
    extra, roles = [], []
    n0 = len(getattr(args, "image", []) or [])
    for ref in cfg.get("references") or []:
        spec = str(ref)
        if not spec.startswith(("http://", "https://", "data:")):
            p = Path(spec).expanduser()
            p = p if p.is_absolute() else base / p
            if not p.is_file():
                notes.append(f"style reference not found, skipped: {p}")
                continue
            spec = str(p)
        extra.append(spec)
        roles.append(f"Image {n0 + len(extra)}: brand style reference - palette, texture and mood only, not content.")
    if roles:
        prompt += "\n\n" + "\n".join(roles)
        used.append(f"{len(roles)} reference{'s' if len(roles) != 1 else ''}")
    d = cfg.get("defaults") or {}
    if isinstance(d, dict) and not (getattr(args, "aspect", None) or getattr(args, "size", None)
                                    or getattr(args, "preset", None)):
        if d.get("preset"):
            args.preset = str(d["preset"])
            used.append(f"default preset {d['preset']}")
        elif d.get("aspect"):
            args.aspect = str(d["aspect"])
            used.append(f"default aspect {d['aspect']}")
    od = cfg.get("output_dir")
    if od and getattr(args, "output", None) and not Path(args.output).expanduser().is_absolute():
        odp = Path(str(od)).expanduser()
        odp = odp if odp.is_absolute() else base / odp
        args.output = str(odp / args.output)
        used.append(f"output_dir {od}")
    notes.insert(0, f"style lock {f}: {', '.join(used) or 'no applicable keys'}")
    return prompt, extra, notes


# ---------- assets: prepare (style lock + preset + export prompt line) ----------

def assets_prepare(args, prompt):
    """Apply the style lock, resolve --preset into args.size/args.aspect and add the preset/export prompt lines.
    -> (prompt, notes). Call before the aspect/size block of main(); mutates args.image/size/aspect/output."""
    user_geometry = bool(args.aspect or args.size)
    if args.preset and user_geometry:
        die("--preset conflicts with -s/--size and -a/--aspect; use one or the other")
    prompt, extra, notes = apply_style_lock(prompt, args)
    args.image = list(args.image) + extra
    if args.preset:
        if user_geometry:  # a style-lock default preset must not override explicit -a/-s
            args.preset = None
        else:
            p = get_preset(args.preset)
            if p["size"]:
                args.size = f"{p['size'][0]}x{p['size'][1]}"
            else:
                args.aspect = p["aspect"]
            prompt += f"\n\n{SAFE_AREA}"
            if p.get("extra"):
                prompt += f" {p['extra']}"
    if args.export:
        prompt += ("\n\nCompose with the subject centred and generous margin on every side so the image can be "
                   "cropped to several formats.")
    return prompt, notes


def assets_precheck(args, targets):
    """Validate asset flags before any quota is spent (needs-ImageMagick, bad lists, would-overwrite)."""
    if args.export:
        need_magick("--export")
        specs = parse_exports(args.export)
        if not args.force:
            for t in targets:
                for label, spec in specs:
                    if isinstance(spec, tuple):
                        p = t.with_name(f"{t.stem}-{spec[0]}x{spec[1]}{t.suffix}")
                        if p.exists():
                            die(f"{p} exists (use --force)")
    if args.web:
        need_magick("--web")
    if args.icon_set:
        need_magick("--icon-set")
        if len(targets) > 1:
            die("--icon-set needs a single image (-n 1)")
        if not args.force:
            d = Path(args.icon_set).expanduser()
            clash = [n for n in ICON_FILES if (d / n).exists()]
            if clash:
                die(f"{d / clash[0]} exists (use --force)")
    if args.transparent and not have_magick():
        pass  # remove_key's own error path explains this
    if args.expect_text and not shutil.which("tesseract"):
        print("codex-image: warning: tesseract not installed; --expect-text will report text=unverified",
              file=sys.stderr)


# ---------- assets: per-image derivatives (exports, web, icon set, OCR, halo) ----------

ICON_FILES = ["favicon.ico", "favicon-16x16.png", "favicon-32x32.png", "apple-touch-icon.png", "icon-192.png",
              "icon-512.png", "site.webmanifest"]


def assets_keep_path(args):
    """Temp path for the un-resized (but keyed) source when exports need more pixels than the final crop."""
    if not args.export:
        return None
    d = CACHE / "tmp"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"src-{uuid.uuid4().hex[:8]}.png"


def _extra(path, kind, out, **kw):
    dims = image_dims(out)
    rec = {"kind": kind, "path": str(out), "width": dims[0] if dims else None,
           "height": dims[1] if dims else None, **kw}
    _res(path)["extra_outputs"].append(rec)
    d = f"{dims[0]}x{dims[1]}" if dims else "?"
    return rec, d


def assets_derive(target, keep, args):
    """Everything that follows one finished image. Failures here warn; they never fail the generation."""
    target = Path(target)
    steps = []
    if args.export:
        steps.append(lambda: do_exports(target, keep, args))
    if args.web:
        steps.append(lambda: do_web(target, args))
    if args.icon_set:
        steps.append(lambda: do_icon_set(target, args))
    if args.transparent:
        steps.append(lambda: do_halo(target, args))
    if args.expect_text:
        steps.append(lambda: do_expect_text(target, args))
    try:
        for step in steps:
            try:
                step()
            except SystemExit:
                raise
            except Exception as e:
                a_warn(args, f"{getattr(step, '__name__', 'asset step')} failed: {e}", target)
    finally:
        if keep and Path(keep).exists():
            Path(keep).unlink()


def assets_suffix(path):
    return _res(path)["suffix"] if str(path) in ASSET_RESULTS else ""


def assets_emit(args, path):
    for line in ASSET_RESULTS.get(str(path), {}).get("lines", []):
        a_say(args, line)


def do_exports(target, keep, args):
    src = keep if keep and Path(keep).exists() else target
    sdims = image_dims(src)
    if not sdims:
        raise RuntimeError("cannot read source size")
    r = _res(target)
    for label, spec in parse_exports(args.export):
        w, h = export_dims(spec, sdims)
        dst = target.with_name(f"{target.stem}-{w}x{h}{target.suffix}")
        if isinstance(spec, tuple):
            im_write(src, dst, "-background", "none", "-resize", f"{w}x{h}^", "-gravity", args.gravity,
                     "-extent", f"{w}x{h}")
        else:
            im_write(src, dst, "-gravity", args.gravity, "-crop", f"{w}x{h}+0+0", "+repage")
        _, d = _extra(target, "export", dst, name=label)
        r["lines"].append(f"{dst}  {d}  export={label}")


def web_widths(src_w):
    ws = [w for w in (480, 960, 1600) if w <= src_w]
    return ws or [src_w]


def avif_supported():
    try:
        out = im_run("-list", "format", tool="identify")
        return any(l.split()[:1] == ["AVIF"] and "rw" in (l.split() + ["", ""])[2] for l in out.splitlines())
    except Exception:
        return False


def picture_snippet(name, widths, has_avif, src_w, src_h, alt):
    import html as _html
    stem = Path(name).stem
    sizes = f"(max-width: {widths[-1]}px) 100vw, {widths[-1]}px"

    def srcset(ext):
        return ", ".join(f"{stem}-{w}w.{ext} {w}w" for w in widths)
    lines = ["<picture>"]
    if has_avif:
        lines.append(f'  <source type="image/avif" srcset="{srcset("avif")}" sizes="{sizes}">')
    lines.append(f'  <source type="image/webp" srcset="{srcset("webp")}" sizes="{sizes}">')
    lines.append(f'  <img src="{_html.escape(name)}" width="{src_w}" height="{src_h}" loading="lazy" '
                 f'decoding="async" alt="{_html.escape(alt or "TODO: describe this image", quote=True)}">')
    lines.append("</picture>")
    return "\n".join(lines)


def do_web(target, args):
    sdims = image_dims(target)
    if not sdims:
        raise RuntimeError("cannot read output size")
    widths = web_widths(sdims[0])
    avif = avif_supported()
    r = _res(target)
    for w in widths:
        for ext, q in (("webp", "82"), ("avif", "55")):
            if ext == "avif" and not avif:
                continue
            dst = target.with_name(f"{target.stem}-{w}w.{ext}")
            im_run(f"{target}[0]", "-resize", f"{w}x", "-quality", q, dst)
            _, d = _extra(target, "web", dst, format=ext)
            r["lines"].append(f"{dst}  {d}  web={ext}")
    if not args.alt:
        a_warn(args, "--web without --alt: add alt text (the snippet carries a TODO placeholder)", target)
    snippet = picture_snippet(target.name, widths, avif, sdims[0], sdims[1], args.alt)
    html_path = target.with_suffix(".html")
    if html_path.exists() and not args.force:
        a_warn(args, f"{html_path} exists; snippet not saved (use --force)", target)
    else:
        html_path.write_text(snippet + "\n")
        _extra(target, "html", html_path)
        r["lines"].append(f"{html_path}  snippet=saved")
    r["lines"].append(snippet)


def do_icon_set(target, args):
    d = Path(args.icon_set).expanduser().resolve()
    d.mkdir(parents=True, exist_ok=True)
    dims = image_dims(target)
    if not dims:
        raise RuntimeError("cannot read output size")
    m = min(dims)
    sq = ["-gravity", "center", "-crop", f"{m}x{m}+0+0", "+repage"]
    r = _res(target)
    for name, size, flat in (("favicon-16x16.png", 16, False), ("favicon-32x32.png", 32, False),
                             ("apple-touch-icon.png", 180, True), ("icon-192.png", 192, False),
                             ("icon-512.png", 512, False)):
        im_run(f"{target}[0]", *sq, "-filter", "Lanczos", "-resize", f"{size}x{size}",
               *(["-background", "white", "-alpha", "remove", "-alpha", "off"] if flat else []), d / name)
        _extra(target, "icon", d / name)
    im_run(f"{target}[0]", *sq, "-filter", "Lanczos", "-define", "icon:auto-resize=48,32,16", d / "favicon.ico")
    _extra(target, "icon", d / "favicon.ico")
    nm = target.stem
    (d / "site.webmanifest").write_text(json.dumps({
        "name": nm, "short_name": nm[:12], "display": "standalone", "theme_color": "#ffffff",
        "background_color": "#ffffff",
        "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}]}, indent=2) + "\n")
    _extra(target, "icon", d / "site.webmanifest")
    r["lines"].append(f"{d}  icon-set  files={len(ICON_FILES)}")
    r["lines"] += ['<link rel="icon" href="/favicon.ico" sizes="48x48">',
                   '<link rel="icon" type="image/png" sizes="32x32" href="/favicon-32x32.png">',
                   '<link rel="icon" type="image/png" sizes="16x16" href="/favicon-16x16.png">',
                   '<link rel="apple-touch-icon" href="/apple-touch-icon.png">',
                   '<link rel="manifest" href="/site.webmanifest">']


# ---------- assets: halo check, OCR check ----------

def halo_share(rgba, w, h, key):
    """Share of edge pixels (alpha>0 and touching transparency or semi-transparent) tinted like the key colour.
    `rgba` is raw 8-bit RGBA, row-major. -> (percent, edge_pixel_count)."""
    kr, kg, kb = key
    hi = [i for i, v in enumerate(key) if v >= 128]
    lo = [i for i, v in enumerate(key) if v < 128]

    def tinted(px):
        if hi and lo:
            return min(px[i] for i in hi) - max(px[i] for i in lo) > 40
        if not lo:
            return min(px) > 215
        return max(px) < 40

    edge = hit = 0
    for y in range(h):
        row = y * w * 4
        for x in range(w):
            o = row + x * 4
            a = rgba[o + 3]
            if a == 0:
                continue
            is_edge = a < 250
            if not is_edge:
                for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                    if 0 <= nx < w and 0 <= ny < h and rgba[(ny * w + nx) * 4 + 3] < 10:
                        is_edge = True
                        break
            if is_edge:
                edge += 1
                if tinted((rgba[o], rgba[o + 1], rgba[o + 2])):
                    hit += 1
    return (100.0 * hit / edge if edge else 0.0), edge


def parse_hex(c):
    c = c.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def do_halo(target, args):
    if not have_magick():
        return
    if (target.suffix or ".png").lower() in (".jpg", ".jpeg"):
        return
    spec = "1000x1000>"
    w, h = (int(v) for v in im_run(f"{target}[0]", "-resize", spec, "-format", "%w %h", "info:").split())
    rgba = im_run(f"{target}[0]", "-resize", spec, "-depth", "8", "rgba:-", binary=True)
    if len(rgba) != w * h * 4:
        return
    key = parse_hex(args.key_color)
    pct, edge = halo_share(rgba, w, h, key)
    if edge and pct > 1.0:
        alt = "#ff00ff" if (key[1] > key[0] and key[1] > key[2]) else "#00ff00"  # green key -> magenta, else green
        if alt == args.key_color.lower():
            alt = "#0000ff"
        a_warn(args, f"halo: {pct:.1f}% key-coloured edge pixels; try --key-color '{alt}'", target)


def ocr_text(path):
    """Concatenated tesseract output over two page-segmentation modes; None when tesseract is missing."""
    exe = shutil.which("tesseract")
    if not exe:
        return None
    src = Path(path)
    tmp = None
    if have_magick():
        tmp = Path(tempfile.mkdtemp(prefix="codex-image-ocr-"))
        flat = tmp / "ocr.png"
        try:
            im_run(f"{path}[0]", "-background", "white", "-alpha", "remove", "-alpha", "off", flat)
            src = flat
        except Exception:
            pass
    try:
        text = ""
        for psm in ("3", "11"):
            r = subprocess.run([exe, str(src), "stdout", "--psm", psm], capture_output=True, text=True, timeout=120)
            text += "\n" + r.stdout
        return text
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def norm_text(s):
    return re.sub(r"\s+", "", s.casefold())


def check_expected_text(ocr, expected):
    """-> 'ok' or 'MISSING "x" (ocr: "...")' (each missing string); case/whitespace-insensitive, accents kept."""
    if ocr is None:
        return "unverified (tesseract not installed)"
    flat = norm_text(ocr)
    seen = re.sub(r"\s+", " ", ocr).strip()[:100]
    missing = [e for e in expected if norm_text(e) not in flat]
    if not missing:
        return "ok"
    return " ".join(f'MISSING "{m}" (ocr: "{seen}")' for m in missing)


def do_expect_text(target, args):
    res = check_expected_text(ocr_text(target) if shutil.which("tesseract") else None, args.expect_text)
    _res(target)["suffix"] += f"  text={res}"
    if res != "ok":
        a_warn(args, f"text check: {res}", target)


# ---------- assets: contact sheet ----------

def _sheet_font():
    try:
        out = subprocess.run(["fc-match", "-f", "%{file}", "sans:bold"], capture_output=True, text=True, timeout=5).stdout
        if out and Path(out).is_file():
            return out
    except Exception:
        pass
    for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/System/Library/Fonts/Helvetica.ttc",
              "C:/Windows/Fonts/arialbd.ttf"):
        if Path(f).is_file():
            return f
    return None


def contact_sheet(items):
    """items: [(label, path)] -> JPEG path (<= 1024 px wide) in the cache, or None (no ImageMagick / failure)."""
    if len(items) < 2 or not im_cmd("montage"):
        return None
    cols = len(items) if len(items) <= 3 else (2 if len(items) == 4 else 3 if len(items) <= 6 else 4)
    tile = (1024 - 16 * cols) // cols
    key = hashlib.sha1("|".join(f"{p}:{Path(p).stat().st_mtime_ns}" for _, p in items).encode()).hexdigest()[:8]
    dst = CACHE / "sheets" / f"sheet-{key}.jpg"
    dst.parent.mkdir(parents=True, exist_ok=True)
    font = _sheet_font()
    base = ["-background", "#15161a", "-fill", "white", "-pointsize", "26", "-geometry", f"{tile}x{tile}+8+8",
            "-tile", f"{cols}x", *(["-font", font] if font else [])]
    labelled = [x for label, p in items for x in ("-label", str(label), f"{p}[0]")]
    plain = [f"{p}[0]" for _, p in items]
    for seq in (labelled, plain):  # no usable font -> retry without labels
        try:
            im_run(*base, *seq, "-resize", "1024x>", "-quality", "82", dst, tool="montage")
            return dst
        except Exception:
            continue
    return None


def assets_finish(args, targets):
    """After all variants: contact sheet line for -n > 1."""
    done = [(i, t) for i, t in enumerate(targets, 1) if t.exists()]
    if len(targets) > 1 and len(done) > 1:
        sheet = contact_sheet(done)
        if sheet:
            a_say(args, f"sheet  {sheet}")
            for _, t in done:
                _res(t)["extra_outputs"].append({"kind": "sheet", "path": str(sheet)})
            return sheet
    return None


# ---------- assets: --inspect ----------

THIRDS = {"top-left": (0, 0), "top": (1, 0), "top-right": (2, 0), "left": (0, 1), "center": (1, 1),
          "right": (2, 1), "bottom-left": (0, 2), "bottom": (1, 2), "bottom-right": (2, 2)}


def parse_region(region, w, h):
    """-> (name, (x, y, cw, ch)). Names are thirds of the image; otherwise 'x,y,w,h' in pixels."""
    if not region:
        return "full", (0, 0, w, h)
    r = region.strip().lower()
    if r in THIRDS:
        cx, cy = THIRDS[r]
        xs = [0, w // 3, 2 * w // 3, w]
        ys = [0, h // 3, 2 * h // 3, h]
        return r, (xs[cx], ys[cy], xs[cx + 1] - xs[cx], ys[cy + 1] - ys[cy])
    m = re.fullmatch(r"(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", r)
    if not m:
        die(f"bad --region {region!r}: use {'|'.join(THIRDS)} or x,y,w,h in pixels")
    x, y, cw, ch = (int(v) for v in m.groups())
    if cw <= 0 or ch <= 0 or x >= w or y >= h:
        die(f"--region {region} is outside the {w}x{h} image")
    return "box", (x, y, min(cw, w - x), min(ch, h - y))


def inspect_image(file, region=None):
    """Write a crop of `file` for close inspection. -> (path, name, (x, y, w, h), (W, H)). No network."""
    p = Path(file).expanduser()
    if not p.is_file():
        die(f"image not found: {file}")
    if not have_magick():
        die("--inspect needs ImageMagick (apt/brew install imagemagick)")
    dims = image_dims(p)
    if not dims:
        die(f"cannot read {file}")
    name, (x, y, cw, ch) = parse_region(region, *dims)
    tag = f"{x}_{y}_{cw}_{ch}"
    digest = hashlib.sha1(f"{p.resolve()}:{p.stat().st_mtime_ns}:{tag}".encode()).hexdigest()[:8]
    dst = CACHE / "inspect" / f"{p.stem}-{name}-{digest}.png"
    dst.parent.mkdir(parents=True, exist_ok=True)
    im_run(f"{p}[0]", "-crop", f"{cw}x{ch}+{x}+{y}", "+repage", "-resize", "1024x1024>", dst)
    return dst, name, (x, y, cw, ch), dims


# ---------- assets: gallery ----------

GALLERY_CAP = 300


def read_history(limit=None):
    f = CACHE / "history.jsonl"
    recs = []
    if f.is_file():
        for line in f.read_text(errors="replace").splitlines():
            try:
                r = json.loads(line)
                if isinstance(r, dict):
                    recs.append(r)
            except ValueError:
                continue
    recs.reverse()  # newest first by file order, then by timestamp (stable)
    recs.sort(key=lambda r: _parse_ts(r.get("ts")) or datetime.min, reverse=True)
    return recs[:limit] if limit else recs


def _data_url(path):
    return "data:image/jpeg;base64," + base64.b64encode(Path(path).read_bytes()).decode()


def gallery_thumb(rec):
    """Data URL for one history record: cached preview, else the file via ImageMagick (384 px), else None."""
    out = rec.get("out")
    src = None
    pv = rec.get("preview")
    if pv and Path(pv).is_file():
        src = Path(pv)
    elif out:
        stem = Path(out).stem
        cands = sorted((CACHE / "previews").glob(f"{glob_escape(stem)}-*.jpg"), key=lambda p: p.stat().st_mtime) \
            if (CACHE / "previews").is_dir() else []
        if cands:
            src = cands[-1]
        elif Path(out).is_file():
            src = Path(out)
    if not src:
        return None
    try:
        if have_magick():
            key = hashlib.sha1(f"{src}:{src.stat().st_mtime_ns}".encode()).hexdigest()[:12]
            th = CACHE / "thumbs" / f"{key}.jpg"
            if not th.is_file():
                th.parent.mkdir(parents=True, exist_ok=True)
                im_run(f"{src}[0]", "-background", "#d8d8d8", "-alpha", "remove", "-resize", "384x384>",
                       "-quality", "72", "-strip", th)
            return _data_url(th)
        if src.suffix.lower() in (".jpg", ".jpeg"):
            return _data_url(src)
    except Exception:
        pass
    return None


def glob_escape(s):
    import glob as _glob
    return _glob.escape(s)


def _parse_ts(ts):
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


GALLERY_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>codex-image gallery</title>
<style>
:root{color-scheme:light dark;--bg:#f6f5f2;--panel:#fff;--ink:#17181c;--muted:#6b6e76;--line:#e4e2dc;--accent:#d9480f;
--accent-soft:#fdeee6;--thumb:#e9e7e1;--shadow:0 1px 2px rgba(20,20,30,.06),0 8px 24px -12px rgba(20,20,30,.18);
--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
@media (prefers-color-scheme:dark){:root{--bg:#0f1013;--panel:#17181d;--ink:#ecebe8;--muted:#8b8e97;--line:#262830;
--accent:#ff8a4c;--accent-soft:#2a1b13;--thumb:#101115;--shadow:0 1px 2px rgba(0,0,0,.4),0 10px 28px -14px rgba(0,0,0,.7)}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,sans-serif}
header{position:sticky;top:0;z-index:5;background:color-mix(in srgb,var(--bg) 86%,transparent);backdrop-filter:blur(12px);
border-bottom:1px solid var(--line)}
.bar{max-width:1480px;margin:0 auto;padding:14px 24px;display:flex;gap:18px;align-items:center;flex-wrap:wrap}
.brand{font-weight:700;letter-spacing:-.01em;font-size:17px;display:flex;align-items:center;gap:9px}
.brand i{width:12px;height:12px;border-radius:4px;background:var(--accent);display:inline-block;transform:rotate(12deg)}
.count{color:var(--muted);font-size:13px;font-variant-numeric:tabular-nums}
.search{flex:1;min-width:220px;max-width:560px;margin-left:auto;position:relative}
.search input{width:100%;font:inherit;padding:9px 40px 9px 14px;border-radius:10px;border:1px solid var(--line);
background:var(--panel);color:var(--ink);outline:none;transition:border-color .15s,box-shadow .15s}
.search input:focus{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.search kbd{position:absolute;right:10px;top:50%;transform:translateY(-50%);font:12px var(--mono);color:var(--muted);
border:1px solid var(--line);border-radius:5px;padding:0 6px;background:var(--bg)}
main{max-width:1480px;margin:0 auto;padding:6px 24px 80px}
.day{margin-top:30px}
.day h2{font-size:12px;letter-spacing:.09em;text-transform:uppercase;color:var(--muted);margin:0 0 12px;font-weight:650;
display:flex;align-items:center;gap:10px}
.day h2::after{content:"";flex:1;height:1px;background:var(--line)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:18px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;overflow:hidden;display:flex;flex-direction:column;
box-shadow:var(--shadow);transition:transform .15s ease,border-color .15s}
.card:hover{transform:translateY(-2px);border-color:color-mix(in srgb,var(--accent) 40%,var(--line))}
.thumb{display:block;position:relative;overflow:hidden;aspect-ratio:4/3;background:var(--thumb);
background-image:linear-gradient(45deg,rgba(128,128,128,.07) 25%,transparent 25%,transparent 75%,rgba(128,128,128,.07) 75%),
linear-gradient(45deg,rgba(128,128,128,.07) 25%,transparent 25%,transparent 75%,rgba(128,128,128,.07) 75%);
background-size:16px 16px;background-position:0 0,8px 8px;text-decoration:none}
.thumb img{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;display:block}
.ph{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:var(--muted);font-size:13px}
.body{padding:12px 14px 14px;display:flex;flex-direction:column;gap:9px;flex:1}
.meta{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;font-size:12.5px;color:var(--muted);font-variant-numeric:tabular-nums}
.meta b{color:var(--ink);font-weight:600}
.badge{font-size:11px;font-weight:650;padding:1px 8px;border-radius:99px;background:var(--accent-soft);color:var(--accent);
text-transform:uppercase;letter-spacing:.04em}
.badge.err{background:#fde8e8;color:#b42318}
@media (prefers-color-scheme:dark){.badge.err{background:#3a1616;color:#ff9b91}}
.prompt{margin:0;font-size:13.5px;line-height:1.5;display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;
overflow:hidden;cursor:pointer;word-break:break-word}
.prompt.open{display:block;-webkit-line-clamp:unset}
.path{font:11.5px var(--mono);color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;direction:rtl;text-align:left}
.path span{direction:ltr;unicode-bidi:embed}
.actions{display:flex;gap:8px;margin-top:auto;padding-top:2px}
button{font:inherit;font-size:12.5px;font-weight:600;padding:6px 11px;border-radius:8px;border:1px solid var(--line);
background:var(--bg);color:var(--ink);cursor:pointer;transition:background .12s,border-color .12s,color .12s}
button:hover{border-color:var(--accent);color:var(--accent)}
button.done{background:var(--accent);border-color:var(--accent);color:#fff}
.missing .thumb img{opacity:.55;filter:grayscale(.6)}
.empty{display:none;text-align:center;color:var(--muted);padding:90px 0}
.empty.show{display:block}
.note{color:var(--muted);font-size:12.5px;margin-top:40px;text-align:center}
</style>
</head>
<body>
<header><div class="bar">
<div class="brand"><i></i>codex-image</div>
<div class="count" id="count"></div>
<label class="search"><input id="q" type="search" placeholder="Search prompts and paths" autocomplete="off" aria-label="Search"><kbd>/</kbd></label>
</div></header>
<main>
__DAYS__
<div class="empty" id="empty">No images match that search.</div>
<p class="note">__NOTE__</p>
</main>
<script>
const q=document.getElementById('q'),cards=[...document.querySelectorAll('.card')],days=[...document.querySelectorAll('.day')],
count=document.getElementById('count'),empty=document.getElementById('empty');
function filter(){const t=q.value.trim().toLowerCase().split(/\\s+/).filter(Boolean);let n=0;
cards.forEach(c=>{const ok=t.every(w=>c.dataset.q.includes(w));c.hidden=!ok;if(ok)n++});
days.forEach(d=>{d.hidden=!d.querySelector('.card:not([hidden])')});
count.textContent=n===cards.length?cards.length+' images':n+' of '+cards.length+' images';empty.classList.toggle('show',n===0)}
q.addEventListener('input',filter);filter();
addEventListener('keydown',e=>{if(e.key==='/'&&document.activeElement!==q){e.preventDefault();q.focus()}
else if(e.key==='Escape'&&document.activeElement===q){q.value='';filter();q.blur()}});
async function copy(text,btn){try{await navigator.clipboard.writeText(text)}catch(_){const a=document.createElement('textarea');
a.value=text;document.body.appendChild(a);a.select();document.execCommand('copy');a.remove()}
const old=btn.textContent;btn.textContent='Copied';btn.classList.add('done');setTimeout(()=>{btn.textContent=old;btn.classList.remove('done')},1100)}
document.addEventListener('click',e=>{const b=e.target.closest('button[data-copy]');
if(b){const c=b.closest('.card');copy(b.dataset.copy==='prompt'?c.querySelector('.prompt').textContent:c.dataset.path,b)}
const p=e.target.closest('.prompt');if(p)p.classList.toggle('open')});
</script>
</body>
</html>
"""


def _day_label(d, today):
    delta = (today - d.date()).days
    if delta == 0:
        return "Today"
    if delta == 1:
        return "Yesterday"
    return d.strftime("%A, %d %B %Y")


def build_gallery_html(recs, thumb=gallery_thumb, now=None):
    import html as H
    now = now or datetime.now()
    groups, order = {}, []
    for r in recs:
        ts = _parse_ts(r.get("ts"))
        key = ts.date().isoformat() if ts else "unknown"
        if key not in groups:
            groups[key] = (ts, [])
            order.append(key)
        groups[key][1].append((ts, r))
    parts = []
    for key in order:
        ts, items = groups[key]
        label = _day_label(ts, now.date() if hasattr(now, "date") else now) if ts else "Undated"
        cards = []
        for ts, r in items:
            out = str(r.get("out") or "")
            prompt = str(r.get("prompt") or "")
            exists = bool(out) and Path(out).is_file()
            th = thumb(r)
            img = (f'<img src="{th}" alt="" loading="lazy">' if th else '<span class="ph">no preview</span>')
            href = Path(out).as_uri() if exists else ""
            thumb_html = (f'<a class="thumb" href="{H.escape(href)}" target="_blank" rel="noopener">{img}</a>' if href
                          else f'<div class="thumb">{img}</div>')
            dims = r.get("final_size")
            sep = " <span>\u00b7</span> "
            times = "\u00d7"
            meta = [f"<b>{ts.strftime('%H:%M') if ts else '?'}</b>"]
            if isinstance(r.get("seconds"), (int, float)):
                meta.append(f"{r['seconds']:.0f}s")
            if dims and dims != "?":
                meta.append(H.escape(str(dims).replace("x", "×")))
            status = r.get("status")
            if status in ("cached", "error"):
                meta.append(f'<span class="badge{" err" if status == "error" else ""}">{status}</span>')
            if not exists and out:
                meta.append('<span class="badge err">file moved</span>')
            q = H.escape(f"{prompt} {out}".lower(), quote=True)
            cards.append(
                f'<article class="card{"" if exists else " missing"}" data-q="{q}" data-path="{H.escape(out, quote=True)}">'
                f'{thumb_html}<div class="body"><div class="meta">{" <span>·</span> ".join(meta)}</div>'
                f'<p class="prompt" title="Click to expand">{H.escape(prompt)}</p>'
                f'<div class="path" title="{H.escape(out, quote=True)}"><span>{H.escape(out)}</span></div>'
                f'<div class="actions"><button type="button" data-copy="prompt">Copy prompt</button>'
                f'<button type="button" data-copy="path">Copy path</button></div></div></article>')
        parts.append(f'<section class="day"><h2>{H.escape(label)}</h2><div class="grid">{"".join(cards)}</div></section>')
    note = f"{len(recs)} most recent generations from {CACHE / 'history.jsonl'}" if recs else \
        "No generations yet. Run codex-image to fill this page."
    return GALLERY_HTML.replace("__DAYS__", "\n".join(parts)).replace("__NOTE__", H.escape(note))


def write_gallery(out=None):
    dst = Path(out).expanduser() if out else CACHE / "gallery.html"
    dst.parent.mkdir(parents=True, exist_ok=True)
    recs = read_history(GALLERY_CAP)
    dst.write_text(build_gallery_html(recs), encoding="utf-8")
    return dst, len(recs)


# ---------- assets: MCP stdio server ----------

MCP_PROTOCOL = "2025-06-18"
MCP_TOOLS = [
    {"name": "generate_image",
     "description": "Generate or edit an image with codex-image (ChatGPT/Codex subscription, gpt-image-2). The prompt is "
                    "sent as written: describe subject, style, composition and any exact text. Returns file paths plus a "
                    "preview of each image.",
     "inputSchema": {"type": "object", "required": ["prompt", "output"], "properties": {
         "prompt": {"type": "string", "description": "Full image prompt."},
         "output": {"type": "string", "description": "Output path (.png/.jpg/.webp). -1, -2... are added when n > 1."},
         "aspect": {"type": "string", "description": "e.g. 16:9, 1:1, 9:16, 4:5, or square/landscape/portrait/wide/tall."},
         "size": {"type": "string", "description": "Exact final pixels WxH (cover-crops locally)."},
         "preset": {"type": "string", "description": "Format preset: og, x-card, linkedin, github-social, ig-post, "
                                                       "ig-square, story, yt-thumb, slide, app-icon, favicon, a4-portrait."},
         "n": {"type": "integer", "minimum": 1, "maximum": 8, "description": "Independent variants (default 1)."},
         "transparent": {"type": "boolean", "description": "Transparent background (chroma key removal)."},
         "images": {"type": "array", "items": {"type": "string"},
                    "description": "Input images (paths or URLs) for edits/references; label their roles in the prompt."}}}},
    {"name": "image_usage",
     "description": "Show the Codex usage window (plan, percent used, reset time) and the local generation ledger. "
                    "Costs no image.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "why_image",
     "description": "Show how an image made by codex-image was generated: prompt, flags, date, request id, parent chain.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}}}},
]


def mcp_log(msg):
    print(f"codex-image mcp: {msg}", file=sys.stderr, flush=True)


def mcp_run_cli(argv, stdin_text=None):
    """Run this script as a subprocess. -> (returncode, stdout, stderr). Replaced by a stub in tests."""
    r = subprocess.run([sys.executable, str(Path(__file__).resolve()), *argv], input=stdin_text,
                       capture_output=True, text=True, timeout=900)
    return r.returncode, r.stdout, r.stderr


def mcp_cli_args(name, a):
    """Tool name + arguments -> (argv, stdin_text). Raises ValueError on bad arguments."""
    if name == "generate_image":
        if not isinstance(a.get("prompt"), str) or not a["prompt"].strip():
            raise ValueError("'prompt' is required")
        if not isinstance(a.get("output"), str) or not a["output"].strip():
            raise ValueError("'output' is required")
        argv = ["-", "-o", a["output"], "--json"]  # prompt via stdin so a leading '-' can't be read as a flag
        for key, flag in (("aspect", "-a"), ("size", "-s"), ("preset", "--preset")):
            if a.get(key):
                argv += [flag, str(a[key])]
        if a.get("n") not in (None, 1):
            argv += ["-n", str(int(a["n"]))]
        if a.get("transparent"):
            argv.append("--transparent")
        for img in a.get("images") or []:
            argv += ["-i", str(img)]
        return argv, a["prompt"]
    if name == "image_usage":
        return ["--usage", "--json"], None
    if name == "why_image":
        if not isinstance(a.get("path"), str) or not a["path"].strip():
            raise ValueError("'path' is required")
        return ["--why", a["path"], "--json"], None
    raise ValueError(f"unknown tool: {name}")


def parse_json_lines(text):
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("{") or line.startswith("["):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def mcp_call_tool(name, arguments, runner=None):
    """-> MCP tools/call result dict ({content: [...], isError: bool})."""
    runner = runner or mcp_run_cli
    try:
        argv, stdin_text = mcp_cli_args(name, arguments or {})
    except ValueError as e:
        return {"content": [{"type": "text", "text": str(e)}], "isError": True}
    try:
        code, stdout, stderr = runner(argv, stdin_text)
    except Exception as e:
        return {"content": [{"type": "text", "text": f"could not run codex-image: {e}"}], "isError": True}
    objs = parse_json_lines(stdout)
    errors = [o for o in objs if isinstance(o, dict) and o.get("error")]
    content = []
    if objs:
        shown = objs[0] if len(objs) == 1 else objs
        text = json.dumps(shown, indent=2, ensure_ascii=False)
    else:
        text = (stdout.strip() or stderr.strip() or f"codex-image exited {code} with no output")[:2000]
    made = [o for o in objs if isinstance(o, dict) and o.get("path")]
    is_error = (code != 0 or bool(errors)) and not made  # exit 2 with some images made = partial success
    if errors:
        e = errors[0]
        text = f"{e.get('error')}: {e.get('message', '')}\nhint: {e.get('hint', '')}\nexit code {code}\n\n" + text
    elif code not in (0,):
        text += f"\n(exit code {code})"
    content.append({"type": "text", "text": text})
    for o in objs:
        pv = o.get("preview") if isinstance(o, dict) else None
        if pv and Path(pv).is_file():
            try:
                content.append({"type": "image", "data": base64.b64encode(Path(pv).read_bytes()).decode(),
                                "mimeType": "image/jpeg"})
            except OSError as e:
                mcp_log(f"preview unreadable: {e}")
    return {"content": content, "isError": is_error}


def mcp_handle(msg, runner=None):
    """One JSON-RPC message -> response dict, or None for notifications."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    is_note = "id" not in msg

    def ok(result):
        return None if is_note else {"jsonrpc": "2.0", "id": mid, "result": result}

    def err(code, text):
        return None if is_note else {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}
    if method == "initialize":
        return ok({"protocolVersion": MCP_PROTOCOL, "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "codex-image", "version": __version__}})
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": MCP_TOOLS})
    if method == "tools/call":
        name = params.get("name")
        if name not in {t["name"] for t in MCP_TOOLS}:
            return err(-32602, f"unknown tool: {name}")
        return ok(mcp_call_tool(name, params.get("arguments"), runner))
    return err(-32601, f"method not found: {method}")


def mcp_serve(stdin=None, stdout=None, runner=None):
    """JSON-RPC 2.0 over newline-delimited stdio. stdout carries protocol messages only; logs go to stderr."""
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    mcp_log(f"codex-image {__version__} ready")
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            try:
                if isinstance(msg, list):
                    resp = [r for r in (mcp_handle(m, runner) for m in msg) if r] or None
                else:
                    resp = mcp_handle(msg, runner)
            except Exception as e:  # never die on one bad request
                mcp_log(f"internal error: {e}")
                resp = {"jsonrpc": "2.0", "id": msg.get("id") if isinstance(msg, dict) else None,
                        "error": {"code": -32603, "message": f"internal error: {e}"}}
        if resp is not None:
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()


# ---------- assets: mode dispatch ----------

def assets_run_modes(args, ap):
    """Handle --presets / --inspect / --gallery / --mcp. -> True when a mode ran (caller returns)."""
    if args.presets:
        list_presets(getattr(args, "json", False))
        return True
    if args.inspect:
        dst, name, (x, y, w, h), (W, H) = inspect_image(args.inspect, args.region)
        dims = image_dims(dst)
        d = f"{dims[0]}x{dims[1]}" if dims else "?"
        if getattr(args, "json", False):
            print(json.dumps({"path": str(dst), "width": dims[0] if dims else None, "height": dims[1] if dims else None,
                              "region": name, "box": [x, y, w, h], "source_size": [W, H]}))
        else:
            print(f"{dst}  {d}  region={name} box={x},{y},{w},{h} of {W}x{H}")
        return True
    if args.gallery is not None:
        dst, n = write_gallery(args.gallery or None)
        print(f"{dst}  {n} images" if not getattr(args, "json", False) else json.dumps({"path": str(dst), "images": n}))
        return True
    if args.mcp:
        mcp_serve()
        return True
    return False



# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("prompt", nargs="?", help="full prompt, or '-' to read it from stdin")
    ap.add_argument("-o", "--output", help="output path (.png/.jpg/.webp); -1, -2… suffixes when -n > 1")
    ap.add_argument("-a", "--aspect", help="1:1, 16:9, 9:16, 4:5, 3:2, 21:9… or square/landscape/portrait/wide/tall")
    ap.add_argument("-s", "--size", help="exact final pixels WxH (implies the aspect; cover-crops/resizes locally)")
    ap.add_argument("-i", "--image", action="append", default=[],
                    help="input image: path, URL or data URL (repeatable, max 16). Switches to the edits endpoint")
    ap.add_argument("-n", type=int, default=1, help="independent variants, run in parallel (default 1, max 8)")
    ap.add_argument("--transparent", action="store_true",
                    help="generate on a flat chroma key and remove it (PNG/WebP alpha)")
    ap.add_argument("--key-color", default="#00ff00", help="chroma key for --transparent (use #ff00ff for green subjects)")
    ap.add_argument("--no-format-line", action="store_true", help="don't prepend the aspect line to the prompt")
    ap.add_argument("--force", action="store_true", help="overwrite existing outputs")
    ap.add_argument("--timeout", type=int, default=300, help="per-request seconds (default 300)")
    ap.add_argument("--doctor", action="store_true", help="check login, ImageMagick and the endpoint, then exit")
    # assets flags
    ap.add_argument("--preset", help="format preset (see --presets): sets size and a safe-area line; conflicts with -s/-a")
    ap.add_argument("--presets", action="store_true", help="list format presets, then exit")
    ap.add_argument("--export", help="extra crops from one generation: comma list of WxH and/or preset names")
    ap.add_argument("--gravity", default="center", choices=["north", "south", "east", "west", "center"],
                    help="crop gravity for --export (default center)")
    ap.add_argument("--web", action="store_true", help="write WebP/AVIF at 480/960/1600 px and print a <picture> snippet")
    ap.add_argument("--alt", help="alt text for the --web snippet")
    ap.add_argument("--icon-set", metavar="DIR", help="write favicon/apple-touch/PWA icons and site.webmanifest into DIR")
    ap.add_argument("--inspect", metavar="FILE", help="crop FILE for close inspection (no network), then exit")
    ap.add_argument("--region", help="with --inspect: top-left|top|top-right|left|center|right|bottom-left|bottom|"
                                     "bottom-right or x,y,w,h pixels")
    ap.add_argument("--no-style", action="store_true", help="ignore .codex-image.json")
    ap.add_argument("--expect-text", action="append", default=[], metavar="TEXT",
                    help="OCR the result (tesseract) and report text=ok|MISSING (repeatable)")
    ap.add_argument("--gallery", nargs="?", const="", metavar="OUT.html",
                    help="write an HTML gallery of the history (default ~/.cache/codex-image/gallery.html), then exit")
    ap.add_argument("--mcp", action="store_true", help="run as an MCP stdio server, then exit")
    ap.add_argument("--version", action="version", version=f"codex-image {__version__}")
    args = ap.parse_args()
    if assets_run_modes(args, ap):  # assets modes: --presets --inspect --gallery --mcp
        return
    if args.doctor:
        doctor()
    if args.prompt is None or not args.output:
        ap.error("PROMPT and -o/--output are required (or use --doctor)")

    prompt = sys.stdin.read().strip() if args.prompt == "-" else args.prompt.strip()
    if not prompt:
        die("empty prompt")
    prompt, style_notes = assets_prepare(args, prompt)  # assets: style lock, --preset, --export prompt line
    for note in style_notes:
        print(f"codex-image: {note}", file=sys.stderr)
    if not 1 <= args.n <= 8:
        die("-n must be 1..8")
    if len(args.image) > 16:
        die("at most 16 input images")

    exact = None
    ratio = None
    if args.size:
        try:
            w, h = (int(v) for v in args.size.lower().split("x"))
        except ValueError:
            die(f"bad --size {args.size} (want WxH)")
        exact, ratio = (w, h), Fraction(w, h)
        if args.aspect and parse_ratio(args.aspect) != ratio:
            die("--aspect and --size disagree; pass one")
    elif args.aspect:
        ratio = parse_ratio(args.aspect)

    final_prompt = prompt
    if ratio is not None and not args.no_format_line:
        final_prompt = f"Image format: {describe_ratio(ratio)} aspect ratio; compose for that frame.\n\n{prompt}"
    if args.transparent:
        final_prompt += (f"\n\nBackground: one perfectly flat, uniform solid {args.key_color.upper()} chroma-key color "
                         f"filling the whole canvas edge to edge; no gradient, floor, shadow, reflection or "
                         f"vignette on it; keep that color out of the subject; crisp clean subject edges; "
                         f"subject fully inside the frame with margin.")

    out = Path(args.output).expanduser().resolve()
    if args.transparent and out.suffix.lower() in (".jpg", ".jpeg"):
        die("--transparent needs .png or .webp output")
    targets = [out] if args.n == 1 else [out.with_name(f"{out.stem}-{i}{out.suffix}") for i in range(1, args.n + 1)]
    if not args.force:
        for t in targets:
            if t.exists():
                die(f"{t} exists (use --force or a new name like {t.stem}-v2{t.suffix})")
    assets_precheck(args, targets)  # assets: validate --export/--web/--icon-set before spending quota
    out.parent.mkdir(parents=True, exist_ok=True)

    images = [to_data_url(s) for s in args.image]
    size = api_size(ratio) if ratio is not None else "1024x1024"
    access_token()  # fail fast on auth before spawning workers

    def run(target):
        t0 = time.time()
        payload = call_api(final_prompt, size, images, args.timeout)
        items = payload.get("data") or []
        b64 = items[0].get("b64_json") if items and isinstance(items[0], dict) else None
        if not b64:
            raise RuntimeError("response had no image data")
        raw = base64.b64decode(b64)
        keep = assets_keep_path(args)
        finalize(raw, target, exact, args.transparent, args.key_color, keep=keep)
        assets_derive(target, keep, args)  # assets: exports, web, icon set, halo, OCR
        return target, time.time() - t0, payload, png_size(raw)

    failures = 0
    CACHE.mkdir(parents=True, exist_ok=True)
    with cf.ThreadPoolExecutor(max_workers=len(targets)) as pool:
        futures = {pool.submit(run, t): t for t in targets}
        for fut in cf.as_completed(futures):
            target = futures[fut]
            try:
                path, secs, payload, raw_size = fut.result()
            except Exception as e:
                failures += 1
                print(f"codex-image: {target.name}: {e}", file=sys.stderr)
                continue
            dims = identify(path)
            pv = preview(path)
            line = f"{path}  {dims}  {secs:.0f}s"
            if pv:
                line += f"  preview={pv}"
            line += assets_suffix(path)  # assets: text=ok|MISSING
            print(line, flush=True)
            assets_emit(args, path)  # assets: export/web/icon-set lines
            with open(CACHE / "history.jsonl", "a") as hist:
                hist.write(json.dumps({
                    "ts": datetime.now().isoformat(timespec="seconds"), "out": str(path), "prompt": final_prompt,
                    "inputs": args.image, "raw_size": "x".join(map(str, raw_size)) if raw_size else None,
                    "final_size": dims, "quality": payload.get("quality"), "seconds": round(secs, 1),
                    "request_id": payload.get("_request_id")}, ensure_ascii=False) + "\n")
    assets_finish(args, targets)  # assets: contact sheet for -n > 1
    if failures:
        sys.exit(2 if failures < len(targets) else 1)


if __name__ == "__main__":
    main()
