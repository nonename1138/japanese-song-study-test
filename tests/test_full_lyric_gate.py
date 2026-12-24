"""Independent strict-mode regressions: no incomplete video can publish."""
import copy
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave

from workflow_fixture import checked_cli
from lyric_fixture import write_checklist, write_json

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(os.getenv("JAPANESE_STUDY_QA_SCRIPTS", ROOT / "scripts"))
READY = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))

# Independent known script for the original test composition. The same
# refrain occurs twice (separate IDs and separate times).
REFERENCE = ("窓を開ける。", "影を数える。", "窓を開ける。", "夜を歩こう。")


def card(key, surface, kana, translation, start, end):
    return {
        "occurrenceId": key, "start": start, "end": end,
        "text": surface, "translation": translation,
        "tokens": [{"surface": surface, "kana": kana, "romaji": "fixture",
                    "grammar": "原创测试", "meaning": translation}],
    }


@unittest.skipUnless(READY, "Requires FFmpeg and ffprobe")
class FullCoverageCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="jp-coverage-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "song.wav"
        self.proof = self.root / "separate-evidence.json"
        self.raw = self.root / "lesson.json"
        self.output = self.root / "output.mp4"
        self.make_wav(self.source, 14)
        write_checklist(self.proof, self.source, REFERENCE, [(.25,.78),(1.02,1.49),(1.73,2.13),(2.45,2.91)])
        self.data = {
            "title": "Test lesson",
            "lines": [
                card("L001", "窓を開ける", "まどをあける", "打开窗户", .25, .78),
                card("L002", "影を数える", "かげをかぞえる", "数影子", 1.02, 1.49),
                card("L003", "窓を開ける", "まどをあける", "打开窗户", 1.73, 2.13),
                card("L004", "夜を歩こう", "よるをあるこう", "在夜里散步吧", 2.45, 2.91),
            ],
        }

    @staticmethod
    def make_wav(path, sample):
        with wave.open(str(path), "wb") as f:
            f.setparams((1, 2, 24_000, 0, "NONE", "not compressed"))
            samples = struct.pack("<h", sample) + bytes(2 * (24_000 * 4 - 1))
            f.writeframes(samples)

    def run_render(self, *, media=None, checklist=True):
        write_json(self.raw, self.data)
        manifest = ["--lyric-checklist", str(self.proof)] if checklist else []
        cmd = [sys.executable, "-B", str(SCRIPTS/"render_video.py"), str(self.raw),
               str(media or self.source), "--output", str(self.output),
               "--width", "1280", "--height", "720", *manifest]
        return checked_cli(cmd, encoding="utf8")

    def reject(self, **kwargs):
        proc = self.run_render(**kwargs)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertTrue(proc.stderr.strip())
        self.assertNotIn("Traceback", proc.stderr)
        self.assertFalse(list(self.root.glob("output.*")), proc.stderr)
        self.assertFalse(list(self.root.glob(".jp-lesson-*")), proc.stderr)
        return proc.stderr

    def test_complete_reference_with_contiguous_split_can_render(self):
        try:
            import PIL
        except ImportError:
            self.skipTest("requires Pillow")
        # The complete trusted phrase can wrap into two readable consecutive
        # cards if ALL written words are represented, in original order.
        self.data["lines"][1:2] = [
            card("L002", "影を", "かげを", "把影子", 1.02, 1.19),
            card("L002", "数える", "かぞえる", "数起来", 1.19, 1.49),
        ]
        proof = json.loads(self.proof.read_text(encoding="utf8"))
        proof["occurrences"][1]["fragmentFirstWords"] = [
            {"start": 1.02, "evidence": "Independent synthetic fixture marker A"},
            {"start": 1.19, "evidence": "Independent synthetic fixture marker B"}]
        write_json(self.proof, proof)
        proc = self.run_render()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["decodedAudio"], "identical")
        self.assertTrue(Path(result["output"]).is_file())
        self.assertEqual(result["samples"], [96000])

    def test_missing_an_entire_sung_line_fails_closed(self):
        del self.data["lines"][1]
        self.reject()

    def test_one_word_fragment_replacing_entire_line_fails_closed(self):
        # Satisfies conventional shape and text==joined(surface). Only
        # verification against the independent whole line reveals the loss.
        self.data["lines"][1] = card("L002", "影", "かげ", "影子", 1.02, 1.49)
        self.reject()

    def test_missing_one_refrain_occurrence_fails_even_with_identical_text_present(self):
        del self.data["lines"][2]  # L001 still uses the same full text.
        self.reject()

    def test_complete_lyrics_with_changed_refrain_order_fail(self):
        self.data["lines"][0]["occurrenceId"] = "L003"
        self.data["lines"][2]["occurrenceId"] = "L001"
        self.reject()

    def test_unreviewed_untimed_or_placeholder_card_cannot_cover_lyrics(self):
        for flag in ({'confidence':'low'}, {'start':None, 'end':None},
                     {'translation':'TBD'}, {'note':'歌词无法识别'}):
            with self.subTest(flag=flag):
                row = self.data["lines"][1]
                old = copy.deepcopy(row)
                row.update(flag)
                self.assertIn('L002',self.reject())
                self.data["lines"][1] = old

    def test_wrong_recording_with_exact_same_runtime_is_rejected(self):
        other = self.root/"same-song-other-edition.wav"
        self.make_wav(other, 83)
        self.assertEqual(self.source.stat().st_size, other.stat().st_size)
        self.assertNotEqual(self.source.read_bytes(), other.read_bytes())
        self.assertIn("SHA-256", self.reject(media=other))

    def test_card_with_no_possible_frame_cannot_claim_coverage(self):
        # At 30 fps there are frames at 1.0 and 1.0333 s, but none while
        # this card would be current (1.003 s through 1.016 s).
        self.data["lines"][1].update(start=1.003,end=1.016)
        self.data["lines"][2]["start"] = 1.016
        proof = json.loads(self.proof.read_text(encoding="utf8"))
        proof["occurrences"][1].update(verifiedStart=1.003, verifiedEnd=1.016)
        proof["occurrences"][2].update(verifiedStart=1.016)
        write_json(self.proof, proof)
        self.assertIn("L002", self.reject())

    def test_cli_does_not_publish_without_independent_checklist(self):
        self.assertIn("--lyric-checklist", self.reject(checklist=False))


if __name__ == "__main__":
    unittest.main()
