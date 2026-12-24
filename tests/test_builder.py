"""Regression tests: no network or installed media dependency required."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("lesson_builder", ROOT / "scripts" / "build_lesson.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class BuilderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enter_tmp())
        self.base = json.loads((ROOT / "fixtures" / "original-lesson.json").read_text(encoding="utf-8-sig"))
        self.template = self.root / "player.html"
        self.template.write_text('<script type="application/json">' + mod.MARKER + "</script>", encoding="utf-8")
        self.src = self.root / "input.json"
        self.write(self.base)
        fixed = patch.object(mod, "TEMPLATE", self.template)
        fixed.start()
        self.addCleanup(fixed.stop)

    def enter_tmp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        return t.name

    def write(self, obj):
        self.src.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8-sig")

    def test_roundtrip_and_picker_mode_private_by_default(self):
        dest = self.root / "日本語 学习"
        page = mod.build(self.src, dest)
        self.assertEqual(page, dest / "index.html")
        self.assertEqual(sorted(x.name for x in dest.iterdir()), ["index.html", "lesson.json"])
        result = json.loads((dest / "lesson.json").read_text(encoding="utf-8"))
        expected = copy.deepcopy(self.base)
        for line in expected["lines"]:
            for token in line["tokens"]:
                token.pop("romaji", None)
        self.assertEqual(result, expected)
        self.assertTrue(all("romaji" not in t for line in result["lines"] for t in line["tokens"]))
        self.assertNotIn(str(self.root), page.read_text(encoding="utf-8"))

    def test_scoped_copy_uses_predictable_filename_and_only_explicit_source(self):
        src = self.root / "private title.WAV"
        src.write_bytes(b"RIFF-fixture")
        page = mod.build(self.src, self.root / "result", src)
        lesson = json.loads((page.parent / "lesson.json").read_text(encoding="utf-8"))
        self.assertEqual(lesson["mediaPath"], "media.wav")
        self.assertEqual(set(x.name for x in page.parent.iterdir()), {"media.wav", "index.html", "lesson.json"})
        self.assertEqual((page.parent / "media.wav").read_bytes(), src.read_bytes())
        self.assertNotIn(src.name, page.read_text(encoding="utf-8"))

    def test_existing_files_untouched_even_if_generated_name_different(self):
        dest = self.root / "occupied"
        dest.mkdir()
        f = dest / "user.txt"
        f.write_bytes(b"keep")
        with self.assertRaises(mod.LessonError):
            mod.build(self.src, dest)
        self.assertEqual(list(dest.iterdir()), [f])
        self.assertEqual(f.read_bytes(), b"keep")

    def test_bad_or_blank_media_rolls_back(self):
        for name, data in (("bad.html", b"x"), ("empty.mp3", b"")):
            s = self.root / name
            s.write_bytes(data)
            out = self.root / "out"
            with self.assertRaises(mod.LessonError):
                mod.build(self.src, out, s)
            self.assertFalse(out.exists())

    def test_path_component_safety(self):
        for s in ("../song.ogg", "a\\b.mp4", "https://foo/x.wav", "//host/song.mp3", "C:s.wav",
                  "data:text/plain", "s%2ftrack.wav", ".x.mp4", "a#b.wav", "AUX .wav", "COM¹.mp3", "test.svg"):
            with self.subTest(s=s), self.assertRaises(mod.LessonError):
                mod.media_basename(s)
        self.assertEqual(mod.media_basename("日本語 テスト.m4a"), "日本語 テスト.m4a")

    def test_timing_rejects_invalid_and_overlaps(self):
        for a, b in ((1, 1), (False, 9), (0, None), (None, 8), (float("nan"), 10),
                     (0, float("inf")), (-1, 7), ("8", 9), (1.5, 3)):
            bad = copy.deepcopy(self.base)
            bad["lines"][1].update(start=a, end=b)
            with self.subTest(a=a, b=b), self.assertRaises(mod.LessonError):
                mod.validate(bad)

    def test_gaps_and_unknown_timings_remain_unknown(self):
        line = copy.deepcopy(self.base["lines"][0])
        line.update(start=None, end=None, note="时间待核")
        self.base["lines"].insert(1, line)
        self.base["lines"][2].update(start=15, end=18)
        checked = mod.validate(self.base)
        self.assertIsNone(checked["lines"][1]["start"])
        self.assertEqual(checked["lines"][-1]["start"], 15)

    def test_safe_script_json_even_with_hostile_song_title_or_meaning(self):
        s = '</script><img/src=x onerror=alert(1)>&\u2028\u2029'
        self.base["title"] = s + " safe"
        self.base["lines"][0]["tokens"][0]["meaning"] = s + "."
        self.write(self.base)
        page = mod.build(self.src, self.root / "result")
        html = page.read_text(encoding="utf-8")
        self.assertEqual(html.count("</script>"), 1)
        self.assertNotIn("<img", html)
        self.assertTrue("\\u2028" in html and "\\u2029" in html)
        payload = html.split('application/json">', 1)[1].rsplit("</script>", 1)[0]
        self.assertEqual(json.loads(payload)["title"], self.base["title"])

    def test_tokens_reproduce_actual_sung_form_and_order(self):
        bad = copy.deepcopy(self.base)
        bad["lines"][0]["tokens"][2]["surface"] = "たたむ"
        with self.assertRaisesRegex(mod.LessonError, "语块词面"):
            mod.validate(bad)
        self.assertEqual(mod.validate(self.base)["lines"][1]["tokens"][4]["kana"], "を")

    def test_duplicate_keys_nonfinite_nontext_rejected(self):
        for text in ('{"title":"a","title":"b"}', '{"x":NaN}', '[]'):
            self.src.write_text(text, encoding="utf-8")
            with self.assertRaises(mod.LessonError):
                mod.load_lesson(self.src)
        for key in ("grammar", "kana", "romaji", "meaning"):
            bad = copy.deepcopy(self.base)
            bad["lines"][0]["tokens"][0][key] = ""
            with self.subTest(key=key), self.assertRaises(mod.LessonError):
                mod.validate(bad)

    def test_marker_required_once(self):
        for h in ("", 2 * mod.MARKER):
            with self.assertRaises(mod.LessonError):
                mod.render(h, self.base)


if __name__ == "__main__":
    unittest.main()

