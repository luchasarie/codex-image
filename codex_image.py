#!/usr/bin/env python3
"""Generate or edit images with gpt-image-2 on the ChatGPT/Codex subscription.

Calls the Codex backend's native images endpoints (the route Codex's own image_gen tool and
Hermes' openai-codex provider use) with the OAuth login in ~/.codex/auth.json. No API key.
The prompt you pass is sent as written: prompt craft is the caller's job (see the codex-image skill).
Unofficial: not affiliated with OpenAI. The endpoint is undocumented and may change.

  codex-image "PROMPT" -o out.png [-a 16:9 | -s 1920x1080] [-n 3] [-i ref.png ...] [--transparent]
  codex-image - -o out.png < prompt.txt
  codex-image --doctor                      # check login, ImageMagick and the endpoint (no image made)
  codex-image --usage                       # Codex usage window + local ledger (no image made)
  codex-image --history 10 | --why FILE | --rerun FILE [--append TEXT]
  codex-image "PROMPT" --dry-run            # print the exact final prompt and lint warnings, no network

With -i the request goes to images/edits; label each image's role in the prompt
("Image 1: edit target ..., Image 2: style reference ...").

Backend behaviour (measured 2026-10-28): it ignores `size` and `quality`, picks ~1.5 MP and its own
quality, and takes the aspect ratio from the prompt text. So -a/-s prepend an explicit format line
to the prompt, and -s then cover-crops/resizes locally to the exact pixels.

stdout, one line per image:  <path>  <WxH>  <seconds>s  preview=<small jpg>  quota=<N>%
With --json: one JSON object per image (and per error) on stdout instead.
Exit codes: 0 ok, 1 failure, 2 some -n variants failed, 3 auth, 4 usage limit (429),
5 local budget guard refused, 6 content-policy refusal.
Errors go to stderr with a non-zero exit. History: ~/.cache/codex-image/history.jsonl
"""
import argparse
import base64
import binascii
import concurrent.futures as cf
import hashlib
import json
import math
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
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
__version__ = "3.0.0"
UA = f"codex-image/{__version__}"

ASPECTS = {"square": "1:1", "landscape": "3:2", "portrait": "2:3", "wide": "16:9", "tall": "9:16"}
DEFAULT_KEY = "#00ff00"
SAFE_KEY = "#ff00ff"
DEFAULT_PRICE = 0.211  # USD per image, API-equivalent estimate (gpt-image-2 high 1024x1024 list price)
JSON_MODE = False
QUIET = False


# ---------- errors ----------

ERROR_EXIT = {"E_AUTH": 3, "E_QUOTA": 4, "E_BUDGET": 5, "E_POLICY": 6}
ERROR_HINT = {
    "E_AUTH": "run `codex login` (Sign in with ChatGPT), then `codex-image --doctor`",
    "E_QUOTA": "wait for the reset time (see `codex-image --usage`); do not retry in a loop",
    "E_BUDGET": "raise --max-per-day / CODEX_IMAGE_DAILY_CAP / CODEX_IMAGE_MAX_QUOTA_PCT, or wait; see `codex-image --usage`",
    "E_POLICY": "reword the prompt to drop the flagged content; retrying it unchanged will fail again",
    "E_NETWORK": "check the connection and retry; `codex-image --doctor` tests the endpoint",
    "E_TIMEOUT": "retry, or raise --timeout; complex images can take over two minutes",
    "E_BAD_INPUT": "check the arguments with `codex-image --help`",
    "E_HTTP": "unexpected backend response; run `codex-image --doctor` and retry later",
    "E_INTERNAL": "unexpected error; retry once, and report it if it persists",
}


class CliError(Exception):
    """A failure with a stable error code (E_*), exit code and one-line hint."""

    def __init__(self, message, err="E_INTERNAL", exit_code=None, hint=None, quota=None, request_id=None):
        super().__init__(message)
        self.err = err
        self.exit_code = exit_code if exit_code is not None else ERROR_EXIT.get(err, 1)
        self.hint = hint or ERROR_HINT.get(err, "")
        self.quota = quota or {}
        self.request_id = request_id


def die(msg, code=1, err=None, hint=None):
    err = err or {3: "E_AUTH", 4: "E_QUOTA", 5: "E_BUDGET", 6: "E_POLICY"}.get(code, "E_BAD_INPUT")
    raise CliError(msg, err, code, hint)


def report_error(e, path=None, hint=True):
    """One error, as JSON on stdout (--json) or text on stderr."""
    if JSON_MODE:
        obj = {"error": e.err, "message": str(e), "hint": e.hint, "exit_code": e.exit_code}
        if path:
            obj["path"] = str(path)
        print(json.dumps(obj, ensure_ascii=False), flush=True)
    else:
        print(f"codex-image: {path.name + ': ' if path else ''}{e}", file=sys.stderr)
        if e.hint and hint and not QUIET:
            print(f"codex-image: hint: {e.hint}", file=sys.stderr)


def note(msg):
    """Warning/lint/heartbeat line on stderr, silenced by --quiet."""
    if not QUIET:
        print(f"codex-image: {msg}", file=sys.stderr, flush=True)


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


def quota_headers(h):
    """All x-codex-* response headers as a lowercase dict (empty when none)."""
    try:
        return {k.lower(): v for k, v in h.items() if k.lower().startswith("x-codex-")}
    except Exception:
        return {}


# ---------- endpoint allowlist ----------

def check_endpoint():
    """Refuse to send the bearer token anywhere but chatgpt.com over https (localhost allowed for tests)."""
    if os.environ.get("CODEX_IMAGE_ALLOW_ANY_HOST") == "1":
        return
    u = urllib.parse.urlparse(BASE_URL)
    host = (u.hostname or "").lower()
    if u.scheme == "https" and host == "chatgpt.com":
        return
    if u.scheme == "http" and host in ("127.0.0.1", "localhost"):
        return
    raise CliError(f"refusing to send your Codex login to {BASE_URL}: only https://chatgpt.com is allowed "
                   f"(http://127.0.0.1 and http://localhost work for tests)", "E_BAD_INPUT",
                   hint="unset CODEX_IMAGE_BASE_URL, or set CODEX_IMAGE_ALLOW_ANY_HOST=1 if you trust that host")


RETRY_SCALE = float(os.environ.get("CODEX_IMAGE_RETRY_DELAY", "1"))  # tests set 0


def nap(seconds):
    time.sleep(seconds * RETRY_SCALE)


