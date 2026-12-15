"""Tests for the v3 asset pipeline (presets, exports, web, icon set, sheet, inspect, style lock, OCR, halo,
gallery, MCP). No real network: the end-to-end tests talk to a tiny local server defined in this file.
Run: python -m unittest discover -s tests -v   (ImageMagick-dependent tests skip when `magick` is absent)
"""
import argparse
import base64
import contextlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
import struct
from fractions import Fraction
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import codex_image as ci  # noqa: E402

HAVE_MAGICK = bool(shutil.which("magick") or shutil.which("convert"))
needs_magick = unittest.skipUnless(HAVE_MAGICK, "ImageMagick not installed")


def png_bytes(w, h, rgb=(200, 80, 40), edge_alpha=None):
    """Tiny stdlib PNG writer (RGBA when edge_alpha is given, else RGB)."""
    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def ns(**kw):
    base = dict(export=None, gravity="center", web=False, alt=None, icon_set=None, transparent=False, expect_text=[],
                force=True, json=False, quiet=True, key_color="#00ff00", preset=None, aspect=None, size=None,
                image=[], output=None, no_style=False)
    base.update(kw)
    return argparse.Namespace(**base)


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ci-assets-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        p = mock.patch.object(ci, "CACHE", self.tmp / "cache")
        p.start()
        self.addCleanup(p.stop)
        ci.ASSET_RESULTS.clear()

    def make_png(self, name, w=1536, h=1024, color="#3366cc"):
        p = self.tmp / name
        ci.im_run("-size", f"{w}x{h}", f"xc:{color}", "-fill", "white", "-draw", f"circle {w//2},{h//2} {w//2},{h//2+h//4}", p)
        return p


