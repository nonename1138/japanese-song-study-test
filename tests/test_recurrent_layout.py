"""Distribution regressions for the whole-song decision. Only invented glyph fixtures."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_whole_song_preflight import lesson, plan, SCRIPTS
from workflow_fixture import accept_fixture_samples
from lyric_fixture import write_checklist
from PIL import Image


def make_lesson(edge_ids, *, n=46, reverse=False, title="sample composition"):
    """Place exact short/long transitions without adapting their size or metadata."""
    ids = set(edge_ids)
    assert len(ids) == len(edge_ids) and min(ids) >= 0 and max(ids) < n-1
    shapes = ["S"]
    for edge in range(n-1):
        prev = shapes[-1]
        shapes.append(("L" if prev == "S" else "S") if edge in ids else prev)
    if reverse:
        shapes.reverse()
    data = lesson("".join(shapes))
    data["title"] = title
    return data


def score(edge_ids, **options):
    return plan(make_lesson(edge_ids, **options)).report


BROAD = (1, 3, 6, 8, 12, 14, 17, 19, 21, 23, 26, 29, 31, 33)


class RecurrentLayout(unittest.TestCase):
    def test_broad_recurrence_can_end_in_a_long_quiet_section(self):
        result = score(BROAD)
        self.assertEqual(result["metrics"]["changesPerQuarter"], [4, 5, 5, 0])
        self.assertEqual(result["metrics"]["markedChanges"], 14)
        self.assertEqual(result["selectedMode"], "stacked")

    def test_broad_recurrence_can_start_after_a_long_quiet_section(self):
        result = score(BROAD, reverse=True)
        self.assertEqual(result["metrics"]["markedChanges"], 14)
        self.assertEqual(result["metrics"]["changesPerQuarter"][0], 0)
        self.assertEqual(result["selectedMode"], "stacked")

    def test_equal_count_in_a_single_burst_crossing_quarter_seams_stays_single(self):
        for start in (5, 10, 15, 19, 23, 29):
            with self.subTest(start=start):
                result = score(tuple(range(start, start+14)))
                self.assertEqual(result["metrics"]["markedChanges"], 14)
                self.assertEqual(result["selectedMode"], "single")

    def test_one_dense_burst_and_single_outliers_do_not_create_broad_support(self):
        # There is evidence in all four quarters and at both extremes. Neither
        # a long first-to-last span nor a nonzero bin count makes it recurrent.
        result = score((2, 3, *range(19,29), 40, 41))
        self.assertEqual(result["metrics"]["markedChanges"], 14)
        self.assertTrue(all(result["metrics"]["changesPerQuarter"]))
        self.assertEqual(result["selectedMode"], "single")

    def test_narrow_rail_clipping_does_not_erase_or_invent_recurrence(self):
        """Test at actual glyph advances. The projected width must never be drawn."""
        for ids, expected in ((BROAD, "stacked"), (tuple(range(15,29)), "single")):
            with self.subTest(expected=expected):
                data = make_lesson(ids)
                for row in data["lines"]:
                    # Make the dominant background the wider of the two,
                    # so that even the *localized* control triggers remeasurement.
                    n = 8 if row["text"] == "a" else 4
                    proto = dict(surface="lantern", kana="lantern", romaji="lantern",
                                 meaning="under a lantern", grammar="descriptive", kind="noun")
                    row["tokens"] = [dict(proto) for _ in range(n)]
                    row["text"] = " ".join(token["surface"] for token in row["tokens"])
                    row["translation"] = "the night"
                narrow = dict(width=1920, height=1080, overlay_box=(.19,.50,.62,.48))
                result = plan(data, **narrow)
                r = result.report
                self.assertGreaterEqual(r["metrics"]["railCappedCards"], 12)
                self.assertGreater(max(m["referenceWidth"] for m in r["measurements"]),
                                   max(m["width"] for m in r["measurements"]))
                self.assertEqual(r["selectedMode"], expected)
                pane, slot = r["fixedGeometry"][2:4]
                self.assertLessEqual(max(result.widths), pane)
                self.assertTrue(all(actual is not None and actual[1][-1] <= slot
                                    for actual in result.layouts))

    def test_title_is_not_evidence_of_a_layout_pattern(self):
        for title in ("", "untitled_793", "the same title on incompatible patterns"):
            with self.subTest(title=title):
                self.assertEqual(score(BROAD, title=title)["selectedMode"], "stacked")
                self.assertEqual(score(tuple(range(14, 28)), title=title)["selectedMode"], "single")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class RecurrentLayoutCLI(unittest.TestCase):
    def test_quiet_ending_is_preflighted_then_encoded_as_stacked(self):
        env = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")

        def run(argv):
            p = subprocess.run([str(v) for v in argv], capture_output=True, env=env, timeout=120)
            self.assertEqual(p.returncode, 0, p.stderr.decode("utf8", "replace")[-1500:])
            return p.stdout

        with tempfile.TemporaryDirectory(prefix="jp-broad-") as tmp:
            wd = Path(tmp)
            song = make_lesson(BROAD)
            # Original, synthetic waveform, unrelated to any real recording.
            m4a, mp4, poster = wd/"original.m4a", wd/"out.mp4", wd/"poster.png"
            data, ref, lock = wd/"data.json", wd/"check.json", wd/"layout.json"
            ff = [shutil.which("ffmpeg"), "-v", "error", "-nostdin"]
            run([*ff, "-f", "lavfi", "-i", "sine=frequency=557:duration=14:sample_rate=44100",
                 "-c:a", "aac", m4a])
            Image.new("RGB", (1280,720), (29,46,63)).save(poster)
            data.write_text(json.dumps(song), encoding="utf8")
            write_checklist(ref, m4a, [line["text"] for line in song["lines"]],
                            [(round(i*.30+.025,3), round(i*.30+.23,3)) for i in range(46)])
            cli = [sys.executable, "-B", SCRIPTS/"render_video.py", data, m4a, "--lyric-checklist", ref,
                   "--width", 1280, "--height", 720, "--background-image", poster,
                   "--card-box", ".03,.50,.94,.48"]
            samples = wd/"synthetic-samples"
            preflight = run([*cli, "--preflight-only", "--save-layout-plan", lock, "--sample-dir", samples])
            pre = json.loads(preflight)["layoutPlan"]
            self.assertEqual(pre["selectedMode"], "stacked")
            self.assertFalse(mp4.exists())
            review = accept_fixture_samples(samples)
            rendered = json.loads(run([*cli, "--use-layout-plan", lock, "--review-file", review, "--output", mp4]))
            self.assertEqual(rendered["layoutPlan"], pre)
            self.assertEqual(rendered["cardArrangement"], "stacked")
            def pcm(path):
                return run([*ff, "-i", path, "-map", "0:a:0", "-f", "s16le", "-c:a", "pcm_s16le", "pipe:1"])
            self.assertEqual(pcm(m4a), pcm(mp4))


if __name__ == "__main__":
    unittest.main()