POLICY_MARKERS = ("content_policy", "content policy", "moderation", "safety system", "safety_violation",
                  "policy violation", "violates our", "violate our", "usage policies", "blocked by")


def is_policy_error(raw, msg):
    blob = (raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)).lower() + " " + msg.lower()
    return any(m in blob for m in POLICY_MARKERS)


def call_api(prompt, size, images, timeout):
    check_endpoint()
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
                qh = quota_headers(r.headers)
                rid = r.headers.get("x-codex-imagegen-request-id")
                try:
                    payload = json.loads(r.read())
                except ValueError:
                    raise CliError("backend returned a non-JSON response", "E_HTTP", quota=qh, request_id=rid)
                payload["_request_id"] = rid
                payload["_quota"] = qh
                return payload
        except urllib.error.HTTPError as e:
            raw = e.read()
            msg = error_message(raw)
            qh = quota_headers(e.headers)
            rid = e.headers.get("x-codex-imagegen-request-id") if e.headers else None
            if e.code == 401 and not refreshed:
                refreshed = True
                continue
            if e.code in (401, 403):
                raise CliError(f"HTTP {e.code}: {msg}", "E_AUTH", quota=qh, request_id=rid)
            if e.code == 429:
                if attempt == 0 and "limit" not in msg.lower():
                    nap(15)
                    continue
                reset = fmt_reset(parse_quota(qh).get("primary") or {})
                raise CliError(f"usage limit reached (HTTP 429): {msg}" + (f"; resets {reset}" if reset else ""),
                               "E_QUOTA", quota=qh, request_id=rid)
            if e.code >= 500 and attempt < 3:
                nap(3 * (attempt + 1))
                continue
            if e.code == 400 and is_policy_error(raw, msg):
                raise CliError(f"content policy refusal (HTTP 400): {msg}", "E_POLICY", quota=qh, request_id=rid)
            raise CliError(f"HTTP {e.code}: {msg}", "E_HTTP", quota=qh, request_id=rid)
        except (socket.timeout, TimeoutError) as e:
            raise CliError(f"request timed out after {timeout}s", "E_TIMEOUT")
        except (urllib.error.URLError, ConnectionError) as e:
            if isinstance(getattr(e, "reason", None), (socket.timeout, TimeoutError)):
                raise CliError(f"request timed out after {timeout}s", "E_TIMEOUT")
            if attempt < 2:
                nap(3 * (attempt + 1))
                continue
            raise CliError(f"network error: {e}", "E_NETWORK")
    raise CliError("gave up after retries", "E_HTTP")