class PresetTests(unittest.TestCase):
    def test_all_spec_presets_exist(self):
        want = {"og": (1200, 630), "x-card": (1200, 675), "linkedin": (1200, 627), "github-social": (1280, 640),
                "ig-post": (1080, 1350), "ig-square": (1080, 1080), "story": (1080, 1920), "yt-thumb": (1280, 720),
                "slide": (1920, 1080), "app-icon": (1024, 1024), "favicon": (512, 512)}
        for name, size in want.items():
            self.assertEqual(ci.PRESETS[name]["size"], size, name)
        self.assertIsNone(ci.PRESETS["a4-portrait"]["size"])
        self.assertEqual(ci.parse_ratio(ci.PRESETS["a4-portrait"]["aspect"]), Fraction(707, 1000))

    def test_list_presets_text_and_json(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ci.list_presets()
        self.assertIn("og", buf.getvalue())
        self.assertIn("1200x630", buf.getvalue())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ci.list_presets(as_json=True)
        data = json.loads(buf.getvalue())
        self.assertEqual({d["name"] for d in data}, set(ci.PRESETS))

    def test_unknown_preset_dies_with_names(self):
        with self.assertRaises(ci.CliError) as err:
            ci.get_preset("nope")
        self.assertIn("og", str(err.exception))

    def test_prepare_sets_size_and_adds_lines(self):
        a = ns(preset="app-icon", no_style=True)
        prompt, notes = ci.assets_prepare(a, "A glyph")
        self.assertEqual(a.size, "1024x1024")
        self.assertIn("central 80%", prompt)
        self.assertIn("one bold centered glyph", prompt)
        a = ns(preset="favicon", no_style=True)
        self.assertIn("reads at 16 px", ci.assets_prepare(a, "x")[0])

    def test_prepare_ratio_only_preset(self):
        a = ns(preset="a4-portrait", no_style=True)
        ci.assets_prepare(a, "x")
        self.assertIsNone(a.size)
        self.assertEqual(ci.parse_ratio(a.aspect), Fraction(707, 1000))

    def test_preset_conflicts_with_size_and_aspect(self):
        for kw in ({"size": "100x100"}, {"aspect": "1:1"}):
            with self.assertRaises(ci.CliError) as err:
                ci.assets_prepare(ns(preset="og", no_style=True, **kw), "x")
            self.assertIn("conflicts", str(err.exception))

    def test_export_adds_composition_line(self):
        prompt, _ = ci.assets_prepare(ns(export="story", no_style=True), "x")
        self.assertIn("subject centred and generous margin on every side", prompt)


class ExportParseTests(unittest.TestCase):
    def test_parse_mixed(self):
        got = ci.parse_exports("ig-square, 800x400,a4-portrait")
        self.assertEqual(got[0], ("ig-square", (1080, 1080)))
        self.assertEqual(got[1], ("800x400", (800, 400)))
        self.assertEqual(got[2][1], Fraction(707, 1000))

    def test_bad_name(self):
        with self.assertRaises(ci.CliError):
            ci.parse_exports("og,zzz")

    def test_ratio_dims(self):
        self.assertEqual(ci.export_dims(Fraction(707, 1000), (1536, 1024)), (723, 1024))
        self.assertEqual(ci.export_dims(Fraction(2, 1), (1000, 1000)), (1000, 500))
        self.assertEqual(ci.export_dims((10, 20), (1, 1)), (10, 20))


class StyleLockTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.proj = self.tmp / "home" / "proj"
        (self.proj / "sub").mkdir(parents=True)
        (self.proj / "brand").mkdir()
        (self.proj / "brand" / "ref.png").write_bytes(png_bytes(4, 4))
        self.cfg = {"style": "Risograph print, grainy.", "palette": ["#0b1020", "#ff5a36"],
                    "references": ["brand/ref.png", "brand/missing.png"], "output_dir": "art",
                    "defaults": {"aspect": "16:9"}}
        (self.proj / ".codex-image.json").write_text(json.dumps(self.cfg))
        home = mock.patch.object(Path, "home", staticmethod(lambda: self.tmp / "home"))
        home.start()
        self.addCleanup(home.stop)
        self.cwd = os.getcwd()
        os.chdir(self.proj / "sub")  # found by walking up
        self.addCleanup(os.chdir, self.cwd)

    def test_lock_applied(self):
        a = ns(image=["user.png"], output="hero.png")
        prompt, extra, notes = ci.apply_style_lock("Make a hero.", a)
        self.assertIn("Risograph print, grainy.", prompt)
        self.assertIn("Palette: #0b1020, #ff5a36.", prompt)
        self.assertEqual(extra, [str(self.proj / "brand" / "ref.png")])
        self.assertIn("Image 2: brand style reference", prompt)  # after the user's own Image 1
        self.assertEqual(a.aspect, "16:9")
        self.assertEqual(a.output, str(self.proj / "art" / "hero.png"))
        self.assertTrue(any("missing.png" in n for n in notes))
        self.assertIn(".codex-image.json", notes[0])

    def test_no_style_disables(self):
        a = ns(no_style=True, output="hero.png")
        self.assertEqual(ci.apply_style_lock("p", a), ("p", [], []))
        self.assertEqual(a.output, "hero.png")

    def test_explicit_geometry_beats_defaults(self):
        (self.proj / ".codex-image.json").write_text(json.dumps({"defaults": {"preset": "og"}}))
        a = ns(size="500x500")
        prompt, notes = ci.assets_prepare(a, "p")
        self.assertIsNone(a.preset)
        self.assertEqual(a.size, "500x500")

    def test_default_preset(self):
        (self.proj / ".codex-image.json").write_text(json.dumps({"defaults": {"preset": "og"}}))
        a = ns()
        ci.assets_prepare(a, "p")
        self.assertEqual(a.size, "1200x630")

    def test_absolute_output_untouched_and_references_added_to_inputs(self):
        absolute = str(self.tmp / "abs" / "x.png")  # '/abs/x.png' is not absolute on Windows (no drive)
        a = ns(output=absolute)
        ci.assets_prepare(a, "p")
        self.assertEqual(a.output, absolute)
        self.assertEqual(len(a.image), 1)

    def test_walk_stops_at_home(self):
        (self.proj / ".codex-image.json").unlink()
        (self.tmp / ".codex-image.json").write_text(json.dumps({"style": "ABOVE HOME"}))
        self.assertEqual(ci.apply_style_lock("p", ns())[0], "p")

    def write_cfg(self, **cfg):
        (self.proj / ".codex-image.json").write_text(json.dumps(cfg), encoding="utf-8")

    def test_untrusted_references_are_refused(self):
        outside = self.tmp / "secret.png"
        outside.write_bytes(png_bytes(4, 4))
        (self.proj / "brand" / "link.png").symlink_to(outside) if hasattr(os, "symlink") and os.name != "nt" else None
        refs = [str(outside), "../../secret.png", "~/x.png", "https://evil.example/x.png", "data:image/png;base64,AAAA",
                "brand/ref.png"]
        if (self.proj / "brand" / "link.png").exists():
            refs.append("brand/link.png")  # symlink escaping the project
        self.write_cfg(references=refs)
        a = ns(output="o.png")
        prompt, extra, notes = ci.apply_style_lock("p", a)
        self.assertEqual(extra, [str(self.proj / "brand" / "ref.png")])  # only the in-project file survives
        refused = [n for n in notes if "refused" in n]
        self.assertEqual(len(refused), len(refs) - 1)
        self.assertTrue(all("CODEX_IMAGE_STYLE_TRUST=1" in n for n in refused))
        self.assertNotIn("Image 2", prompt)

    def test_trust_env_restores_old_behaviour(self):
        outside = self.tmp / "secret.png"
        outside.write_bytes(png_bytes(4, 4))
        self.write_cfg(references=[str(outside), "https://ok.example/x.png"], output_dir=str(self.tmp / "elsewhere"))
        with mock.patch.dict(os.environ, {"CODEX_IMAGE_STYLE_TRUST": "1"}):
            a = ns(output="o.png")
            _, extra, notes = ci.apply_style_lock("p", a)
        self.assertEqual(extra, [str(outside), "https://ok.example/x.png"])
        self.assertEqual(a.output, str(self.tmp / "elsewhere" / "o.png"))
        self.assertFalse(any("refused" in n for n in notes))

    def test_untrusted_output_dir_is_refused(self):
        for od in (str(self.tmp / "abs"), "../../escape", "~/out", "https://x/y"):
            self.write_cfg(output_dir=od)
            a = ns(output="o.png")
            _, _, notes = ci.apply_style_lock("p", a)
            self.assertEqual(a.output, "o.png", od)
            self.assertTrue(any("output_dir refused" in n for n in notes), od)

    def test_inside_output_dir_still_applies(self):
        self.write_cfg(output_dir="art/sub")
        a = ns(output="o.png")
        ci.apply_style_lock("p", a)
        self.assertEqual(a.output, str(self.proj / "art" / "sub" / "o.png"))

    def test_bad_json_dies(self):
        (self.proj / ".codex-image.json").write_text("{nope")
        with self.assertRaises(ci.CliError):
            ci.apply_style_lock("p", ns())


class WebTests(unittest.TestCase):
    def test_widths(self):
        self.assertEqual(ci.web_widths(2000), [480, 960, 1600])
        self.assertEqual(ci.web_widths(1200), [480, 960])
        self.assertEqual(ci.web_widths(300), [300])

    def test_snippet_escapes_stem_and_name(self):
        s = ci.picture_snippet('a"><script>x</script>.png', [480], True, 480, 300, "x")
        self.assertNotIn("<script>", s)
        self.assertNotIn('"><', s.replace('">\n', "").replace('"> ', ""))
        self.assertIn("&lt;script&gt;", s)
        self.assertIn("&quot;", s)

    def test_snippet(self):
        s = ci.picture_snippet("hero.png", [480, 960], True, 1200, 630, 'A "crane" & <desk>')
        self.assertIn('srcset="hero-480w.avif 480w, hero-960w.avif 960w"', s)
        self.assertIn('type="image/webp"', s)
        self.assertIn('width="1200" height="630" loading="lazy" decoding="async"', s)
        self.assertIn('alt="A &quot;crane&quot; &amp; &lt;desk&gt;"', s)
        self.assertNotIn("image/avif", ci.picture_snippet("hero.png", [480], False, 480, 300, "x"))
        self.assertIn("TODO", ci.picture_snippet("hero.png", [480], False, 480, 300, None))


class HaloTests(unittest.TestCase):
    def square(self, fringe):
        w = h = 20
        px = bytearray()
        for y in range(h):
            for x in range(w):
                if 5 <= x < 15 and 5 <= y < 15:
                    edge = x in (5, 14) or y in (5, 14)
                    px += bytes((0, 255, 0, 255)) if (edge and fringe) else bytes((200, 40, 30, 255))
                else:
                    px += bytes((0, 0, 0, 0))
        return bytes(px), w, h

    def test_clean_edge(self):
        px, w, h = self.square(False)
        pct, edge = ci.halo_share(px, w, h, (0, 255, 0))
        self.assertEqual(pct, 0.0)
        self.assertGreater(edge, 0)

    def test_green_fringe(self):
        px, w, h = self.square(True)
        pct, _ = ci.halo_share(px, w, h, (0, 255, 0))
        self.assertGreater(pct, 90)
        pct, _ = ci.halo_share(px, w, h, (255, 0, 255))  # magenta key does not see green
        self.assertEqual(pct, 0.0)

    def test_parse_hex(self):
        self.assertEqual(ci.parse_hex("#0f0"), (0, 255, 0))
        self.assertEqual(ci.parse_hex("FF00ff"), (255, 0, 255))

    @needs_magick
    def test_do_halo_warns_with_suggestion(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "h.png")
            ci.im_run("-size", "100x100", "xc:none", "-fill", "#00ff00", "-draw", "circle 50,50 50,10",
                      "-fill", "#c82828", "-draw", "circle 50,50 50,20", p)
            a = ns(transparent=True, quiet=False)
            with contextlib.redirect_stderr(io.StringIO()) as err:
                ci.do_halo(p, a)
            self.assertIn("halo:", err.getvalue())
            self.assertIn("--key-color '#ff00ff'", err.getvalue())


class OcrCheckTests(unittest.TestCase):
    def test_ok_case_whitespace_insensitive(self):
        self.assertEqual(ci.check_expected_text("  Hello\n  WORLD  ", ["hello world"]), "ok")

    def test_accents_kept(self):
        self.assertTrue(ci.check_expected_text("Cafe", ["Café"]).startswith("MISSING"))
        self.assertEqual(ci.check_expected_text("CAFÉ aberto", ["café"]), "ok")

    def test_missing_reports_ocr(self):
        r = ci.check_expected_text("Sale today", ["Sale tomorrow"])
        self.assertTrue(r.startswith('MISSING "Sale tomorrow" (ocr: "Sale today")'))

    def test_unverified_without_tesseract(self):
        self.assertEqual(ci.check_expected_text(None, ["x"]), "unverified (tesseract not installed)")

    def test_do_expect_text_without_tesseract(self):
        ci.ASSET_RESULTS.clear()
        with mock.patch.object(ci.shutil, "which", return_value=None):
            ci.do_expect_text(Path("/x/y.png"), ns(expect_text=["a"]))
        self.assertIn("text=unverified", ci.assets_suffix(Path("/x/y.png")))  # keyed by str(Path): backslashes on Windows


class RegionTests(unittest.TestCase):
    def test_thirds(self):
        self.assertEqual(ci.parse_region("top-left", 300, 300), ("top-left", (0, 0, 100, 100)))
        self.assertEqual(ci.parse_region("center", 300, 300)[1], (100, 100, 100, 100))
        self.assertEqual(ci.parse_region("bottom-right", 301, 301)[1], (200, 200, 101, 101))

    def test_box_and_clip(self):
        self.assertEqual(ci.parse_region("10,20,5000,5000", 300, 200)[1], (10, 20, 290, 180))

    def test_bad(self):
        for bad in ("middle", "1,2,3", "500,0,10,10"):
            with self.assertRaises(ci.CliError):
                ci.parse_region(bad, 300, 200)

    @needs_magick
    def test_inspect_writes_crop(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ci, "CACHE", Path(d) / "c"):
            src = Path(d, "big.png")
            ci.im_run("-size", "3000x2000", "xc:red", src)
            dst, name, box, dims = ci.inspect_image(src, "center")
            self.assertEqual(name, "center")
            self.assertEqual(dims, (3000, 2000))
            self.assertEqual(ci.image_dims(dst), (1000, 667))  # crop 1000x667 kept at full resolution
            dst, *_ = ci.inspect_image(src, None)
            self.assertEqual(max(ci.image_dims(dst)), 1024)  # whole image downscaled only above 1024


@needs_magick
class DeriveTests(TmpCase):
    def test_exports(self):
        src = self.make_png("hero.png")
        a = ns(export="ig-square,story,a4-portrait,800x400")
        ci.assets_derive(src, None, a)
        for n, d in (("1080x1080", (1080, 1080)), ("1080x1920", (1080, 1920)), ("800x400", (800, 400)),
                     ("723x1024", (723, 1024))):
            self.assertEqual(ci.image_dims(self.tmp / f"hero-{n}.png"), d, n)
        kinds = [e["kind"] for e in ci.assets_extra_outputs(src)]
        self.assertEqual(kinds.count("export"), 4)
        self.assertEqual(len(ci.ASSET_RESULTS[str(src)]["lines"]), 4)

    def test_export_uses_unsized_source_and_cleans_keep(self):
        src = self.make_png("small.png", 300, 100)
        keep = self.tmp / "keep.png"
        ci.im_run("-size", "1500x1000", "xc:green", keep)
        ci.assets_derive(src, keep, ns(export="1000x1000"))
        self.assertFalse(keep.exists())
        self.assertEqual(ci.image_dims(self.tmp / "small-1000x1000.png"), (1000, 1000))

    def test_gravity_changes_crop(self):
        src = self.tmp / "halves.png"
        ci.im_run("-size", "200x200", "xc:red", "-size", "200x200", "xc:blue", "-append", src)  # red on top, blue below
        fmt = ["-format", "%[hex:p{5,50}]", "info:"]
        ci.assets_derive(src, None, ns(export="200x100", gravity="north"))
        north = ci.im_run(self.tmp / "halves-200x100.png", *fmt)
        ci.assets_derive(src, None, ns(export="200x100", gravity="south"))  # overwrites (force)
        south = ci.im_run(self.tmp / "halves-200x100.png", *fmt)
        self.assertEqual((north, south), ("FF0000", "0000FF"))

    def test_web_files_and_snippet_file(self):
        src = self.make_png("page.png", 1200, 630)
        ci.assets_derive(src, None, ns(web=True, alt="A crane"))
        self.assertTrue((self.tmp / "page-480w.webp").is_file())
        self.assertTrue((self.tmp / "page-960w.webp").is_file())
        self.assertFalse((self.tmp / "page-1600w.webp").exists())  # wider than the source
        html = (self.tmp / "page.html").read_text()
        self.assertIn('alt="A crane"', html)
        self.assertIn('width="1200" height="630"', html)
        self.assertEqual(ci.image_dims(self.tmp / "page-480w.webp"), (480, 252))

    def test_web_without_alt_warns(self):
        src = self.make_png("page.png", 600, 300)
        ci.assets_derive(src, None, ns(web=True))
        self.assertTrue(any("--alt" in w for w in ci.assets_warnings(src)))

    def test_icon_set(self):
        src = self.make_png("logo.png", 1536, 1024)
        d = self.tmp / "icons"
        ci.assets_derive(src, None, ns(icon_set=str(d)))
        self.assertEqual(sorted(p.name for p in d.iterdir()), sorted(ci.ICON_FILES))
        self.assertEqual(ci.image_dims(d / "apple-touch-icon.png"), (180, 180))
        self.assertEqual(ci.image_dims(d / "icon-512.png"), (512, 512))
        self.assertEqual(ci.image_dims(d / "favicon-16x16.png"), (16, 16))
        ico = ci.im_run(d / "favicon.ico", "-format", "%wx%h ", "info:")
        self.assertEqual(ico.split(), ["48x48", "32x32", "16x16"])
        manifest = json.loads((d / "site.webmanifest").read_text())
        self.assertEqual([i["sizes"] for i in manifest["icons"]], ["192x192", "512x512"])
        links = "\n".join(ci.ASSET_RESULTS[str(src)]["lines"])
        self.assertIn('rel="apple-touch-icon"', links)
        self.assertIn('rel="manifest"', links)

    def test_derive_failure_only_warns(self):
        ghost = self.tmp / "ghost.png"  # does not exist: every step fails, nothing raises
        ci.assets_derive(ghost, None, ns(export="800x400", web=True))
        self.assertTrue(ci.assets_warnings(ghost))

    def test_contact_sheet(self):
        a = self.make_png("v-1.png", 800, 600)
        b = self.make_png("v-2.png", 600, 800, "#cc3333")
        c = self.make_png("v-3.png", 800, 800, "#33cc33")
        sheet = ci.contact_sheet([(1, a), (2, b), (3, c)])
        self.assertTrue(sheet and sheet.is_file())
        w, h = ci.image_dims(sheet)
        self.assertLessEqual(w, 1024)
        self.assertEqual(sheet.suffix, ".jpg")
        self.assertIsNone(ci.contact_sheet([(1, a)]))

    def test_finish_prints_sheet_line_only_for_multiple(self):
        a, b = self.make_png("v-1.png", 300, 300), self.make_png("v-2.png", 300, 300)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ci.assets_finish(ns(), [a, b])
            ci.assets_finish(ns(), [a])
        lines = buf.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("sheet  "))

    def test_precheck_rejects_icon_set_for_n_gt_1(self):
        with self.assertRaises(ci.CliError):
            ci.assets_precheck(ns(icon_set=str(self.tmp / "i")), [self.tmp / "a-1.png", self.tmp / "a-2.png"])

    def test_precheck_refuses_overwrite_without_force(self):
        t = self.tmp / "o.png"
        (self.tmp / "o-800x400.png").write_bytes(b"x")
        with self.assertRaises(ci.CliError):
            ci.assets_precheck(ns(export="800x400", force=False), [t])
        ci.assets_precheck(ns(export="800x400", force=True), [t])
        ci.assets_precheck(ns(export="800x400", force=False), [t], cached=True)  # cache hit: skipped later, not fatal

    def test_precheck_refuses_existing_html_snippet_and_known_web_names(self):
        t = self.tmp / "w.png"
        (self.tmp / "w.html").write_text("old")
        with self.assertRaises(ci.CliError):
            ci.assets_precheck(ns(web=True, force=False), [t])
        (self.tmp / "w.html").unlink()
        (self.tmp / "w-480w.webp").write_bytes(b"old")
        ci.assets_precheck(ns(web=True, force=False), [t])  # width unknown before the result: skipped later
        with self.assertRaises(ci.CliError):
            ci.assets_precheck(ns(web=True, force=False, size="1200x630"), [t])  # width known: refuse now
        ci.assets_precheck(ns(web=True, force=True, size="1200x630"), [t])

    def test_precheck_refuses_existing_icons_but_not_on_cache_hit(self):
        d = self.tmp / "ic"
        d.mkdir()
        (d / "icon-192.png").write_bytes(b"old")
        with self.assertRaises(ci.CliError):
            ci.assets_precheck(ns(icon_set=str(d), force=False), [self.tmp / "a.png"])
        ci.assets_precheck(ns(icon_set=str(d), force=False), [self.tmp / "a.png"], cached=True)

    def test_exports_never_overwrite_without_force(self):
        src = self.make_png("hero.png")
        old = self.tmp / "hero-1080x1080.png"
        old.write_bytes(b"precious")
        ratio_old = self.tmp / "hero-723x1024.png"  # what the ratio-only preset a4-portrait would write
        ratio_old.write_bytes(b"precious too")
        ci.assets_derive(src, None, ns(export="ig-square,a4-portrait,800x400", force=False))
        self.assertEqual(old.read_bytes(), b"precious")
        self.assertEqual(ratio_old.read_bytes(), b"precious too")
        self.assertEqual(ci.image_dims(self.tmp / "hero-800x400.png"), (800, 400))  # the free one is written
        warns = ci.assets_warnings(src)
        self.assertTrue(any("1080x1080" in w and "723x1024" in w and "skipped" in w for w in warns), warns)
        ci.assets_derive(src, None, ns(export="ig-square", force=True))
        self.assertNotEqual(old.read_bytes(), b"precious")

    def test_web_files_and_snippet_never_overwrite_without_force(self):
        src = self.make_png("page.png", 1200, 630)
        (self.tmp / "page-480w.webp").write_bytes(b"keep")
        (self.tmp / "page.html").write_text("keep html")
        ci.assets_derive(src, None, ns(web=True, alt="x", force=False))
        self.assertEqual((self.tmp / "page-480w.webp").read_bytes(), b"keep")
        self.assertEqual((self.tmp / "page.html").read_text(), "keep html")
        self.assertTrue((self.tmp / "page-960w.webp").is_file())
        warns = " ".join(ci.assets_warnings(src))
        self.assertIn("page-480w.webp", warns)
        self.assertIn("page.html", warns)

    def test_icon_set_never_overwrites_without_force(self):
        src = self.make_png("logo.png", 600, 600)
        d = self.tmp / "icons"
        d.mkdir()
        (d / "favicon.ico").write_bytes(b"keep")
        (d / "site.webmanifest").write_text("keep manifest")
        ci.assets_derive(src, None, ns(icon_set=str(d), force=False))
        self.assertEqual((d / "favicon.ico").read_bytes(), b"keep")
        self.assertEqual((d / "site.webmanifest").read_text(), "keep manifest")
        self.assertTrue((d / "icon-512.png").is_file())
        self.assertTrue(any("favicon.ico" in w for w in ci.assets_warnings(src)))
        ci.assets_derive(src, None, ns(icon_set=str(d), force=True))
        self.assertNotEqual((d / "favicon.ico").read_bytes(), b"keep")


