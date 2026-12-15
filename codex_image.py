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


def finalize(raw, dst, exact, transparent, key):
    """Write raw PNG bytes to dst, applying transparency, exact size and format conversion."""
    with tempfile.TemporaryDirectory(prefix="codex-image-") as tmp:
        cur = Path(tmp, "raw.png")
        cur.write_bytes(raw)
        if transparent:
            keyed = Path(tmp, "keyed.png")
            remove_key(cur, keyed, key)
            cur = keyed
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
    ap.add_argument("--version", action="version", version=f"codex-image {__version__}")
    args = ap.parse_args()
    if args.doctor:
        doctor()
    if args.prompt is None or not args.output:
        ap.error("PROMPT and -o/--output are required (or use --doctor)")

    prompt = sys.stdin.read().strip() if args.prompt == "-" else args.prompt.strip()
    if not prompt:
        die("empty prompt")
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
        finalize(raw, target, exact, args.transparent, args.key_color)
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
            print(line, flush=True)
            with open(CACHE / "history.jsonl", "a") as hist:
                hist.write(json.dumps({
                    "ts": datetime.now().isoformat(timespec="seconds"), "out": str(path), "prompt": final_prompt,
                    "inputs": args.image, "raw_size": "x".join(map(str, raw_size)) if raw_size else None,
                    "final_size": dims, "quality": payload.get("quality"), "seconds": round(secs, 1),
                    "request_id": payload.get("_request_id")}, ensure_ascii=False) + "\n")
    if failures:
        sys.exit(2 if failures < len(targets) else 1)


if __name__ == "__main__":
    main()