def probe(timeout=30):
    """Free probe: an empty POST. The backend answers 400 and still sends the quota headers.
    Returns (status, quota_headers, body). Raises CliError when unreachable."""
    check_endpoint()
    req = urllib.request.Request(f"{BASE_URL}/images/generations", data=b"{}", method="POST",
                                 headers=headers(access_token()))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, quota_headers(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, quota_headers(e.headers), e.read()
    except (socket.timeout, TimeoutError):
        raise CliError("probe timed out", "E_TIMEOUT")
    except (urllib.error.URLError, OSError) as e:
        raise CliError(f"network error: {e}", "E_NETWORK")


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
        raise CliError("ImageMagick not found (needed for -s, --transparent fallback, non-PNG output, previews)",
                       "E_BAD_INPUT", hint="install ImageMagick (apt/brew install imagemagick)")
    subprocess.run([exe, *map(str, args)], check=True, capture_output=True)


def identify(path):
    try:
        out = subprocess.run([shutil.which("magick") or "identify", *(["identify"] if shutil.which("magick") else []),
                              "-format", "%wx%h", f"{path}[0]"], capture_output=True, text=True, check=True)
        return out.stdout.strip()
    except Exception:
        try:
            with open(path, "rb") as f:
                sz = png_size(f.read(32))
            return f"{sz[0]}x{sz[1]}" if sz else "?"
        except Exception:
            return "?"


# ---------- inputs ----------

INPUT_SHA = {}  # spec -> sha256 of the original bytes, filled by to_data_url


def to_data_url(spec):
    if spec.startswith("data:image/"):
        try:
            INPUT_SHA[spec] = hashlib.sha256(base64.b64decode(spec.split(",", 1)[1])).hexdigest()
        except Exception:
            pass
        return spec
    if spec.startswith(("http://", "https://")):
        req = urllib.request.Request(spec, headers={"User-Agent": UA})
        try:
            raw = urllib.request.urlopen(req, timeout=60).read()
        except Exception as e:
            die(f"could not fetch {spec}: {e}")
    else:
        p = Path(spec).expanduser()
        if not p.is_file():
            die(f"image not found: {spec}")
        raw = p.read_bytes()
    if len(raw) > 25 * 1024 * 1024:
        die(f"image over 25 MB: {spec}")
    INPUT_SHA[spec] = hashlib.sha256(raw).hexdigest()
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
            note(f"chroma script failed ({e}); using ImageMagick key")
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


def finalize(raw, dst, exact, transparent, key, meta=None):
    """Write raw PNG bytes to dst, applying transparency, exact size and format conversion.
    meta (dict) is embedded as provenance: PNG chunks, or a comment for other formats via ImageMagick."""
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
            if meta:
                embed_png(dst, meta)
        else:
            if transparent and dst.suffix.lower() in (".jpg", ".jpeg"):
                note("JPEG has no alpha; transparency flattened onto white")
            magick(cur, *(["-background", "white", "-alpha", "remove"] if dst.suffix.lower() in (".jpg", ".jpeg") else []),
                   *(["-set", "comment", "codex-image: " + compact_json(meta)] if meta else []),
                   "-quality", "92", dst)


# ---------- quota ----------

def fmt_window(minutes):
    if not minutes:
        return "?"
    if minutes % 1440 == 0:
        return f"{minutes // 1440}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def fmt_delta(seconds):
    seconds = int(seconds)
    if seconds <= 0:
        return "now"
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d {h}h"
    return f"{h}h {m}m" if h else f"{m}m"


def to_int(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _window(q, which):
    used = q.get(f"x-codex-{which}-used-percent")
    mins = to_int(q.get(f"x-codex-{which}-window-minutes"))
    after = q.get(f"x-codex-{which}-reset-after-seconds")
    at = to_int(q.get(f"x-codex-{which}-reset-at"))
    if used in (None, "") and not mins and not at:
        return None
    if not at and after not in (None, ""):
        at = int(time.time()) + to_int(after)
    return {"used_percent": to_int(used), "window_minutes": mins, "reset_at": at or None}


def parse_quota(q):
    """x-codex-* headers -> structured dict. Secondary is None when unused."""
    out = {"plan": q.get("x-codex-plan-type"), "active_limit": q.get("x-codex-active-limit"),
           "primary": _window(q, "primary"), "secondary": _window(q, "secondary"),
           "credits": {"has_credits": q.get("x-codex-credits-has-credits"),
                       "balance": q.get("x-codex-credits-balance"),
                       "unlimited": q.get("x-codex-credits-unlimited")}}
    sec = out["secondary"]
    if sec and not sec["used_percent"] and not sec["window_minutes"]:
        out["secondary"] = None
    return out


def fmt_reset(win):
    """'Tue 2026-12-22 14:03 (in 3d 4h)' for a parsed quota window, '' when unknown."""
    at = (win or {}).get("reset_at")
    if not at:
        return ""
    when = datetime.fromtimestamp(at).astimezone().strftime("%a %Y-%m-%d %H:%M")
    return f"{when} (in {fmt_delta(at - time.time())})"


def quota_pct(q):
    v = (q or {}).get("x-codex-primary-used-percent")
    return None if v in (None, "") else to_int(v)


# ---------- ledger ----------

def history_path():
    return CACHE / "history.jsonl"


def read_history():
    recs = []
    try:
        with open(history_path(), encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    if isinstance(r, dict):
                        recs.append(r)
                except ValueError:
                    pass
    except OSError:
        pass
    return recs


def append_history(rec):
    CACHE.mkdir(parents=True, exist_ok=True)
    with open(history_path(), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def parse_ts(s):
    try:
        return datetime.fromisoformat(s).astimezone()  # naive (old records) = local time
    except Exception:
        return None


def counts_as_image(r):
    return r.get("status") in (None, "ok")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def api_price():
    try:
        return float(os.environ.get("CODEX_IMAGE_API_PRICE", DEFAULT_PRICE))
    except ValueError:
        return DEFAULT_PRICE


def find_record(recs, sha=None, rid=None):
    """Newest record by out_sha256 or id, preferring status ok over cached."""
    best = None
    for r in reversed(recs):
        if (sha and r.get("out_sha256") == sha) or (rid and r.get("id") == rid):
            if r.get("status") in (None, "ok"):
                return r
            best = best or r
    return best


def ledger_stats(recs, now=None):
    now = now or datetime.now().astimezone()
    imgs = [(r, parse_ts(r.get("ts"))) for r in recs if counts_as_image(r)]
    today = now.date()
    daily = [0] * 14
    for _, t in imgs:
        if t:
            age = (today - t.date()).days
            if 0 <= age < 14:
                daily[13 - age] += 1

    def within(days):
        return sum(1 for _, t in imgs if t and (today - t.date()).days < days)

    secs = [r["seconds"] for r, _ in imgs if isinstance(r.get("seconds"), (int, float))]
    return {"today": within(1), "last_7_days": within(7), "last_30_days": within(30), "all_time": len(imgs),
            "cached_hits": sum(1 for r in recs if r.get("status") == "cached"),
            "avg_seconds": round(sum(secs) / len(secs), 1) if secs else None, "daily_14": daily,
            "api_equiv_usd": round(len(imgs) * api_price(), 2), "api_price": api_price()}


def sparkline(values):
    bars = "▁▂▃▄▅▆▇█"
    mx = max(values) if values else 0
    if mx == 0:
        return bars[0] * len(values)
    return "".join(bars[0] if v == 0 else bars[max(1, round(v / mx * 7))] for v in values)


def last_known_quota(recs):
    for r in reversed(recs):
        q = r.get("quota")
        if isinstance(q, dict) and quota_pct(q) is not None:
            return q, r.get("ts")
    return None, None


# ---------- budget guard ----------

def check_budget(n, max_per_day, recs=None):
    """Refuse before sending when the local daily cap or quota ceiling is hit. Raises CliError E_BUDGET."""
    recs = read_history() if recs is None else recs
    cap = max_per_day
    if cap is None and os.environ.get("CODEX_IMAGE_DAILY_CAP"):
        try:
            cap = int(os.environ["CODEX_IMAGE_DAILY_CAP"])
        except ValueError:
            die("CODEX_IMAGE_DAILY_CAP must be an integer")
    if cap is not None:
        cutoff = datetime.now().astimezone().timestamp() - 86400
        used = sum(1 for r in recs if counts_as_image(r) and (parse_ts(r.get("ts")) or datetime.fromtimestamp(0).astimezone()).timestamp() >= cutoff)
        if used + n > cap:
            raise CliError(f"daily cap reached: {used} image(s) in the last 24 h, cap {cap}, this run asks for {n}",
                           "E_BUDGET")
    raw = os.environ.get("CODEX_IMAGE_MAX_QUOTA_PCT")
    if raw:
        try:
            ceiling = int(raw)
        except ValueError:
            die("CODEX_IMAGE_MAX_QUOTA_PCT must be an integer")
        q, _ = last_known_quota(recs)
        pct = quota_pct(q)
        reset_at = to_int((q or {}).get("x-codex-primary-reset-at"))
        stale = bool(reset_at) and reset_at < time.time()  # the window rolled over since that reading
        if pct is not None and not stale and pct >= ceiling:
            raise CliError(f"quota ceiling reached: last known Codex usage window is {pct}% used, ceiling {ceiling}%",
                           "E_BUDGET")


# ---------- dedupe cache ----------

def make_cache_key(final_prompt, input_shas, ratio, exact, transparent, key):
    blob = json.dumps({"p": final_prompt, "i": sorted(input_shas), "r": str(ratio) if ratio is not None else None,
                       "s": list(exact) if exact else None, "t": bool(transparent),
                       "k": key.lower() if transparent else None}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def find_cached(recs, cache_key, suffix):
    for r in reversed(recs):
        if r.get("cache_key") == cache_key and r.get("status") in (None, "ok", "cached") and r.get("out"):
            p = Path(r["out"])
            try:
                if p.is_file() and p.suffix.lower() == suffix.lower() and sha256_file(p) == r.get("out_sha256"):
                    return r, p
            except OSError:
                pass
    return None, None


# ---------- provenance ----------

PNG_SIG = b"\x89PNG\r\n\x1a\n"
IPTC_AI = "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"


def compact_json(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def png_chunks(raw):
    pos = 8
    while pos + 8 <= len(raw):
        length, ctype = struct.unpack(">I4s", raw[pos:pos + 8])
        yield ctype, raw[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IEND":
            return


def make_chunk(ctype, data):
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", binascii.crc32(ctype + data) & 0xFFFFFFFF)


def embed_png_bytes(raw, meta):
    """Insert iTXt `codex-image` + tEXt Software/DigitalSourceType before IEND (replacing earlier ones)."""
    if raw[:8] != PNG_SIG:
        return raw
    ours = (b"codex-image\0", b"Software\0", b"DigitalSourceType\0")
    out, pos, new = [raw[:8]], 8, [
        make_chunk(b"iTXt", b"codex-image\0\0\0\0\0" + compact_json(meta).encode("utf-8")),
        make_chunk(b"tEXt", b"Software\0" + f"codex-image {__version__}".encode("latin-1")),
        make_chunk(b"tEXt", b"DigitalSourceType\0" + IPTC_AI.encode("latin-1"))]
    while pos + 8 <= len(raw):
        length, ctype = struct.unpack(">I4s", raw[pos:pos + 8])
        chunk = raw[pos:pos + 12 + length]
        data = raw[pos + 8:pos + 8 + length]
        if ctype == b"IEND":
            out.extend(new)
            out.append(chunk)
            break
        if not (ctype in (b"iTXt", b"tEXt") and data.startswith(ours)):
            out.append(chunk)
        pos += 12 + length
    return b"".join(out)


def embed_png(path, meta):
    path = Path(path)
    path.write_bytes(embed_png_bytes(path.read_bytes(), meta))


def read_embedded(path):
    """The codex-image provenance dict embedded in a PNG (iTXt) or a JPEG/WebP comment, else None."""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return None
    if raw[:8] == PNG_SIG:
        for ctype, data in png_chunks(raw):
            if ctype == b"iTXt" and data.startswith(b"codex-image\0"):
                rest = data[len(b"codex-image\0"):]
                flag = rest[0:1]
                rest = rest[2:]  # compression flag + method
                for _ in range(2):  # language tag, translated keyword
                    rest = rest.split(b"\0", 1)[1]
                if flag == b"\x01":
                    rest = zlib_decompress(rest)
                try:
                    return json.loads(rest.decode("utf-8"))
                except ValueError:
                    return None
        return None
    exe = shutil.which("magick") or shutil.which("identify")
    if exe:
        try:
            cmd = [exe, "identify"] if Path(exe).name == "magick" else [exe]
            out = subprocess.run([*cmd, "-format", "%c", f"{path}[0]"], capture_output=True, text=True, timeout=30).stdout
            if out.startswith("codex-image: "):
                return json.loads(out[len("codex-image: "):])
        except Exception:
            pass
    return None


def zlib_decompress(b):
    import zlib
    return zlib.decompress(b)


def chain_info(specs, recs):
    """(parent_sha, parent_id, depth) when an input is itself a codex-image output, else (None, None, 0)."""
    best = (None, None, 0)
    for spec in specs:
        sha = INPUT_SHA.get(spec)
        if not sha:
            continue
        meta = read_embedded(spec) if not spec.startswith(("http://", "https://", "data:")) else None
        rec = find_record(recs, sha=sha)
        if meta and meta.get("id"):
            depth, pid = to_int(meta.get("depth")), meta["id"]
        elif rec:
            depth, pid = to_int(rec.get("depth")), rec.get("id")
        else:
            continue
        if depth + 1 > best[2]:
            best = (sha, pid, depth + 1)
    return best


def ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


# ---------- prompt lint ----------

FILLER = ["8k", "4k", "masterpiece", "ultra-detailed", "ultra detailed", "hyperrealistic", "best quality",
          "trending on artstation", "award-winning"]
TALL_WORDS = r"portrait|vertical|tall"
WIDE_WORDS = r"landscape|horizontal|wide|widescreen|panoramic"
BG_WORDS = r"background|backdrop|scene|scenery|environment|surroundings|horizon|sky"
GREEN_WORDS = r"green|leaf|leaves|plants?|grass|lime|emerald|frogs?|cactus|cacti"


def _words(pattern, text):
    found = re.findall(rf"(?<![\w-])({pattern})(?![\w-])", text, re.I)
    return sorted({w.lower() for w in found})


def lint_prompt(prompt, ratio, transparent, key_given):
    """Return ([(code, message)], key_switch). key_switch is True when the green key should become magenta."""
    ignore = {c.strip() for c in os.environ.get("CODEX_IMAGE_LINT_IGNORE", "").split(",") if c.strip()}
    out, switch = [], False

    def add(code, msg):
        if code not in ignore:
            out.append((code, msg))
            return True
        return False

    filler = [w for w in FILLER if re.search(rf"(?<![\w-]){re.escape(w)}(?![\w-])", prompt, re.I)]
    if filler:
        add("filler", f"filler words ({', '.join(filler)}) do nothing on gpt-image-2; describe the look instead")
    if ratio is not None and ratio != 1:
        if ratio > 1 and _words(TALL_WORDS, prompt):
            add("shape", f"prompt says {'/'.join(_words(TALL_WORDS, prompt))} but the frame is landscape ({float(ratio):.2f}:1)")
        elif ratio < 1 and _words(WIDE_WORDS, prompt):
            add("shape", f"prompt says {'/'.join(_words(WIDE_WORDS, prompt))} but the frame is portrait ({float(ratio):.2f}:1)")
    for q in re.findall(r'["“]([^"”]+)["”]', prompt):
        if len(q.split()) > 8:
            add("quote", f"quoted text is {len(q.split())} words ({q[:30]}…); long strings often render with typos, keep to 8 or fewer")
            break
    if len(prompt.split()) < 15:
        add("short", f"prompt is {len(prompt.split())} words; under 15 usually gives a generic image")
    if transparent:
        bg = _words(BG_WORDS, prompt)
        if bg:
            add("transparent-bg", f"--transparent with background wording ({', '.join(bg)}); the subject sits on a flat key color")
        green = _words(GREEN_WORDS, prompt)
        if green and not key_given and "green" not in ignore:
            switch = True
            out.append(("green", f"green-subject words ({', '.join(green)}): key color switched to {SAFE_KEY} "
                                 f"(pass --key-color to choose)"))
    return out, switch


# ---------- heartbeat ----------

class Heartbeat:
    """Prints `codex-image: rendering… 15s` to stderr every 15 s while a request is in flight."""

    def __enter__(self):
        self.stop = threading.Event()
        self.t0 = time.time()
        interval = float(os.environ.get("CODEX_IMAGE_HEARTBEAT", "15"))
        self.thread = threading.Thread(target=self._loop, args=(interval,), daemon=True)
        if not QUIET:
            self.thread.start()
        return self

    def _loop(self, interval):
        while not self.stop.wait(interval):
            note(f"rendering… {int(round(time.time() - self.t0))}s")

    def __exit__(self, *exc):
        self.stop.set()


# ---------- usage ----------

def usage_cmd():
    recs = read_history()
    stats = ledger_stats(recs)
    live, quota, reason = False, {}, None
    if not AUTH_FILE.is_file():
        reason = "not logged in"
    else:
        try:
            status, quota, _ = probe(timeout=20)
            live = bool(quota)
            if not quota:
                reason = f"no quota headers in the response (HTTP {status})"
        except CliError as e:
            if e.err == "E_BAD_INPUT":
                raise
            reason = str(e)
    parsed = parse_quota(quota) if live else None
    last_q, last_ts = (None, None) if live else last_known_quota(recs)
    if JSON_MODE:
        print(json.dumps({"live": live, "quota": parsed, "offline_reason": None if live else reason,
                          "last_known_quota": parse_quota(last_q) if last_q else None, "last_known_at": last_ts,
                          "note": "Codex usage window; may be shared with Codex use, not an image count",
                          "ledger": stats}, ensure_ascii=False))
        return
    if live:
        print("Codex usage window (live; may be shared with Codex use, not an image count)")
        print(f"  plan: {parsed['plan'] or '?'}   active limit: {parsed['active_limit'] or '?'}")
        for name in ("primary", "secondary"):
            w = parsed[name]
            if w:
                print(f"  {name}: {w['used_percent']}% used of a {fmt_window(w['window_minutes'])} window"
                      + (f"; resets {fmt_reset(w)}" if w["reset_at"] else ""))
        c = parsed["credits"]
        if any(v not in (None, "") for v in c.values()):
            print("  credits: " + " ".join(f"{k}={v}" for k, v in c.items() if v not in (None, "")))
    else:
        print(f"Codex usage window: unavailable ({reason}); showing the local ledger only")
        if last_q:
            lp = parse_quota(last_q)["primary"] or {}
            print(f"  last known: {lp.get('used_percent', '?')}% used (as of {last_ts})")
    print("Local ledger (this machine)")
    print(f"  images: today {stats['today']} · 7 days {stats['last_7_days']} · 30 days {stats['last_30_days']} · "
          f"all time {stats['all_time']}   cached hits: {stats['cached_hits']}")
    print(f"  last 14 days: {sparkline(stats['daily_14'])}")
    if stats["avg_seconds"] is not None:
        print(f"  average: {stats['avg_seconds']:.0f}s per image")
    print(f"  API-equivalent: ${stats['api_equiv_usd']:.2f} (estimate, {stats['all_time']} × ${stats['api_price']:g})")


# ---------- history / why / rerun ----------

def history_cmd(n):
    recs = read_history()[-max(n, 0):] if n else []
    if JSON_MODE:
        print(json.dumps(recs, ensure_ascii=False))
        return
    if not recs:
        print("no history yet")
    for r in recs:
        t = parse_ts(r.get("ts"))
        prompt = " ".join((r.get("prompt") or "").split())
        if "final_prompt" not in r and prompt.startswith("Image format:"):  # legacy: strip the format line
            prompt = prompt.split("frame.", 1)[-1].strip()
        print(f"{r.get('id') or '--------'}  {t.strftime('%Y-%m-%d %H:%M') if t else '?'}  "
              f"{r.get('status') or 'ok':<6}  {to_int(r.get('seconds')):>3}s  {r.get('out')}  {prompt[:60]}")


def why_data(path):
    p = Path(path).expanduser()
    if not p.is_file():
        die(f"file not found: {path}")
    recs = read_history()
    meta = read_embedded(p)
    sha = sha256_file(p)
    rec = find_record(recs, sha=sha, rid=(meta or {}).get("id"))
    if not meta and not rec:
        raise CliError(f"no provenance for {path}: no codex-image chunk and its sha256 is not in the history",
                       "E_BAD_INPUT", hint="only files made by codex-image 3 (or old ones still in history) can be traced")
    src = (meta or {}).copy()
    d = {"file": str(p), "source": "embedded+history" if meta and rec else ("embedded" if meta else "history"),
         "id": src.get("id") or rec.get("id"), "version": src.get("version") or rec.get("version"),
         "created": src.get("created") or (rec or {}).get("ts"),
         "prompt": src.get("prompt") or (rec or {}).get("prompt"),
         "final_prompt": (rec or {}).get("final_prompt"),
         "flags": src.get("flags") or (rec or {}).get("flags") or {},
         "request_id": src.get("request_id") or (rec or {}).get("request_id"),
         "parent": src.get("parent") or (rec or {}).get("parent"), "depth": src.get("depth", (rec or {}).get("depth", 0)),
         "chain": []}
    parent, pid, seen = d["parent"], src.get("parent_id") or (rec or {}).get("parent_id"), set()
    while (parent or pid) and len(d["chain"]) < 20:
        pr = find_record(recs, sha=parent, rid=pid)
        if not pr or pr.get("id") in seen:
            d["chain"].append({"id": pid, "sha256": parent, "note": "not in history"})
            break
        seen.add(pr.get("id"))
        d["chain"].append({"id": pr.get("id"), "created": pr.get("ts"), "out": pr.get("out"),
                           "prompt": (pr.get("prompt") or "")[:120], "sha256": pr.get("out_sha256")})
        parent, pid = pr.get("parent"), pr.get("parent_id")
    return d


def why_cmd(path):
    d = why_data(path)
    if JSON_MODE:
        print(json.dumps(d, ensure_ascii=False))
        return
    print(f"file:       {d['file']}")
    print(f"source:     {d['source']}")
    print(f"id:         {d['id']}   version: {d['version']}   created: {d['created']}")
    print(f"request id: {d['request_id']}")
    print(f"prompt:     {d['prompt']}")
    if d["final_prompt"] and d["final_prompt"] != d["prompt"]:
        print(f"final prompt sent:\n{d['final_prompt']}")
    print("flags:      " + (" ".join(f"{k}={v}" for k, v in d["flags"].items() if v not in (None, False, "", [])) or "(none)"))
    print(f"edit depth: {d['depth']}")
    for i, c in enumerate(d["chain"], 1):
        print(f"  parent {i}: " + (f"{c.get('id')} {c.get('created')} {c.get('out')} {c.get('prompt')}"
                                   if c.get("out") else f"{c.get('id') or c.get('sha256', '')[:12]} (not in history)"))


def rerun_argv(ap, args):
    """Rebuild the original call for --rerun from the embedded chunk / history record."""
    src = Path(args.rerun).expanduser()
    if not src.is_file():
        die(f"file not found: {args.rerun}")
    recs = read_history()
    meta = read_embedded(src)
    rec = find_record(recs, sha=sha256_file(src), rid=(meta or {}).get("id"))
    if not meta and not rec:
        die(f"nothing to rerun: {args.rerun} has no codex-image chunk and is not in the history")
    rec = rec or {}
    legacy = "final_prompt" not in rec and not meta
    prompt = (meta or {}).get("prompt") or rec.get("prompt") or ""
    flags = (meta or {}).get("flags") or rec.get("flags") or {}
    known = ap._option_string_actions
    argv = []
    if legacy:
        note("legacy history record: replaying the stored final prompt as written")
        argv.append("--no-format-line")
    if flags.get("preset") and "--preset" in known:
        argv += ["--preset", str(flags["preset"])]
    else:
        if flags.get("size"):
            argv += ["-s", str(flags["size"])]
        elif flags.get("aspect"):
            argv += ["-a", str(flags["aspect"])]
    if flags.get("transparent"):
        argv += ["--transparent", "--key-color", flags.get("key_color") or DEFAULT_KEY]
    if flags.get("no_format_line"):
        argv.append("--no-format-line")
    if flags.get("export") and "--export" in known:
        argv += ["--export", str(flags["export"])]
    if flags.get("style_lock") is False and "--no-style" in known:
        argv.append("--no-style")
    for inp in rec.get("inputs") or []:
        spec = inp.get("spec") if isinstance(inp, dict) else inp
        if not spec or spec.endswith("…"):
            continue
        if spec.startswith(("http://", "https://", "data:")) or Path(spec).expanduser().is_file():
            argv += ["-i", spec]
        else:
            note(f"rerun: input {spec} is gone; continuing without it")
    if args.append:
        prompt = f"{prompt}\n\n{args.append}"
    if args.output:
        out = Path(args.output)
    else:
        stem = re.sub(r"-v\d+$", "", src.stem)
        k = 2
        while src.with_name(f"{stem}-v{k}{src.suffix}").exists():
            k += 1
        out = src.with_name(f"{stem}-v{k}{src.suffix}")
    argv += ["-o", str(out), "--fresh"]
    for flag in ("json", "quiet"):
        if getattr(args, flag, False):
            argv.append(f"--{flag}")
    if args.max_per_day is not None:
        argv += ["--max-per-day", str(args.max_per_day)]
    return argv + ["--", prompt]


# ---------- doctor ----------

def skill_dirs():
    home = Path.home()
    cfg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return [home / ".claude/skills", home / ".cursor/skills", home / ".agents/skills",
            cfg / "opencode/skills", home / ".hermes/skills"]


def skill_version(skill_md):
    try:
        text = skill_md.read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.match(r"---\s*\n(.*?)\n---", text, re.S)
    if not m:
        return None
    v = re.search(r'(?:^|[{,])\s*version:\s*["\']?([\w.\-]+)', m.group(1), re.M)
    return v.group(1) if v else None


def doctor():
    """Check everything a generation needs, without generating. Exit 0 when ready."""
    checks = []

    def add(status, name, detail):
        checks.append({"status": status, "name": name, "detail": detail})

    ok = True
    if not AUTH_FILE.is_file():
        add("fail", "login", f"{AUTH_FILE} not found. Install Codex CLI and run `codex login` (Sign in with ChatGPT)")
        ok = False
    else:
        try:
            tok = access_token()
            claims = jwt_claims(tok).get("https://api.openai.com/auth", {})
            add("ok", "login", f"ChatGPT token in {AUTH_FILE} (plan: {claims.get('chatgpt_plan_type') or 'unknown'})")
        except CliError as e:
            add("fail", "login", str(e))
            ok = False
    exe = shutil.which("magick") or shutil.which("convert")
    if exe:
        add("ok", "ImageMagick", exe)
    else:
        add("warn", "ImageMagick", "not found: plain .png output works; -s, .jpg/.webp, previews and the "
            "--transparent fallback need it (apt/brew install imagemagick)")
    tess = shutil.which("tesseract")
    add("ok" if tess else "warn", "tesseract", tess or "not found: --expect-text OCR checks will report 'unverified'")
    if ok:
        try:
            status, quota, body = probe()
            if status in (400, 422, 200):
                add("ok", "endpoint", f"{BASE_URL} reachable, auth accepted")
            elif status in (401, 403):
                add("fail", "endpoint", f"HTTP {status} (is this ChatGPT plan allowed to use Codex image generation?)")
                ok = False
            else:
                add("warn", "endpoint", f"HTTP {status}: {error_message(body)}")
            if quota:
                q = parse_quota(quota)
                w = q["primary"] or {}
                add("ok", "quota", f"Codex usage window: plan {q['plan'] or '?'}, {w.get('used_percent', '?')}% of "
                    f"{fmt_window(w.get('window_minutes'))} used" + (f", resets {fmt_reset(w)}" if w.get("reset_at") else ""))
            else:
                add("warn", "quota", "no quota headers in the probe response")
        except CliError as e:
            add("fail", "endpoint", str(e))
            ok = False
    found = False
    for d in skill_dirs():
        md = d / "codex-image" / "SKILL.md"
        if md.is_file():
            found = True
            v = skill_version(md)
            if v is None:
                add("warn", "skill", f"{md.parent}: no version in frontmatter (update the skill)")
            elif v != __version__:
                add("warn", "skill", f"{md.parent}: version {v}, CLI is {__version__} (update the skill)")
            else:
                add("ok", "skill", f"{md.parent}: version {v}")
    if not found:
        add("warn", "skill", "codex-image skill not found in any agent skills dir (agents won't know the workflow)")
    if JSON_MODE:
        print(json.dumps({"version": __version__, "ready": ok, "checks": checks}, ensure_ascii=False))
    else:
        print(f"codex-image {__version__}")
        for c in checks:
            print(f"{c['status'] + ' ' * (6 - len(c['status']))}{c['name']}: {c['detail']}")
        print("ready" if ok else "not ready")
    sys.exit(0 if ok else 3)


# ---------- main ----------

MODE_DESTS = ("doctor", "usage", "history", "why", "rerun", "inspect", "gallery", "mcp", "presets")


def mode_active(args):
    return any(getattr(args, m, None) is not None and getattr(args, m, None) is not False for m in MODE_DESTS)


def build_final_prompt(prompt, ratio, no_format_line, transparent, key):
    final_prompt = prompt
    if ratio is not None and not no_format_line:
        final_prompt = f"Image format: {describe_ratio(ratio)} aspect ratio; compose for that frame.\n\n{prompt}"
    if transparent:
        final_prompt += (f"\n\nBackground: one perfectly flat, uniform solid {key.upper()} chroma-key color "
                         f"filling the whole canvas edge to edge; no gradient, floor, shadow, reflection or "
                         f"vignette on it; keep that color out of the subject; crisp clean subject edges; "
                         f"subject fully inside the frame with margin.")
    return final_prompt


def flags_dict(args, key):
    return {"aspect": args.aspect, "size": args.size, "n": args.n, "transparent": bool(args.transparent),
            "key_color": key if args.transparent else None, "preset": getattr(args, "preset", None),
            "export": getattr(args, "export", None), "style_lock": getattr(args, "style_lock", None),
            "no_format_line": bool(args.no_format_line)}


def short_spec(spec):
    return spec if len(spec) <= 200 else spec[:40] + "…"


def result_line(path, dims, secs, pv, quota, cached):
    line = f"{path}  {dims}  " + ("cached" if cached else f"{secs:.0f}s")
    if pv:
        line += f"  preview={pv}"
    if quota is not None:
        line += f"  quota={quota}%"
    return line


def parse_dims(dims):
    try:
        w, h = dims.split("x")
        return int(w), int(h)
    except ValueError:
        return None, None


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    try:
        run_cli(argv)
    except CliError as e:
        report_error(e)
        sys.exit(e.exit_code)
    except KeyboardInterrupt:
        sys.exit(130)
    except (BrokenPipeError, SystemExit):
        raise
    except Exception as e:
        if os.environ.get("CODEX_IMAGE_DEBUG"):
            raise
        report_error(CliError(f"{type(e).__name__}: {e}", "E_INTERNAL"))
        sys.exit(1)


def run_cli(argv=None):
    global JSON_MODE, QUIET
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
    ap.add_argument("--key-color", default=None,
                    help="chroma key for --transparent (default #00ff00; auto #ff00ff for green subjects)")
    ap.add_argument("--no-format-line", action="store_true", help="don't prepend the aspect line to the prompt")
    ap.add_argument("--force", action="store_true", help="overwrite existing outputs")
    ap.add_argument("--timeout", type=int, default=300, help="per-request seconds (default 300)")
    ap.add_argument("--doctor", action="store_true", help="check login, ImageMagick, endpoint, quota and skills, then exit")
    ap.add_argument("--version", action="version", version=f"codex-image {__version__}")
    # core flags
    ap.add_argument("--usage", action="store_true", help="show the Codex usage window and the local ledger, then exit")
    ap.add_argument("--history", nargs="?", type=int, const=10, default=None, metavar="N",
                    help="show the last N (default 10) generations, then exit")
    ap.add_argument("--why", metavar="FILE", help="show how FILE was made (prompt, flags, parent chain), then exit")
    ap.add_argument("--rerun", metavar="FILE", help="repeat the call that made FILE (fresh sample) to the next free name-vN")
    ap.add_argument("--append", help="with --rerun: text appended to the original prompt")
    ap.add_argument("--dry-run", action="store_true", help="print the exact final prompt and lint warnings; no network")
    ap.add_argument("--json", action="store_true", help="machine-readable output: one JSON object per image/error on stdout")
    ap.add_argument("--quiet", action="store_true", help="silence heartbeat, lint and warnings on stderr")
    ap.add_argument("--fresh", action="store_true", help="skip the dedupe cache and render a new sample")
    ap.add_argument("--max-per-day", type=int, metavar="N",
                    help="refuse when N images were already made in the last 24 h (env CODEX_IMAGE_DAILY_CAP)")
    args = ap.parse_args(argv)
    JSON_MODE, QUIET = bool(args.json), bool(args.quiet)

    # core modes
    if args.doctor:
        doctor()
    if args.usage:
        return usage_cmd()
    if args.history is not None:
        return history_cmd(args.history)
    if args.why:
        return why_cmd(args.why)
    if args.rerun:
        return run_cli(rerun_argv(ap, args))
    if not mode_active(args):
        if args.prompt is None:
            ap.error("PROMPT is required (or use a mode flag such as --doctor, --usage, --history)")
        if not args.output and not args.dry_run:
            ap.error("PROMPT and -o/--output are required (or use --dry-run / --doctor)")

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

    # lint + key color
    lints, switch = lint_prompt(prompt, ratio, args.transparent, args.key_color is not None)
    key = SAFE_KEY if switch else (args.key_color or DEFAULT_KEY)
    warnings = [f"lint: {msg}" + (f" (ignore: {code})" if code != "green" else "") for code, msg in lints]
    final_prompt = build_final_prompt(prompt, ratio, args.no_format_line, args.transparent, key)

    if args.dry_run:
        if JSON_MODE:
            print(json.dumps({"final_prompt": final_prompt, "warnings": warnings, "inputs": args.image,
                              "endpoint": "images/edits" if args.image else "images/generations",
                              "flags": flags_dict(args, key)}, ensure_ascii=False))
        else:
            print(final_prompt)
            if args.image:
                print("\n(inputs: " + ", ".join(args.image) + ")")
        for wmsg in warnings:
            note(wmsg)
        return

    out = Path(args.output).expanduser().resolve()
    if args.transparent and out.suffix.lower() in (".jpg", ".jpeg"):
        die("--transparent needs .png or .webp output")
    targets = [out] if args.n == 1 else [out.with_name(f"{out.stem}-{i}{out.suffix}") for i in range(1, args.n + 1)]
    check_endpoint()
    recs = read_history()

    inputs_info, images = [], []
    for spec in args.image:
        images.append(to_data_url(spec))
        inputs_info.append({"spec": short_spec(spec), "sha256": INPUT_SHA.get(spec)})
    parent, parent_id, depth = chain_info(args.image, recs)
    if depth >= 3:
        warnings.append(f"edit drift: {ordinal(depth)} edit of an edit; go back to the best source and apply the combined change")
    cache_key = make_cache_key(final_prompt, [i["sha256"] or "" for i in inputs_info], ratio, exact, args.transparent, key)

    # dedupe cache (only -n 1)
    cached_rec = cached_src = None
    if args.n == 1 and not args.fresh and all(i["sha256"] for i in inputs_info):
        cached_rec, cached_src = find_cached(recs, cache_key, out.suffix)
    if not args.force:
        for t in targets:
            if t.exists() and not (cached_src and cached_src == t):
                die(f"{t} exists (use --force or a new name like {t.stem}-v2{t.suffix})")
    if cached_rec:
        for wmsg in warnings:
            note(wmsg)
        return emit_cached(args, out, cached_rec, cached_src, cache_key, final_prompt, prompt, inputs_info, key, warnings)

    for wmsg in warnings:
        note(wmsg)
    check_budget(args.n, args.max_per_day, recs)
    out.parent.mkdir(parents=True, exist_ok=True)
    size = api_size(ratio) if ratio is not None else "1024x1024"
    access_token()  # fail fast on auth before spawning workers
    ids = {t: uuid.uuid4().hex[:8] for t in targets}
    flags = flags_dict(args, key)

    def run(target):
        t0 = time.time()
        payload = call_api(final_prompt, size, images, args.timeout)
        items = payload.get("data") or []
        b64 = items[0].get("b64_json") if items and isinstance(items[0], dict) else None
        if not b64:
            raise CliError("response had no image data", "E_HTTP", quota=payload.get("_quota"),
                           request_id=payload.get("_request_id"))
        raw = base64.b64decode(b64)
        meta = {"id": ids[target], "version": __version__, "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "prompt": prompt, "final_prompt_sha256": hashlib.sha256(final_prompt.encode()).hexdigest(),
                "flags": flags, "request_id": payload.get("_request_id"), "parent": parent, "parent_id": parent_id,
                "depth": depth}
        finalize(raw, target, exact, args.transparent, key, meta)
        return target, time.time() - t0, payload, png_size(raw)

    failures, errors = 0, []
    CACHE.mkdir(parents=True, exist_ok=True)
    with Heartbeat(), cf.ThreadPoolExecutor(max_workers=len(targets)) as pool:
        futures = {pool.submit(run, t): t for t in targets}
        for fut in cf.as_completed(futures):
            target = futures[fut]
            try:
                path, secs, payload, raw_size = fut.result()
            except Exception as e:
                err = e if isinstance(e, CliError) else CliError(f"{type(e).__name__}: {e}", "E_INTERNAL")
                failures += 1
                errors.append(err)
                report_error(err, path=target, hint=len(targets) == 1)
                append_history(base_record(ids[target], args, prompt, final_prompt, flags, inputs_info, target, parent,
                                           parent_id, depth, cache_key, "error", err.quota, err.request_id, err.err))
                continue
            dims = identify(path)
            pv = preview(path)
            qh = payload.get("_quota") or {}
            pct = quota_pct(qh)
            aspect_warn = []
            if ratio is not None and raw_size and raw_size[1]:
                got = raw_size[0] / raw_size[1]
                if abs(got / float(ratio) - 1) > 0.08:
                    aspect_warn.append(f"aspect drift: got {got:.2f}, asked {float(ratio):.2f}")
            for wmsg in aspect_warn:
                note(wmsg)
            rec = base_record(ids[path], args, prompt, final_prompt, flags, inputs_info, path, parent, parent_id, depth,
                              cache_key, "ok", qh, payload.get("_request_id"), None)
            rec.update({"out_sha256": sha256_file(path), "raw_size": "x".join(map(str, raw_size)) if raw_size else None,
                        "final_size": dims, "seconds": round(secs, 1), "api_equiv_usd": api_price(),
                        "quality": payload.get("quality")})
            emit_result(path, dims, secs, pv, pct, False, rec, warnings + aspect_warn)
    if failures:
        if failures < len(targets):
            sys.exit(2)
        codes = {e.exit_code for e in errors}
        sys.exit(codes.pop() if len(codes) == 1 else 1)


def base_record(img_id, args, prompt, final_prompt, flags, inputs_info, out, parent, parent_id, depth, cache_key,
                status, quota, request_id, error):
    return {"id": img_id, "ts": datetime.now().astimezone().isoformat(timespec="seconds"), "version": __version__,
            "prompt": prompt, "final_prompt": final_prompt, "flags": flags, "inputs": inputs_info, "out": str(out),
            "out_sha256": None, "raw_size": None, "final_size": None, "seconds": None, "request_id": request_id,
            "quota": quota or {}, "parent": parent, "parent_id": parent_id, "depth": depth, "status": status,
            "error": error, "api_equiv_usd": 0, "cache_key": cache_key}


def emit_result(path, dims, secs, pv, pct, cached, rec, warnings):
    """Print the result line (or JSON object) for one image and append its ledger record."""
    append_history(rec)
    if JSON_MODE:
        w, h = parse_dims(dims)
        print(json.dumps({"path": str(path), "width": w, "height": h, "seconds": round(secs, 1),
                          "preview": str(pv) if pv else None, "request_id": rec.get("request_id"),
                          "quota_pct": pct, "cached": cached, "warnings": warnings, "id": rec["id"]},
                         ensure_ascii=False), flush=True)
    else:
        print(result_line(path, dims, secs, pv, pct, cached), flush=True)


def emit_cached(args, out, cached_rec, src, cache_key, final_prompt, prompt, inputs_info, key, warnings):
    if src != out:
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, out)
    flags = flags_dict(args, key)
    rec = base_record(uuid.uuid4().hex[:8], args, prompt, final_prompt, flags, inputs_info, out,
                      cached_rec.get("parent"), cached_rec.get("parent_id"), cached_rec.get("depth", 0), cache_key,
                      "cached", None, cached_rec.get("request_id"), None)
    dims = identify(out)
    rec.update({"out_sha256": cached_rec.get("out_sha256"), "final_size": dims, "seconds": 0,
                "raw_size": cached_rec.get("raw_size")})
    note("cached: same prompt, inputs and settings as before; no image spent (--fresh renders a new sample)")
    emit_result(out, dims, 0, preview(out), None, True, rec, warnings)


if __name__ == "__main__":
    main()