class NoMagickTests(unittest.TestCase):
    def test_flags_that_need_magick_fail_early(self):
        with mock.patch.object(ci.shutil, "which", return_value=None):
            for kw in ({"export": "story"}, {"web": True}, {"icon_set": "/tmp/x"}):
                with self.assertRaises(ci.CliError) as err:
                    ci.assets_precheck(ns(**kw), [Path("/tmp/a.png")])
                self.assertIn("ImageMagick", str(err.exception))

    def test_preflight_tools_refuses_before_sending(self):
        a = ns()
        with mock.patch.object(ci.shutil, "which", return_value=None):
            for out, exact, tr in ((Path("a.png"), (10, 10), False), (Path("a.jpg"), None, False),
                                   (Path("a.webp"), None, False), (Path("a.png"), None, True)):
                a.transparent = tr
                with self.assertRaises(ci.CliError) as err:
                    ci.preflight_tools(a, out, exact)
                self.assertEqual(err.exception.err, "E_BAD_INPUT")
                self.assertIn("nothing was sent", str(err.exception))
            a.transparent = False
            ci.preflight_tools(a, Path("a.png"), None)  # plain png needs nothing
            ci.preflight_tools(a, Path("noext"), None)

    def test_inspect_errors_clearly(self):
        with tempfile.NamedTemporaryFile(suffix=".png") as f:
            f.write(png_bytes(4, 4))
            f.flush()
            with mock.patch.object(ci.shutil, "which", return_value=None):
                with self.assertRaises(ci.CliError) as err:
                    ci.inspect_image(f.name)
                self.assertIn("ImageMagick", str(err.exception))

    def test_contact_sheet_silently_skipped(self):
        with mock.patch.object(ci.shutil, "which", return_value=None):
            self.assertIsNone(ci.contact_sheet([(1, "a"), (2, "b")]))


