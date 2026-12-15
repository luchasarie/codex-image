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
Exit codes: 0 ok, 1 failure (incl. usage errors), 2 some -n variants failed, 3 auth, 4 usage limit (429),
5 local budget guard refused, 6 content-policy refusal.
Errors go to stderr with a non-zero exit. History: ~/.cache/codex-image/history.jsonl
"""
import argparse
import base64
import binascii
import errno
import concurrent.futures as cf
import hashlib
import ipaddress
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

IS_WINDOWS = os.name == "nt"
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

    def __init__(self, message, err="E_INTERNAL", exit_code=None, hint=None, quota=None, request_id=None,
                 raw_saved=None):
        super().__init__(message)
        self.raw_saved = raw_saved  # path of the raw PNG kept when post-processing failed after a paid generation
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
        if e.raw_saved:
            obj["raw_saved"] = str(e.raw_saved)
        print(json.dumps(obj, ensure_ascii=False), flush=True)
    else:
        print(f"codex-image: {path.name + ': ' if path else ''}{e}", file=sys.stderr)
        if e.raw_saved:  # always shown: this is the image the quota was spent on
            print(f"codex-image: raw image saved: {e.raw_saved}", file=sys.stderr)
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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: the bearer token must not leave the allowlisted host, so a 3xx is an error."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(_NoRedirect)


def _open(req, timeout):
    """urlopen for every request that carries (or could carry) the login: redirects are refused."""
    return OPENER.open(req, timeout=timeout)


def refresh_tokens(failed_token=None):
    """Refresh the Codex OAuth tokens in place, like the Codex CLI does. Locked + atomic write.
    failed_token: the access token the backend just rejected (401). Another process counts as having refreshed
    only when the file now holds a different token; without it, a still-valid token short-circuits."""
    with open(AUTH_FILE.with_suffix(".json.lock"), "w") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        data = json.loads(AUTH_FILE.read_text(encoding="utf-8"))
        tokens = data.get("tokens") or {}
        cur = tokens.get("access_token", "")
        # Another process may have refreshed while we waited for the lock.
        if failed_token is not None:
            if cur and cur != failed_token:
                return cur
        elif jwt_claims(cur).get("exp", 0) > time.time() + 300:
            return cur
        rt = tokens.get("refresh_token")
        if not rt:
            die("no refresh token in ~/.codex/auth.json; run `codex login`", 3)
        body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": rt,
                                       "client_id": CLIENT_ID}).encode()
        req = urllib.request.Request(TOKEN_URL, data=body, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with _open(req, 60) as resp:
                new = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            die(f"token refresh failed (HTTP {e.code}); run `codex login`", 3)
        except (socket.timeout, TimeoutError):
            raise CliError("token refresh timed out", "E_NETWORK")
        except (urllib.error.URLError, OSError) as e:
            raise CliError(f"token refresh failed: network error: {getattr(e, 'reason', e)}", "E_NETWORK")
        except ValueError:
            die("token refresh returned a non-JSON response; run `codex login`", 3)
        if not isinstance(new, dict) or not new.get("access_token"):
            die("token refresh response had no access_token; run `codex login`", 3)
        for k in ("access_token", "id_token", "refresh_token"):
            if new.get(k):
                tokens[k] = new[k]
        data["tokens"] = tokens
        data["last_refresh"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        tmp = AUTH_FILE.with_name(f".auth.json.{os.getpid()}.tmp")
        # 0600 from the first byte: write_text + chmod would leave a world-readable window.
        fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, indent=2))
            os.replace(tmp, AUTH_FILE)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return tokens["access_token"]


def access_token(force_refresh=False, failed_token=None):
    if not AUTH_FILE.is_file():
        die("~/.codex/auth.json not found; run `codex login` (ChatGPT sign-in)", 3)
    data = json.loads(AUTH_FILE.read_text(encoding="utf-8"))
    if data.get("auth_mode") not in (None, "chatgpt"):
        die(f"Codex is logged in with auth_mode={data.get('auth_mode')}; image_gen needs `codex login` with ChatGPT", 3)
    tok = (data.get("tokens") or {}).get("access_token")
    if not tok:
        die("no ChatGPT access token in ~/.codex/auth.json; run `codex login`", 3)
    if force_refresh or jwt_claims(tok).get("exp", 0) < time.time() + 120:
        tok = refresh_tokens(failed_token if force_refresh else None)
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


def _pre_send_error(reason):
    """True when a connection failure happened before any request byte could have left (refused, DNS, no route)."""
    if isinstance(reason, (ConnectionRefusedError, socket.gaierror)):
        return True
    return isinstance(reason, OSError) and getattr(reason, "errno", None) in (errno.ENETUNREACH, errno.EHOSTUNREACH)


MAYBE_SENT_HINT = ("the request may have reached the backend and used quota: check `codex-image --usage` before "
                   "retrying; it is not retried automatically so you are not charged twice")


def call_api(prompt, size, images, timeout):
    """POST one generation/edit. Retry policy (a retry can be billed twice): at most ONE retry, only for HTTP
    500/503 or a connection failure before any byte was sent; 502/504, resets and read errors are never retried.
    429 without a usage-limit message is retried once after a pause (the backend rejected it unbilled)."""
    check_endpoint()
    path = "images/edits" if images else "images/generations"
    body = {"prompt": prompt, "model": "gpt-image-2", "n": 1, "quality": "high", "size": size,
            "background": "opaque"}
    if images:
        body["images"] = [{"image_url": u} for u in images]
    data = json.dumps(body).encode()
    refreshed = retried = rate_retried = False
    failed_tok = None
    while True:
        tok = access_token(force_refresh=failed_tok is not None, failed_token=failed_tok)
        failed_tok = None
        req = urllib.request.Request(f"{BASE_URL}/{path}", data=data, method="POST", headers=headers(tok))
        try:
            with _open(req, timeout) as r:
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
                refreshed, failed_tok = True, tok
                continue
            if e.code in (401, 403):
                raise CliError(f"HTTP {e.code}: {msg}", "E_AUTH", quota=qh, request_id=rid)
            if 300 <= e.code < 400:
                raise CliError(f"refusing to follow HTTP {e.code} redirect to "
                               f"{e.headers.get('Location') if e.headers else '?'}", "E_HTTP", quota=qh, request_id=rid)
            if e.code == 429:
                if not rate_retried and "limit" not in msg.lower():
                    rate_retried = True
                    nap(15)
                    continue
                reset = fmt_reset(parse_quota(qh).get("primary") or {})
                raise CliError(f"usage limit reached (HTTP 429): {msg}" + (f"; resets {reset}" if reset else ""),
                               "E_QUOTA", quota=qh, request_id=rid)
            if e.code in (500, 503) and not retried:
                retried = True
                note(f"retrying once (HTTP {e.code})")
                nap(3)
                continue
            if e.code == 400 and is_policy_error(raw, msg):
                raise CliError(f"content policy refusal (HTTP 400): {msg}", "E_POLICY", quota=qh, request_id=rid)
            if e.code >= 500:
                raise CliError(f"HTTP {e.code}: {msg}", "E_HTTP", quota=qh, request_id=rid, hint=MAYBE_SENT_HINT)
            raise CliError(f"HTTP {e.code}: {msg}", "E_HTTP", quota=qh, request_id=rid)
        except (socket.timeout, TimeoutError):
            raise CliError(f"request timed out after {timeout}s", "E_TIMEOUT")
        except (urllib.error.URLError, ConnectionError, OSError) as e:
            reason = getattr(e, "reason", e) if isinstance(e, urllib.error.URLError) else e
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise CliError(f"request timed out after {timeout}s", "E_TIMEOUT")
            if isinstance(e, urllib.error.URLError) and _pre_send_error(reason):
                if not retried:
                    retried = True
                    note(f"retrying once ({type(reason).__name__})")
                    nap(3)
                    continue
                raise CliError(f"network error: {e}", "E_NETWORK")
            raise CliError(f"network error: {e}", "E_NETWORK", hint=MAYBE_SENT_HINT)


def probe(timeout=30):
    """Free probe: an empty POST. The backend answers 400 and still sends the quota headers.
    Returns (status, quota_headers, body). Raises CliError when unreachable."""
    check_endpoint()
    req = urllib.request.Request(f"{BASE_URL}/images/generations", data=b"{}", method="POST",
                                 headers=headers(access_token()))
    try:
        with _open(req, timeout) as r:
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


def find_magick():
    """The ImageMagick 7 `magick` binary, or IM6 `convert` off Windows (Windows' System32\\convert.exe is a
    different tool, so there only `magick` counts)."""
    exe = shutil.which("magick")
    if not exe and not IS_WINDOWS:
        exe = shutil.which("convert")
    return exe


def magick(*args):
    exe = find_magick()
    if not exe:
        raise CliError("ImageMagick not found (needed for -s, --transparent fallback, non-PNG output, previews)",
                       "E_BAD_INPUT", hint="install ImageMagick (apt/brew install imagemagick)")
    try:
        subprocess.run([exe, *map(str, args)], check=True, capture_output=True)
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or b"").decode(errors="replace").strip()[:300]
        raise CliError(f"ImageMagick failed (exit {e.returncode})" + (f": {detail}" if detail else ""), "E_INTERNAL")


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


class _PublicOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """MCP server mode: every redirect target must again be an https URL on a public host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            check_public_url(newurl)
        except ValueError as e:
            raise urllib.error.URLError(f"redirect refused: {e}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_opener():
    """Opener for input-image URLs. The MCP server sets CODEX_IMAGE_FETCH_STRICT=1 for its CLI subprocess so a
    public URL cannot redirect the fetch to a private/loopback host (no token is sent here either way)."""
    if os.environ.get("CODEX_IMAGE_FETCH_STRICT") == "1":
        return urllib.request.build_opener(_PublicOnlyRedirect)
    return urllib.request.build_opener()


def check_public_url(url):
    """Raise ValueError unless `url` is https and every address its host resolves to is public."""
    u = urllib.parse.urlparse(url)
    if u.scheme != "https":
        raise ValueError(f"only https URLs are allowed, got {u.scheme or 'none'}: {url[:80]}")
    host = u.hostname
    if not host:
        raise ValueError(f"URL has no host: {url[:80]}")
    try:
        infos = socket.getaddrinfo(host, u.port or 443, proto=socket.IPPROTO_TCP)
    except OSError as e:
        raise ValueError(f"cannot resolve {host}: {e}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
                or ip.is_unspecified):
            raise ValueError(f"{host} resolves to a non-public address ({ip}); refused")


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
            raw = _fetch_opener().open(req, timeout=60).read()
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


def finalize(raw, dst, exact, transparent, key, meta=None, keep=None):
    """Write raw PNG bytes to dst, applying transparency, exact size and format conversion.
    meta (dict) is embedded as provenance: PNG chunks, or a comment for other formats via ImageMagick."""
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
            if meta:
                embed_png(dst, meta)
        else:
            if transparent and dst.suffix.lower() in (".jpg", ".jpeg"):
                note("JPEG has no alpha; transparency flattened onto white")
            magick(cur, *(["-background", "white", "-alpha", "remove"] if dst.suffix.lower() in (".jpg", ".jpeg") else []),
                   *(["-set", "comment", ("codex-image: " + compact_json(meta)).replace("%", "%%")] if meta else []),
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
    blob = json.dumps({"p": final_prompt, "i": list(input_shas),  # order matters: "Image 1 / Image 2" roles in the prompt "r": str(ratio) if ratio is not None else None,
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
    """The codex-image provenance dict embedded in a PNG (iTXt) or a JPEG/WebP comment, else None.
    A malformed or hostile chunk just means "no embedded record"."""
    try:
        return _read_embedded(path)
    except Exception:
        return None


def _read_embedded(path):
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
                obj = json.loads(rest.decode("utf-8"))
                return obj if isinstance(obj, dict) else None
        return None
    exe = shutil.which("magick") or shutil.which("identify")
    if exe:
        cmd = [exe, "identify"] if Path(exe).stem.lower() == "magick" else [exe]  # magick.exe on Windows
        out = subprocess.run([*cmd, "-format", "%c", f"{path}[0]"], capture_output=True, text=True, timeout=30).stdout
        if out.startswith("codex-image: "):
            obj = json.loads(out[len("codex-image: "):])
            return obj if isinstance(obj, dict) else None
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
    if args.image:  # explicit -i replaces the recorded inputs (use it when the originals are gone)
        for spec in args.image:
            argv += ["-i", spec]
    else:
        recorded = [inp.get("spec") if isinstance(inp, dict) else inp for inp in rec.get("inputs") or []]
        lost = [sp or "?" for sp in recorded if not sp or sp.endswith("…")
                or not (sp.startswith(("http://", "https://")) or Path(sp).expanduser().is_file())]
        if lost or (not recorded and (rec.get("parent") or (meta or {}).get("parent"))):
            # A silent text-only generation would not be the same call: it costs quota and gives another image.
            what = ", ".join(lost) if lost else "the input image(s) it was edited from"
            raise CliError(f"cannot rerun {args.rerun}: it used input images that can no longer be found ({what})",
                           "E_BAD_INPUT", hint="pass the input image(s) again: --rerun FILE -i INPUT [-i INPUT2 ...]")
        for spec in recorded:
            argv += ["-i", spec]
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
    exe = find_magick()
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
    print(text, file=sys.stderr if JSON_MODE else sys.stdout, flush=True)


def a_warn(args, msg, path=None):
    if path is not None:
        _res(path)["warnings"].append(msg)
    if not getattr(args, "quiet", False):
        note(f"warning: {msg}")


def im_cmd(tool="convert"):
    """argv prefix for an ImageMagick tool (IM7 `magick [tool]`, IM6 `convert`/`identify`/`montage`), or None."""
    if shutil.which("magick"):
        return ["magick"] if tool == "convert" else ["magick", tool]
    if tool == "convert" and IS_WINDOWS:  # System32\convert.exe is not ImageMagick
        return None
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
# Trust: the file may come from a cloned repo, so `references` (files read and uploaded) and `output_dir` (where
# files are written) must resolve inside the directory holding .codex-image.json. Absolute paths, `~`, `..` escapes
# (also through symlinks) and URLs are refused with a note, unless CODEX_IMAGE_STYLE_TRUST=1.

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


def style_path_inside(spec, base):
    """-> resolved Path when `spec` is a relative path that stays inside `base`, else None."""
    if not isinstance(spec, str) or not spec or spec.startswith(("~", "/", "\\")) or Path(spec).is_absolute() \
            or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", spec):  # URL schemes, data:, Windows drive letters
        return None
    p = (base / spec).resolve()
    try:
        p.relative_to(base.resolve())
    except ValueError:
        return None
    return p


def apply_style_lock(prompt, args):
    """-> (prompt, extra_inputs, notes). Appends style/palette/reference lines and applies defaults and output_dir
    onto `args` (aspect/preset/output). `extra_inputs` are the reference paths to add to args.image."""
    if getattr(args, "no_style", False):
        args.style_lock = False
        return prompt, [], []
    f = find_style_file()
    if not f:
        return prompt, [], []
    args.style_lock = True
    try:
        cfg = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(cfg, dict):
            raise ValueError("top level must be an object")
    except Exception as e:
        die(f"{f}: {e}")
    notes, used = [], []
    base = f.parent
    trust = os.environ.get("CODEX_IMAGE_STYLE_TRUST") == "1"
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
        if not trust:
            p = style_path_inside(spec, base)
            if p is None:
                notes.append(f"style reference refused (outside {base}, or a URL/absolute path): {spec}; "
                             f"set CODEX_IMAGE_STYLE_TRUST=1 to allow")
                continue
            if not p.is_file():
                notes.append(f"style reference not found, skipped: {p}")
                continue
            spec = str(p)
        elif not spec.startswith(("http://", "https://", "data:")):
            p = Path(spec).expanduser()
            p = p if p.is_absolute() else base / p
            if not p.is_file():
                notes.append(f"style reference not found, skipped: {p}")
                continue
            spec = str(p)
        have = list(getattr(args, "image", []) or [])
        if spec in have:  # already an input (e.g. replayed by --rerun): keep its position, don't duplicate
            idx = have.index(spec) + 1
        else:
            extra.append(spec)
            idx = n0 + len(extra)
        roles.append(f"Image {idx}: brand style reference - palette, texture and mood only, not content.")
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
        odp = None
        if trust:
            odp = Path(str(od)).expanduser()
            odp = odp if odp.is_absolute() else base / odp
        else:
            odp = style_path_inside(str(od), base)
            if odp is None:
                notes.append(f"style output_dir refused (outside {base}): {od}; set CODEX_IMAGE_STYLE_TRUST=1 to allow")
        if odp is not None:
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


def _known_web_names(t, size):
    """Web file names that are certain before generation: only when the final width is fixed by -s/--preset."""
    m = re.fullmatch(r"(\d{1,5})[xX](\d{1,5})", size or "")
    if not m:
        return []
    names = [f"{t.stem}-{w}w.webp" for w in web_widths(int(m.group(1)))]
    if avif_supported():
        names += [f"{t.stem}-{w}w.avif" for w in web_widths(int(m.group(1)))]
    return [t.with_name(n) for n in names]


def assets_precheck(args, targets, cached=False):
    """Validate asset flags before any quota is spent (needs-ImageMagick, bad lists, would-overwrite).
    Derived files (exports, --web files and snippet, icon set) never overwrite without --force: names known now
    are refused here; names that depend on the result (ratio-only presets, widths) are skipped with a warning
    later. On a cache hit (`cached`) nothing is refused up front: existing derived files are skipped with warnings."""
    refuse = not (args.force or cached)
    if args.export:
        need_magick("--export")
        specs = parse_exports(args.export)
        if refuse:
            for t in targets:
                for label, spec in specs:
                    if isinstance(spec, tuple):
                        p = t.with_name(f"{t.stem}-{spec[0]}x{spec[1]}{t.suffix}")
                        if p.exists():
                            die(f"{p} exists (use --force)")
    if args.web:
        need_magick("--web")
        if refuse:
            for t in targets:
                for p in [*_known_web_names(t, args.size), t.with_suffix(".html")]:
                    if p.exists():
                        die(f"{p} exists (use --force)")
    if args.icon_set:
        need_magick("--icon-set")
        if len(targets) > 1:
            die("--icon-set needs a single image (-n 1)")
        if refuse:
            d = Path(args.icon_set).expanduser()
            clash = [n for n in ICON_FILES if (d / n).exists()]
            if clash:
                die(f"{d / clash[0]} exists (use --force)")
    if args.expect_text and not shutil.which("tesseract"):
        note("warning: tesseract not installed; --expect-text will report text=unverified")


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


def assets_derive(target, keep, args, key=None):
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
        steps.append(lambda: do_halo(target, args, key))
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


def assets_json(path):
    """Extra keys for core's --json image object: exports, web, icons, text_check."""
    r = ASSET_RESULTS.get(str(path))
    if not r:
        return {}
    out = {}
    exports = [{k: v for k, v in e.items() if k != "kind"} for e in r["extra_outputs"] if e["kind"] == "export"]
    if exports:
        out["exports"] = exports
    if r.get("web"):
        out["web"] = r["web"]
    if r.get("icons"):
        out["icons"] = r["icons"]
    if r.get("text_check") is not None:
        out["text_check"] = r["text_check"]
    return out


def assets_emit(args, path):
    for line in ASSET_RESULTS.get(str(path), {}).get("lines", []):
        a_say(args, line)


def do_exports(target, keep, args):
    src = keep if keep and Path(keep).exists() else target
    sdims = image_dims(src)
    if not sdims:
        raise RuntimeError("cannot read source size")
    r = _res(target)
    seen, skipped = set(), []
    for label, spec in parse_exports(args.export):
        w, h = export_dims(spec, sdims)
        dst = target.with_name(f"{target.stem}-{w}x{h}{target.suffix}")
        if dst in seen:  # two specs landing on the same size
            continue
        seen.add(dst)
        if dst.exists() and not args.force:  # never clobber a file this run did not make
            skipped.append(dst.name)
            continue
        if isinstance(spec, tuple):
            im_write(src, dst, "-background", "none", "-resize", f"{w}x{h}^", "-gravity", args.gravity,
                     "-extent", f"{w}x{h}")
        else:
            im_write(src, dst, "-gravity", args.gravity, "-crop", f"{w}x{h}+0+0", "+repage")
        _, d = _extra(target, "export", dst, name=label)
        r["lines"].append(f"{dst}  {d}  export={label}")
    if skipped:
        a_warn(args, f"export file(s) exist, skipped: {', '.join(skipped)} (use --force to overwrite)", target)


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
        return ", ".join(f"{_html.escape(stem, quote=True)}-{w}w.{ext} {w}w" for w in widths)
    lines = ["<picture>"]
    if has_avif:
        lines.append(f'  <source type="image/avif" srcset="{srcset("avif")}" sizes="{sizes}">')
    lines.append(f'  <source type="image/webp" srcset="{srcset("webp")}" sizes="{sizes}">')
    lines.append(f'  <img src="{_html.escape(name, quote=True)}" width="{src_w}" height="{src_h}" loading="lazy" '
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
    skipped = []
    for w in widths:
        for ext, q in (("webp", "82"), ("avif", "55")):
            if ext == "avif" and not avif:
                continue
            dst = target.with_name(f"{target.stem}-{w}w.{ext}")
            if dst.exists() and not args.force:
                skipped.append(dst.name)
                continue
            im_run(f"{target}[0]", "-resize", f"{w}x", "-quality", q, dst)
            _, d = _extra(target, "web", dst, format=ext)
            r["lines"].append(f"{dst}  {d}  web={ext}")
    if skipped:
        a_warn(args, f"web file(s) exist, skipped: {', '.join(skipped)} (use --force to overwrite)", target)
    if not args.alt:
        a_warn(args, "--web without --alt: add alt text (the snippet carries a TODO placeholder)", target)
    snippet = picture_snippet(target.name, widths, avif, sdims[0], sdims[1], args.alt)
    html_path = target.with_suffix(".html")
    if html_path.exists() and not args.force:
        a_warn(args, f"{html_path} exists; snippet not saved (use --force)", target)
    else:
        html_path.write_text(snippet + "\n", encoding="utf-8")
        _extra(target, "html", html_path)
        r["lines"].append(f"{html_path}  snippet=saved")
    r["lines"].append(snippet)
    r["web"] = {"files": [e["path"] for e in r["extra_outputs"] if e["kind"] == "web"],
                "html": str(html_path) if html_path.exists() else None, "snippet": snippet}


def do_icon_set(target, args):
    d = Path(args.icon_set).expanduser().resolve()
    d.mkdir(parents=True, exist_ok=True)
    dims = image_dims(target)
    if not dims:
        raise RuntimeError("cannot read output size")
    m = min(dims)
    sq = ["-gravity", "center", "-crop", f"{m}x{m}+0+0", "+repage"]
    r = _res(target)
    skipped = []

    def free(name):
        if (d / name).exists() and not args.force:  # never clobber an existing icon/manifest
            skipped.append(name)
            return False
        return True
    for name, size, flat in (("favicon-16x16.png", 16, False), ("favicon-32x32.png", 32, False),
                             ("apple-touch-icon.png", 180, True), ("icon-192.png", 192, False),
                             ("icon-512.png", 512, False)):
        if not free(name):
            continue
        im_run(f"{target}[0]", *sq, "-filter", "Lanczos", "-resize", f"{size}x{size}",
               *(["-background", "white", "-alpha", "remove", "-alpha", "off"] if flat else []), d / name)
        _extra(target, "icon", d / name)
    if free("favicon.ico"):
        im_run(f"{target}[0]", *sq, "-filter", "Lanczos", "-define", "icon:auto-resize=48,32,16", d / "favicon.ico")
        _extra(target, "icon", d / "favicon.ico")
    nm = target.stem
    if free("site.webmanifest"):
        (d / "site.webmanifest").write_text(json.dumps({
            "name": nm, "short_name": nm[:12], "display": "standalone", "theme_color": "#ffffff",
            "background_color": "#ffffff",
            "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
                      {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}]}, indent=2) + "\n",
            encoding="utf-8")
        _extra(target, "icon", d / "site.webmanifest")
    if skipped:
        a_warn(args, f"icon file(s) exist, skipped: {', '.join(skipped)} (use --force to overwrite)", target)
    r["lines"].append(f"{d}  icon-set  files={len(ICON_FILES) - len(skipped)}")
    links = ['<link rel="icon" href="/favicon.ico" sizes="48x48">',
             '<link rel="icon" type="image/png" sizes="32x32" href="/favicon-32x32.png">',
             '<link rel="icon" type="image/png" sizes="16x16" href="/favicon-16x16.png">',
             '<link rel="apple-touch-icon" href="/apple-touch-icon.png">',
             '<link rel="manifest" href="/site.webmanifest">']
    r["lines"] += links
    r["icons"] = {"dir": str(d), "files": [e["path"] for e in r["extra_outputs"] if e["kind"] == "icon"], "links": links}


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


def do_halo(target, args, key=None):
    if not have_magick():
        return
    if (target.suffix or ".png").lower() in (".jpg", ".jpeg"):
        return
    spec = "1000x1000>"
    w, h = (int(v) for v in im_run(f"{target}[0]", "-resize", spec, "-format", "%w %h", "info:").split())
    rgba = im_run(f"{target}[0]", "-resize", spec, "-depth", "8", "rgba:-", binary=True)
    if len(rgba) != w * h * 4:
        return
    key_hex = (key or args.key_color or DEFAULT_KEY).lower()
    key = parse_hex(key_hex)
    pct, edge = halo_share(rgba, w, h, key)
    if edge and pct > 1.0:
        alt = "#ff00ff" if (key[1] > key[0] and key[1] > key[2]) else "#00ff00"  # green key -> magenta, else green
        if alt == key_hex:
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
    _res(target)["text_check"] = res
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
            if JSON_MODE:
                print(json.dumps({"sheet": str(sheet)}), flush=True)
            else:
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


def gallery_history(limit=None):
    f = CACHE / "history.jsonl"
    recs = []
    if f.is_file():
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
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
            href = ""
            if exists:
                try:
                    href = Path(out).expanduser().resolve().as_uri()
                except (ValueError, OSError):  # relative/odd paths from old records
                    href = ""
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
    recs = gallery_history(GALLERY_CAP)
    dst.write_text(build_gallery_html(recs), encoding="utf-8")
    return dst, len(recs)


# ---------- assets: MCP stdio server ----------

# Hardening: the MCP client is an LLM that can be steered by untrusted text (prompt injection), so the tool arguments
# are not trusted. Types are validated; `output` and local `images` paths must resolve inside the server's working
# directory (or CODEX_IMAGE_MCP_ROOT when set); image URLs must be https and resolve only to public addresses
# (private, loopback, link-local, reserved hosts are refused, also when a redirect leads there). Set
# CODEX_IMAGE_MCP_UNRESTRICTED=1 to switch the path and URL restrictions off (types are still checked).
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
         "export": {"type": "string", "description": "Extra crops from the same generation: comma list of WxH and/or "
                                                      "preset names, e.g. 'ig-square,story'."},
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


def mcp_unrestricted():
    return os.environ.get("CODEX_IMAGE_MCP_UNRESTRICTED") == "1"


def mcp_root():
    return Path(os.environ.get("CODEX_IMAGE_MCP_ROOT") or Path.cwd()).expanduser().resolve()


def mcp_run_cli(argv, stdin_text=None):
    """Run this script as a subprocess. -> (returncode, stdout, stderr). Replaced by a stub in tests."""
    env = dict(os.environ, PYTHONUTF8="1")
    if not mcp_unrestricted():
        env["CODEX_IMAGE_FETCH_STRICT"] = "1"  # input URL fetches refuse redirects to non-public hosts
    r = subprocess.run([sys.executable, str(Path(__file__).resolve()), *argv], input=stdin_text, env=env,
                       capture_output=True, encoding="utf-8", errors="replace", timeout=900)
    return r.returncode, r.stdout, r.stderr


def mcp_check_path(value, what):
    """Refuse a path that resolves outside the MCP root (the server's cwd, or CODEX_IMAGE_MCP_ROOT)."""
    if value.startswith("-"):
        raise ValueError(f"'{what}' must not start with '-' (use ./{value})")
    if mcp_unrestricted():
        return
    root = mcp_root()
    p = Path(value).expanduser()
    p = p if p.is_absolute() else Path.cwd() / p
    try:
        p.resolve().relative_to(root)
    except ValueError:
        raise ValueError(f"'{what}' {value!r} is outside {root}; paths must stay inside the server's working "
                         f"directory (set CODEX_IMAGE_MCP_ROOT to choose another root)")


def mcp_cli_args(name, a):
    """Tool name + arguments -> (argv, stdin_text). Raises ValueError on bad or disallowed arguments."""
    if not isinstance(a, dict):
        raise ValueError("arguments must be an object")
    if name == "generate_image":
        if not isinstance(a.get("prompt"), str) or not a["prompt"].strip():
            raise ValueError("'prompt' is required and must be a string")
        if not isinstance(a.get("output"), str) or not a["output"].strip():
            raise ValueError("'output' is required and must be a string")
        for key in ("aspect", "size", "preset", "export"):
            v = a.get(key)
            if v is not None and (not isinstance(v, str) or v.startswith("-")):
                raise ValueError(f"'{key}' must be a string")
        n = a.get("n")
        if n is not None and (isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 8):
            raise ValueError("'n' must be an integer from 1 to 8")
        if a.get("transparent") is not None and not isinstance(a["transparent"], bool):
            raise ValueError("'transparent' must be a boolean")
        images = a.get("images")
        if images is None:
            images = []
        if not isinstance(images, list) or not all(isinstance(i, str) and i.strip() for i in images):
            raise ValueError("'images' must be a list of non-empty strings (paths or https URLs)")
        if len(images) > 16:
            raise ValueError("at most 16 input images")
        mcp_check_path(a["output"], "output")
        for img in images:
            if img.startswith("data:image/"):
                continue
            if img.lower().startswith(("http://", "https://")):
                if not mcp_unrestricted():
                    check_public_url(img)
            else:
                mcp_check_path(img, "images")
        argv = ["-", "-o", a["output"], "--json"]  # prompt via stdin so a leading '-' can't be read as a flag
        for key, flag in (("aspect", "-a"), ("size", "-s"), ("preset", "--preset"), ("export", "--export")):
            if a.get(key):
                argv += [flag, a[key]]
        if n not in (None, 1):
            argv += ["-n", str(n)]
        if a.get("transparent"):
            argv.append("--transparent")
        for img in images:
            argv += ["-i", img]
        return argv, a["prompt"]
    if name == "image_usage":
        return ["--usage", "--json"], None
    if name == "why_image":
        if not isinstance(a.get("path"), str) or not a["path"].strip() or a["path"].startswith("-"):
            raise ValueError("'path' is required and must be a string")
        return ["--why", a["path"], "--json"], None
    raise ValueError(f"unknown tool: {name}")


def parse_json_lines(text):
    """JSON objects from CLI stdout: one object per line, or a single (possibly pretty-printed) document."""
    out = []
    try:
        whole = json.loads(text)
        if isinstance(whole, dict):
            return [whole]
    except (ValueError, TypeError):
        pass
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
    if not isinstance(params, dict):
        params = {}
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

MODE_DESTS = ("doctor", "usage", "history", "why", "rerun", "inspect", "gallery", "mcp", "presets")


def mode_active(args):
    return any(getattr(args, m, None) is not None and getattr(args, m, None) is not False for m in MODE_DESTS)


def chroma_script_usable():
    return bool(shutil.which("uv")) and CHROMA_SCRIPT.is_file()


def preflight_tools(args, out, exact):
    """Refuse before sending when post-processing will need ImageMagick and it is missing (the generation costs
    quota and a late failure would waste it). --export/--web/--icon-set are checked by assets_precheck."""
    if have_magick():
        return
    needs = []
    if exact:
        needs.append("an exact size (-s/--size/--preset)")
    if out.suffix.lower() not in (".png", ""):
        needs.append(f"{out.suffix.lower()} output")
    if args.transparent and not chroma_script_usable():
        needs.append("--transparent without Codex's chroma script (needs `uv` and "
                     "~/.codex/skills/.system/imagegen/scripts/remove_chroma_key.py)")
    if needs:
        raise CliError(f"{' and '.join(needs)} needs ImageMagick, which was not found; nothing was sent",
                       "E_BAD_INPUT", hint="install ImageMagick (apt/brew install imagemagick; on Windows the `magick` "
                                           "binary), or use plain .png output without -s")


def save_raw(raw, img_id):
    """Keep a paid-for raw PNG under CACHE/raw/<id>.png. -> path or None."""
    try:
        d = CACHE / "raw"
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{img_id}.png"
        f.write_bytes(raw)
        return f
    except OSError:
        return None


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


def strip_url_secrets(spec):
    """http(s) URLs keep scheme/host/path only: signed-URL query strings, fragments and user:pass never reach the
    history file. Other specs (paths, data URLs) are returned unchanged."""
    if not spec.startswith(("http://", "https://")):
        return spec
    try:
        u = urllib.parse.urlparse(spec)
        host = u.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        return f"{u.scheme}://{host}{':' + str(u.port) if u.port else ''}{u.path}"
    except ValueError:
        return spec.split("?", 1)[0].split("#", 1)[0]


def short_spec(spec):
    spec = strip_url_secrets(spec)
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


class UsageParser(argparse.ArgumentParser):
    """argparse exits 2 on bad usage, which would collide with our exit 2 (some -n variants failed):
    usage errors are an ordinary E_BAD_INPUT failure, exit 1."""

    def error(self, message):
        raise CliError(message, "E_BAD_INPUT", 1)


def main(argv=None):
    for stream in (sys.stdin, sys.stdout, sys.stderr):  # UTF-8 for `-` prompts, MCP and output on any console codepage
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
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
    ap = UsageParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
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
    scan = sys.argv[1:] if argv is None else argv
    JSON_MODE, QUIET = "--json" in scan, "--quiet" in scan  # so a usage error is also reported as JSON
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
    if assets_run_modes(args, ap):  # assets modes: --presets --inspect --gallery --mcp
        return
    if not mode_active(args):
        if args.prompt is None:
            ap.error("PROMPT is required (or use a mode flag such as --doctor, --usage, --history)")
        if not args.output and not args.dry_run:
            ap.error("PROMPT and -o/--output are required (or use --dry-run / --doctor)")

    prompt = sys.stdin.read().strip() if args.prompt == "-" else args.prompt.strip()
    if not prompt:
        die("empty prompt")
    raw_prompt = prompt  # recorded in the ledger/provenance; style lock, preset and export lines only enter the final prompt
    prompt, style_notes = assets_prepare(args, prompt)  # assets: style lock, --preset, --export prompt line
    for style_note in style_notes:
        note(style_note)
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
    assets_precheck(args, targets, cached=bool(cached_rec))  # assets: validate --export/--web/--icon-set before spending quota
    if cached_rec:
        for wmsg in warnings:
            note(wmsg)
        return emit_cached(args, out, cached_rec, cached_src, cache_key, final_prompt, raw_prompt, inputs_info, key, warnings)

    preflight_tools(args, out, exact)  # missing ImageMagick must fail now, not after the quota is spent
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
        try:
            raw = base64.b64decode(b64)
        except (ValueError, binascii.Error):
            raise CliError("response image data was not valid base64", "E_HTTP", quota=payload.get("_quota"),
                           request_id=payload.get("_request_id"))
        meta = {"id": ids[target], "version": __version__, "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "prompt": raw_prompt, "final_prompt_sha256": hashlib.sha256(final_prompt.encode()).hexdigest(),
                "flags": flags, "request_id": payload.get("_request_id"), "parent": parent, "parent_id": parent_id,
                "depth": depth}
        keep = None
        try:
            keep = assets_keep_path(args)
            finalize(raw, target, exact, args.transparent, key, meta, keep=keep)
        except Exception as e:
            # The quota is spent: never lose the image. Keep the raw PNG and say where.
            if keep and Path(keep).exists():
                Path(keep).unlink()
            saved = save_raw(raw, ids[target])
            base = e if isinstance(e, CliError) else None
            raise CliError(f"post-processing failed after the image was generated: {e}", base.err if base else "E_INTERNAL",
                           hint=(f"the generated image is saved raw at {saved}; fix the cause (e.g. install ImageMagick) "
                                 f"and convert it yourself, or rerun") if saved else None,
                           quota=payload.get("_quota"), request_id=payload.get("_request_id"), raw_saved=saved)
        assets_derive(target, keep, args, key)  # assets: exports, web, icon set, halo, OCR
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
                erec = base_record(ids[target], args, raw_prompt, final_prompt, flags, inputs_info, target, parent,
                                   parent_id, depth, cache_key, "error", err.quota, err.request_id, err.err)
                if err.raw_saved:
                    erec["raw_saved"] = str(err.raw_saved)
                append_history(erec)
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
            rec = base_record(ids[path], args, raw_prompt, final_prompt, flags, inputs_info, path, parent, parent_id, depth,
                              cache_key, "ok", qh, payload.get("_request_id"), None)
            rec.update({"out_sha256": sha256_file(path), "raw_size": "x".join(map(str, raw_size)) if raw_size else None,
                        "final_size": dims, "seconds": round(secs, 1), "api_equiv_usd": api_price(),
                        "quality": payload.get("quality")})
            emit_result(path, dims, secs, pv, pct, False, rec, warnings + aspect_warn)
    assets_finish(args, targets)  # assets: contact sheet for -n > 1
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
        obj = {"path": str(path), "width": w, "height": h, "seconds": round(secs, 1),
               "preview": str(pv) if pv else None, "request_id": rec.get("request_id"),
               "quota_pct": pct, "cached": cached, "warnings": warnings + assets_warnings(path), "id": rec["id"]}
        obj.update(assets_json(path))  # assets: exports, web, icons, text_check
        print(json.dumps(obj, ensure_ascii=False), flush=True)
    else:
        print(result_line(path, dims, secs, pv, pct, cached) + assets_suffix(path), flush=True)
        assets_emit(None, path)  # assets: export/web/icon-set lines


def emit_cached(args, out, cached_rec, src, cache_key, final_prompt, prompt, inputs_info, key, warnings):
    new_id = uuid.uuid4().hex[:8]
    out_sha = cached_rec.get("out_sha256")
    if src != out:
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, out)
        # The copy is a new file: give it its own provenance id (PNG chunk) so --why/history don't confuse the two.
        meta = read_embedded(out) if out.suffix.lower() in (".png", "") else None
        if meta:
            meta = dict(meta, id=new_id, cached_from=meta.get("id") or cached_rec.get("id"))
            try:
                embed_png(out, meta)
                out_sha = sha256_file(out)
            except OSError as e:
                note(f"could not rewrite provenance of the cached copy: {e}")
    flags = flags_dict(args, key)
    rec = base_record(new_id, args, prompt, final_prompt, flags, inputs_info, out,
                      cached_rec.get("parent"), cached_rec.get("parent_id"), cached_rec.get("depth", 0), cache_key,
                      "cached", None, cached_rec.get("request_id"), None)
    dims = identify(out)
    rec.update({"out_sha256": out_sha, "final_size": dims, "seconds": 0, "raw_size": cached_rec.get("raw_size"),
                "cached_from": cached_rec.get("id")})
    note("cached: same prompt, inputs and settings as before; no image spent (--fresh renders a new sample)")
    assets_derive(out, None, args, key)  # assets: re-derive exports/web/icons (no quota; existing files are skipped)
    emit_result(out, dims, 0, preview(out), None, True, rec, warnings)


if __name__ == "__main__":
    main()