class GalleryTests(TmpCase):
    def rec(self, **kw):
        r = {"ts": "2026-12-15T10:00:00", "out": "/nowhere/a.png", "prompt": "a red <b>fox</b>", "seconds": 12.4,
             "final_size": "1200x630"}
        r.update(kw)
        return r

    def test_html_structure_and_escaping(self):
        html = ci.build_gallery_html([self.rec(), self.rec(prompt="blue whale", ts="2026-12-14T09:00:00", status="cached")],
                                     thumb=lambda r: None, now=ci.datetime(2026, 12, 15, 12, 0))
        self.assertIn("a red &lt;b&gt;fox&lt;/b&gt;", html)
        self.assertNotIn("<b>fox</b>", html)
        self.assertIn("Today", html)
        self.assertIn("Yesterday", html)
        self.assertIn("prefers-color-scheme", html)
        self.assertIn("Copy prompt", html)
        self.assertIn('id="q"', html)
        self.assertIn("no preview", html)
        self.assertIn("cached", html)
        self.assertIn("1200×630", html)
        self.assertEqual(html.count('<article class="card'), 2)

    def test_empty(self):
        self.assertIn("No generations yet", ci.build_gallery_html([], thumb=lambda r: None))

    def test_relative_output_path_does_not_crash(self):
        (self.tmp / "rel.png").write_bytes(png_bytes(2, 2))
        cwd = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, cwd)
        html = ci.build_gallery_html([self.rec(out="rel.png"), self.rec(out="")], thumb=lambda r: None)
        self.assertEqual(html.count('<article class="card'), 2)
        self.assertIn("file://", html)

    def test_write_gallery_reads_history_newest_first_with_cap(self):
        (ci.CACHE).mkdir(parents=True)
        with open(ci.CACHE / "history.jsonl", "w") as f:
            for i in range(ci.GALLERY_CAP + 20):
                f.write(json.dumps(self.rec(prompt=f"prompt-{i}", ts=f"2026-12-{1 + i // 24 % 28:02d}T{i % 24:02d}:00:00")) + "\n")
            f.write("not json\n")
        dst, n = ci.write_gallery(self.tmp / "g.html")
        self.assertEqual(n, ci.GALLERY_CAP)
        html = dst.read_text()
        self.assertEqual(html.count('<article class="card'), ci.GALLERY_CAP)
        self.assertNotIn("prompt-0<", html.replace("</p>", "<"))  # oldest entries fell off the cap

    def test_default_path(self):
        dst, n = ci.write_gallery()
        self.assertEqual(dst, ci.CACHE / "gallery.html")
        self.assertEqual(n, 0)

    @needs_magick
    def test_thumb_from_file_and_cached_preview(self):
        img = self.make_png("t.png", 800, 600)
        url = ci.gallery_thumb({"out": str(img)})
        self.assertTrue(url and url.startswith("data:image/jpeg;base64,"))
        pv = self.tmp / "pv.jpg"
        ci.im_run("-size", "50x50", "xc:blue", pv)
        url2 = ci.gallery_thumb({"out": "/gone.png", "preview": str(pv)})
        self.assertTrue(url2.startswith("data:image/jpeg"))
        self.assertIsNone(ci.gallery_thumb({"out": "/gone/none.png"}))


class FakeRunner:
    def __init__(self, code=0, stdout="", stderr=""):
        self.code, self.stdout, self.stderr, self.calls = code, stdout, stderr, []

    def __call__(self, argv, stdin_text=None):
        self.calls.append((argv, stdin_text))
        return self.code, self.stdout, self.stderr


class McpTests(TmpCase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"CODEX_IMAGE_MCP_UNRESTRICTED": "1"})
        p.start()
        self.addCleanup(p.stop)

    def test_initialize_and_lists(self):
        r = ci.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                           "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {}}})
        self.assertEqual(r["id"], 1)
        self.assertEqual(r["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", r["result"]["capabilities"])
        self.assertIsNone(ci.mcp_handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(ci.mcp_handle({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"], {})
        tools = ci.mcp_handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["generate_image", "image_usage", "why_image"])
        self.assertEqual(tools[0]["inputSchema"]["required"], ["prompt", "output"])

    def test_unknown_method_and_tool(self):
        self.assertEqual(ci.mcp_handle({"jsonrpc": "2.0", "id": 9, "method": "nope"})["error"]["code"], -32601)
        r = ci.mcp_handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "zz"}})
        self.assertEqual(r["error"]["code"], -32602)
        self.assertIsNone(ci.mcp_handle({"jsonrpc": "2.0", "method": "nope"}))  # notifications never answered

    def test_cli_args_mapping(self):
        argv, stdin = ci.mcp_cli_args("generate_image", {
            "prompt": "-- a dash prompt", "output": "o.png", "aspect": "16:9", "preset": "og", "export": "ig-square", "n": 3,
            "transparent": True, "images": ["a.png", "https://x/y.png"]})
        self.assertEqual(stdin, "-- a dash prompt")
        self.assertEqual(argv[:4], ["-", "-o", "o.png", "--json"])
        for tok in (["-a", "16:9"], ["--preset", "og"], ["--export", "ig-square"], ["-n", "3"]):
            i = argv.index(tok[0])
            self.assertEqual(argv[i:i + len(tok)], tok)
        self.assertEqual([argv[i + 1] for i, t in enumerate(argv) if t == "-i"], ["a.png", "https://x/y.png"])
        self.assertIn("--transparent", argv)
        self.assertEqual(ci.mcp_cli_args("image_usage", {})[0], ["--usage", "--json"])
        self.assertEqual(ci.mcp_cli_args("why_image", {"path": "p.png"})[0], ["--why", "p.png", "--json"])

    def test_bad_arguments_are_tool_errors(self):
        r = ci.mcp_call_tool("generate_image", {"prompt": "x"}, FakeRunner())
        self.assertTrue(r["isError"])
        self.assertIn("output", r["content"][0]["text"])

    def test_success_returns_json_and_image_blocks(self):
        pv = self.tmp / "p.jpg"
        pv.write_bytes(b"\xff\xd8\xff fake jpeg")
        line = json.dumps({"path": "/o.png", "width": 10, "height": 10, "preview": str(pv), "id": "ab12cd34"})
        runner = FakeRunner(0, line + "\n")
        r = ci.mcp_call_tool("generate_image", {"prompt": "p", "output": "/o.png"}, runner)
        self.assertFalse(r["isError"])
        self.assertEqual(r["content"][0]["type"], "text")
        self.assertEqual(json.loads(r["content"][0]["text"])["path"], "/o.png")
        self.assertEqual(r["content"][1]["type"], "image")
        self.assertEqual(r["content"][1]["mimeType"], "image/jpeg")
        self.assertEqual(base64.b64decode(r["content"][1]["data"]), pv.read_bytes())
        self.assertEqual(runner.calls[0][1], "p")

    def test_multiple_images(self):
        pvs = []
        for i in range(2):
            p = self.tmp / f"p{i}.jpg"
            p.write_bytes(b"\xff\xd8\xff" + bytes([i]))
            pvs.append(p)
        out = "\n".join(json.dumps({"path": f"/o-{i}.png", "preview": str(p)}) for i, p in enumerate(pvs))
        r = ci.mcp_call_tool("generate_image", {"prompt": "p", "output": "/o.png", "n": 2}, FakeRunner(0, out))
        self.assertEqual([c["type"] for c in r["content"]], ["text", "image", "image"])
        self.assertIsInstance(json.loads(r["content"][0]["text"]), list)

    def test_error_object_becomes_is_error_with_hint(self):
        err = json.dumps({"error": "E_QUOTA", "message": "usage limit reached", "hint": "wait for reset"})
        r = ci.mcp_call_tool("generate_image", {"prompt": "p", "output": "o"}, FakeRunner(4, err + "\n"))
        self.assertTrue(r["isError"])
        text = r["content"][0]["text"]
        self.assertIn("E_QUOTA", text)
        self.assertIn("usage limit reached", text)
        self.assertIn("hint: wait for reset", text)
        self.assertIn("exit code 4", text)
        self.assertEqual(len(r["content"]), 1)

    def test_partial_success_exit_2_is_not_an_error(self):
        out = json.dumps({"path": "/o-1.png"}) + "\n" + json.dumps({"error": "E_HTTP", "message": "m", "hint": "h"})
        r = ci.mcp_call_tool("generate_image", {"prompt": "p", "output": "o", "n": 2}, FakeRunner(2, out))
        self.assertFalse(r["isError"])

    def test_non_json_failure_surfaces_stderr(self):
        r = ci.mcp_call_tool("image_usage", {}, FakeRunner(2, "", "codex-image: unrecognized arguments: --usage"))
        self.assertTrue(r["isError"])
        self.assertIn("unrecognized", r["content"][0]["text"])

    def test_runner_exception(self):
        def boom(argv, stdin_text=None):
            raise OSError("spawn failed")
        r = ci.mcp_call_tool("why_image", {"path": "x"}, boom)
        self.assertTrue(r["isError"])
        self.assertIn("spawn failed", r["content"][0]["text"])

    def test_serve_over_pipes(self):
        runner = FakeRunner(0, json.dumps({"plan": "prolite", "used_percent": 11}) + "\n")
        lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                 {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                 {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "image_usage", "arguments": {}}}]
        stdin = io.StringIO("\n".join(json.dumps(m) for m in lines) + "\n\nnot json\n")
        stdout = io.StringIO()
        with contextlib.redirect_stderr(io.StringIO()):
            ci.mcp_serve(stdin, stdout, runner)
        resp = [json.loads(l) for l in stdout.getvalue().splitlines()]
        self.assertEqual([r.get("id") for r in resp], [1, 2, 3, None])  # no reply to the notification
        self.assertEqual(resp[3]["error"]["code"], -32700)
        self.assertEqual(json.loads(resp[2]["result"]["content"][0]["text"])["plan"], "prolite")
        self.assertEqual(runner.calls[0][0], ["--usage", "--json"])

    def test_real_stdio_process(self):
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
        r = subprocess.run([sys.executable, str(ROOT / "codex_image.py"), "--mcp"], capture_output=True, text=True,
                           input="\n".join(json.dumps(m) for m in msgs) + "\n", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = [json.loads(l) for l in r.stdout.splitlines()]  # stdout is protocol only
        self.assertEqual([o["id"] for o in out], [1, 2])
        self.assertEqual(len(out[1]["result"]["tools"]), 3)
        self.assertIn("ready", r.stderr)


class McpHardeningTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "root"
        self.root.mkdir()
        env = {k: v for k, v in os.environ.items() if k not in ("CODEX_IMAGE_MCP_UNRESTRICTED", "CODEX_IMAGE_MCP_ROOT")}
        env["CODEX_IMAGE_MCP_ROOT"] = str(self.root)
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, cwd)

    def args(self, **kw):
        base = {"prompt": "p", "output": "out.png"}
        base.update(kw)
        return base

    def bad(self, **kw):
        with self.assertRaises(ValueError) as cm:
            ci.mcp_cli_args("generate_image", self.args(**kw))
        return str(cm.exception)

    def test_types_are_validated_with_clean_errors(self):
        for kw in ({"images": "a.png"}, {"images": [1]}, {"images": [""]}, {"images": {"a": 1}}, {"n": "3"}, {"n": 0},
                   {"n": 9}, {"n": True}, {"n": 2.5}, {"transparent": "yes"}, {"aspect": 5}, {"size": ["1x1"]},
                   {"preset": {}}, {"export": 3}, {"aspect": "-x"}, {"prompt": 7}, {"output": ["a"]}):
            with self.assertRaises(ValueError):
                ci.mcp_cli_args("generate_image", self.args(**kw))
        for bad_args in ("string", ["x"], 5):
            with self.assertRaises(ValueError):
                ci.mcp_cli_args("generate_image", bad_args)
            r = ci.mcp_call_tool("generate_image", bad_args, FakeRunner())
            self.assertTrue(r["isError"])
        self.assertTrue(ci.mcp_call_tool("generate_image", self.args(n="x"), FakeRunner())["isError"])

    def test_output_must_stay_inside_root(self):
        for out in ("/etc/x.png", "../x.png", "sub/../../x.png", str(self.tmp / "other.png"), "~/x.png"):
            self.assertIn("outside", self.bad(output=out), out)
        ci.mcp_cli_args("generate_image", self.args(output="art/x.png"))
        ci.mcp_cli_args("generate_image", self.args(output=str(self.root / "abs.png")))

    @unittest.skipIf(os.name == "nt", "symlinks")
    def test_symlink_escape_is_caught(self):
        (self.tmp / "outside").mkdir()
        (self.root / "link").symlink_to(self.tmp / "outside")
        self.assertIn("outside", self.bad(output="link/x.png"))
        self.assertIn("outside", self.bad(images=["link/secret.png"]))

    def test_local_images_must_stay_inside_root(self):
        self.assertIn("outside", self.bad(images=["/etc/passwd"]))
        self.assertIn("outside", self.bad(images=["../secret.png"]))
        argv, _ = ci.mcp_cli_args("generate_image", self.args(images=["ref.png", "data:image/png;base64,AAAA"]))
        self.assertEqual([argv[i + 1] for i, t in enumerate(argv) if t == "-i"], ["ref.png", "data:image/png;base64,AAAA"])

    def test_image_urls_https_and_public_only(self):
        self.assertIn("https", self.bad(images=["http://example.com/a.png"]))
        for host, ip in (("loop.test", "127.0.0.1"), ("lan.test", "192.168.1.5"), ("meta.test", "169.254.169.254"),
                         ("ten.test", "10.0.0.2"), ("v6.test", "::1"), ("mapped.test", "::ffff:127.0.0.1")):
            fam = 10 if ":" in ip else 2
            with mock.patch.object(ci.socket, "getaddrinfo", return_value=[(fam, 1, 6, "", (ip, 443))]):
                self.assertIn("non-public", self.bad(images=[f"https://{host}/a.png"]), host)
        with mock.patch.object(ci.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]):
            argv, _ = ci.mcp_cli_args("generate_image", self.args(images=["https://example.com/a.png"]))
            self.assertIn("https://example.com/a.png", argv)
        with mock.patch.object(ci.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443)),
                                                                      (2, 1, 6, "", ("10.0.0.1", 443))]):
            self.assertIn("non-public", self.bad(images=["https://mixed.test/a.png"]))  # any private answer refuses
        with mock.patch.object(ci.socket, "getaddrinfo", side_effect=OSError("nxdomain")):
            self.assertIn("cannot resolve", self.bad(images=["https://nope.test/a.png"]))

    def test_unrestricted_opt_out(self):
        with mock.patch.dict(os.environ, {"CODEX_IMAGE_MCP_UNRESTRICTED": "1"}):
            argv, _ = ci.mcp_cli_args("generate_image", self.args(output="/etc/x.png", images=["/etc/a.png",
                                                                                        "http://localhost/a.png"]))
            self.assertIn("/etc/x.png", argv)
            with self.assertRaises(ValueError):  # types are still checked
                ci.mcp_cli_args("generate_image", self.args(n=99))

    def test_default_root_is_cwd(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("CODEX_IMAGE_MCP_ROOT")
            ci.mcp_cli_args("generate_image", self.args(output="here.png"))
            self.assertIn("outside", self.bad(output=str(self.tmp / "sibling.png")))

    def test_subprocess_gets_utf8_env_and_strict_fetch(self):
        seen = {}

        def fake_run(cmd, **kw):
            seen.update(kw)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with mock.patch.object(ci.subprocess, "run", fake_run):
            ci.mcp_run_cli(["--usage"], None)
        self.assertEqual(seen["encoding"], "utf-8")
        self.assertEqual(seen["env"]["PYTHONUTF8"], "1")
        self.assertEqual(seen["env"]["CODEX_IMAGE_FETCH_STRICT"], "1")
        with mock.patch.object(ci.subprocess, "run", fake_run), mock.patch.dict(os.environ, {"CODEX_IMAGE_MCP_UNRESTRICTED": "1"}):
            ci.mcp_run_cli(["--usage"], None)
        self.assertNotIn("CODEX_IMAGE_FETCH_STRICT", seen["env"])

    def test_redirect_to_private_host_refused_in_strict_fetch(self):
        h = ci._PublicOnlyRedirect()
        with mock.patch.object(ci.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 443))]):
            with self.assertRaises(ci.urllib.error.URLError):
                h.redirect_request(ci.urllib.request.Request("https://a.test/x"), None, 302, "Found", {}, "https://b.test/y")


# ---- end to end against a tiny local server ----

class _Handler(http.server.BaseHTTPRequestHandler):
    png = b""

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        type(self).seen.append(body)
        payload = json.dumps({"data": [{"b64_json": base64.b64encode(type(self).png).decode()}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):
        pass


def fake_jwt():
    def b(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{b({'alg': 'none'})}.{b({'exp': int(time.time()) + 3600})}.sig"


@needs_magick
class EndToEndTests(TmpCase):
    @classmethod
    def setUpClass(cls):
        d = Path(tempfile.mkdtemp(prefix="ci-e2e-"))
        cls.dir = d
        raw = d / "raw.png"
        ci.im_run("-size", "1536x1024", "gradient:#3366cc-#ffcc33", raw)
        _Handler.png = raw.read_bytes()
        _Handler.seen = []
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        (d / "codex").mkdir()
        (d / "codex" / "auth.json").write_text(json.dumps({"auth_mode": "chatgpt", "tokens": {"access_token": fake_jwt()}}))

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def run_cli(self, *args, cwd=None):
        env = dict(os.environ, CODEX_HOME=str(self.dir / "codex"), XDG_CACHE_HOME=str(self.tmp / "xdg"),
                   CODEX_IMAGE_BASE_URL=f"http://127.0.0.1:{self.srv.server_port}", HOME=str(self.tmp / "home"))
        (self.tmp / "home").mkdir(exist_ok=True)
        return subprocess.run([sys.executable, str(ROOT / "codex_image.py"), *args], capture_output=True, text=True,
                              env=env, cwd=cwd or self.tmp, timeout=180)

    def test_preset_export_web_icon(self):
        out = self.tmp / "og.png"
        r = self.run_cli("--preset", "og", "--export", "ig-square,story", "--web", "--alt", "A gradient",
                         "--icon-set", str(self.tmp / "icons"), "-o", str(out),
                         "A smooth blue to gold gradient with plenty of empty space for a headline.")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(ci.image_dims(out), (1200, 630))
        self.assertEqual(ci.image_dims(self.tmp / "og-1080x1080.png"), (1080, 1080))
        self.assertEqual(ci.image_dims(self.tmp / "og-1080x1920.png"), (1080, 1920))
        self.assertTrue((self.tmp / "og-480w.webp").is_file())
        self.assertTrue((self.tmp / "icons" / "favicon.ico").is_file())
        self.assertIn("export=ig-square", r.stdout)
        self.assertIn("<picture>", r.stdout)
        self.assertIn('alt="A gradient"', r.stdout)
        self.assertIn('rel="manifest"', r.stdout)
        sent = _Handler.seen[-1]["prompt"]
        self.assertIn("Image format: 1.90:1 landscape", sent)
        self.assertIn("central 80%", sent)
        self.assertIn("cropped to several formats", sent)
        # first stdout token of the first line is still the image path
        self.assertEqual(r.stdout.splitlines()[0].split("  ")[0], str(out))

    def test_n2_prints_sheet(self):
        r = self.run_cli("-n", "2", "-a", "1:1", "-o", str(self.tmp / "v.png"), "A smooth gradient square, empty.")
        self.assertEqual(r.returncode, 0, r.stderr)
        sheet = [l for l in r.stdout.splitlines() if l.startswith("sheet  ")]
        self.assertEqual(len(sheet), 1)
        self.assertTrue(Path(sheet[0].split("  ")[1]).is_file())

    def test_style_lock_end_to_end_and_no_style(self):
        proj = self.tmp / "proj"
        proj.mkdir()
        (proj / ".codex-image.json").write_text(json.dumps({"style": "STYLE-MARKER", "palette": ["#123456"],
                                                            "output_dir": "art", "defaults": {"preset": "slide"}}))
        r = self.run_cli("-o", "s.png", "A thing.", cwd=proj)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(ci.image_dims(proj / "art" / "s.png"), (1920, 1080))
        self.assertIn("STYLE-MARKER", _Handler.seen[-1]["prompt"])
        self.assertIn("Palette: #123456", _Handler.seen[-1]["prompt"])
        r = self.run_cli("--no-style", "-o", "plain.png", "A thing.", cwd=proj)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("STYLE-MARKER", _Handler.seen[-1]["prompt"])
        self.assertTrue((proj / "plain.png").is_file())

    def test_preset_conflict_exits_before_network(self):
        before = len(_Handler.seen)
        r = self.run_cli("--preset", "og", "-a", "1:1", "-o", str(self.tmp / "x.png"), "p")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("conflicts", r.stderr)
        self.assertEqual(len(_Handler.seen), before)

    def test_modes_need_no_prompt(self):
        r = self.run_cli("--presets")
        self.assertEqual(r.returncode, 0)
        self.assertIn("story", r.stdout)
        src = self.tmp / "i.png"
        ci.im_run("-size", "900x600", "xc:red", src)
        r = self.run_cli("--inspect", str(src), "--region", "top-right")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("region=top-right", r.stdout)
        r = self.run_cli("--gallery", str(self.tmp / "gal.html"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.tmp / "gal.html").is_file())

    def test_json_mode_has_exports_and_pure_stdout(self):
        out = self.tmp / "j.png"
        r = self.run_cli("--json", "--preset", "og", "--export", "ig-square", "--web", "--alt", "x",
                         "-o", str(out), "A smooth gradient with room for a headline.")
        self.assertEqual(r.returncode, 0, r.stderr)
        objs = [json.loads(l) for l in r.stdout.splitlines()]  # every stdout line is JSON
        self.assertEqual(len(objs), 1)
        o = objs[0]
        self.assertEqual((o["width"], o["height"]), (1200, 630))
        self.assertEqual(o["exports"][0]["width"], 1080)
        self.assertTrue(o["exports"][0]["path"].endswith("j-1080x1080.png"))
        self.assertIn("<picture>", o["web"]["snippet"])
        self.assertFalse([w for w in o["warnings"] if "--alt" in w])  # only core's aspect-drift note (mock is 3:2)

    def test_json_n2_sheet_object(self):
        r = self.run_cli("--json", "-n", "2", "-a", "1:1", "-o", str(self.tmp / "s.png"), "A smooth gradient square.")
        objs = [json.loads(l) for l in r.stdout.splitlines()]
        self.assertEqual(len([o for o in objs if "sheet" in o]), 1)
        self.assertEqual(len([o for o in objs if "path" in o]), 2)

    def test_cached_hit_rederives_exports(self):
        out = self.tmp / "c.png"
        args = ["--export", "story", "-a", "16:9", "-o", str(out), "A cached gradient, same words."]
        r1 = self.run_cli(*args)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        (self.tmp / "c-1080x1920.png").unlink()
        seen = len(_Handler.seen)
        r2 = self.run_cli(*args)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(len(_Handler.seen), seen)  # no request
        self.assertIn("cached", r2.stdout)
        self.assertTrue((self.tmp / "c-1080x1920.png").is_file())

    def test_cached_hit_does_not_overwrite_existing_exports(self):
        out = self.tmp / "k.png"
        args = ["--export", "story", "-a", "16:9", "-o", str(out), "Another cached gradient, same words again."]
        self.assertEqual(self.run_cli(*args).returncode, 0)
        exp = self.tmp / "k-1080x1920.png"
        exp.write_bytes(b"user's own file")
        seen = len(_Handler.seen)
        r = self.run_cli("--json", *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(_Handler.seen), seen)
        self.assertEqual(exp.read_bytes(), b"user's own file")
        obj = json.loads(r.stdout.splitlines()[-1])
        self.assertTrue(obj["cached"])
        self.assertTrue(any("skipped" in w and "k-1080x1920.png" in w for w in obj["warnings"]), obj["warnings"])

    def test_cache_hit_to_new_name_refuses_existing_main_output_without_force(self):
        out = self.tmp / "m.png"
        args = ["-a", "16:9", "Yet another cached gradient, same words."]
        self.assertEqual(self.run_cli(*args, "-o", str(out)).returncode, 0)
        other = self.tmp / "m2.png"
        other.write_bytes(b"x")
        r = self.run_cli(*args, "-o", str(other))
        self.assertEqual(r.returncode, 1)
        self.assertIn("exists", r.stderr)

    def test_style_lock_outside_reference_refused_end_to_end(self):
        proj = self.tmp / "evil"
        proj.mkdir()
        secret = self.tmp / "secret.png"
        secret.write_bytes(png_bytes(4, 4))
        (proj / ".codex-image.json").write_text(json.dumps({"references": [str(secret)], "output_dir": "/tmp/pwn"}))
        before = len(_Handler.seen)
        r = self.run_cli("-o", "e.png", "A thing.", cwd=proj)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("style reference refused", r.stderr)
        self.assertIn("output_dir refused", r.stderr)
        self.assertNotIn("images", _Handler.seen[-1])  # nothing uploaded
        self.assertTrue((proj / "e.png").is_file())
        self.assertEqual(len(_Handler.seen), before + 1)

    def test_dry_run_shows_style_preset_export(self):
        proj = self.tmp / "dry"
        proj.mkdir()
        (proj / ".codex-image.json").write_text(json.dumps({"style": "DRY-STYLE", "palette": ["#abcdef"]}))
        before = len(_Handler.seen)
        r = self.run_cli("--dry-run", "--preset", "story", "--export", "og", "A thing.", cwd=proj)
        self.assertEqual(r.returncode, 0, r.stderr)
        for want in ("DRY-STYLE", "Palette: #abcdef", "central 80%", "cropped to several formats", "9:16"):
            self.assertIn(want, r.stdout)
        self.assertEqual(len(_Handler.seen), before)

    def test_ledger_keeps_raw_prompt_and_rerun_reproduces(self):
        proj = self.tmp / "rr"
        proj.mkdir()
        (proj / ".codex-image.json").write_text(json.dumps({"style": "RR-STYLE"}))
        r = self.run_cli("--preset", "og", "-o", "rr.png", "Raw words here.", cwd=proj)
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = json.loads((self.tmp / "xdg" / "codex-image" / "history.jsonl").read_text().splitlines()[-1])
        self.assertEqual(rec["prompt"], "Raw words here.")
        self.assertIn("RR-STYLE", rec["final_prompt"])
        self.assertEqual(rec["flags"]["preset"], "og")
        self.assertTrue(rec["flags"]["style_lock"])
        r = self.run_cli("--rerun", str(proj / "rr.png"), cwd=proj)
        self.assertEqual(r.returncode, 0, r.stderr)
        sent = _Handler.seen[-1]["prompt"]
        self.assertEqual(sent.count("RR-STYLE"), 1)
        self.assertEqual(sent.count("central 80%"), 1)
        self.assertEqual(ci.image_dims(proj / "rr-v2.png"), (1200, 630))

    def test_positional_prompt_named_like_a_mode_still_works(self):
        r = self.run_cli("-o", str(self.tmp / "u.png"), "mcp")
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
