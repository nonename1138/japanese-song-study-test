"""Mode-independent final-delivery invariants, using only made-up evidence."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from lyric_coverage import CoverageError, check_lyric_coverage, check_timeline, require_delivery_timing
from render_video import apply_verified_ticks, _presentation_clock, render, RenderError
from video_cards import teachable


class RecordingTimingGate(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.media = Path(self.temp.name, "recording.bin")
        self.media.write_bytes(b"identity only: not an audio recording")
        self.file = Path(self.temp.name, "reference.json")
        self.ref = {"schemaVersion": 1, "recording": "synthetic boundary fixture",
                    "source": {"type": "original", "reference": "Independent synthetic specification"},
                    "mediaSha256": hashlib.sha256(self.media.read_bytes()).hexdigest(),
                    "occurrences": []}
        self.doc = {"title": "fixture", "lines": []}
        # Identical text repeats at a different time: these are different occurrences.
        for i, word in enumerate(("alpha", "bravo", "alpha")):
            key, start, end = f"L{i+1}", i+0.1, i+0.9
            self.ref["occurrences"].append(dict(id=key, text=word, verifiedStart=start, verifiedEnd=end))
            self.doc["lines"].append(dict(occurrenceId=key, text=word, start=start, end=end,
                                          confidence="verified", translation=word, tokens=[
                                              dict(kana=word, surface=word, grammar="noun", meaning=word)]))

    def check(self):
        self.file.write_text(json.dumps(self.ref), encoding="utf8")
        audited = {}; lesson = copy.deepcopy(self.doc)
        self.assertEqual(check_lyric_coverage(lesson, self.file, self.media, teachable,
                                              audit=audited), len(self.ref["occurrences"]))
        return audited, lesson

    def test_text_only_self_attestation_has_no_delivery_authority(self):
        for occ, row in zip(self.ref["occurrences"], self.doc["lines"]):
            del occ["verifiedStart"], occ["verifiedEnd"]
            row.update(firstWordStart=row["start"], vocalEnd=row["end"],
                       firstWordEvidence="copied from lesson", reviewedCueStart=row["start"])
        a, lesson = self.check()
        self.assertEqual((a["missingRangeOccurrences"], a["missingOnsetCards"]),
                         (["L1", "L2", "L3"], [1, 2, 3]))
        self.assertTrue(all("firstWordStart" not in r and "vocalEnd" not in r for r in lesson["lines"]))
        self.assertEqual(a["timingAssurance"], "layout-preview-only")
        with self.assertRaisesRegex(CoverageError, "recording-bound"):
            require_delivery_timing(a)

    def test_real_render_entry_blocks_unbound_sham_before_mode_or_encoder(self):
        from unittest.mock import patch
        self.media = self.media.rename(self.media.with_suffix(".mp4"))
        for item in self.ref["occurrences"]:
            del item["verifiedStart"], item["verifiedEnd"]
        for row in self.doc["lines"]:
            row["tokens"][0]["romaji"] = "fixture"
        lesson = Path(self.temp.name, "lesson.json")
        lesson.write_text(json.dumps(self.doc), encoding="utf8")
        self.file.write_text(json.dumps(self.ref), encoding="utf8")
        output = Path(self.temp.name, "result.mp4")
        with patch("render_video._local", side_effect=AssertionError("probe or encoder ran")):
            for style in (dict(mv_layout="pane", card_arrangement="single"),
                          dict(mv_layout="overlay", card_arrangement="auto"),
                          dict(card_arrangement="stacked"), dict(card_arrangement="side-by-side"),
                          dict(background_image=Path(self.temp.name, "poster.png"))):
                with self.subTest(style=style), self.assertRaisesRegex(RenderError, "recording-bound"):
                    render(lesson, self.media, output, lyric_checklist=self.file, **style)
                self.assertFalse(output.exists())

    def test_old_reviewed_ranges_are_valid_but_not_exact_first_words(self):
        a, lesson = self.check()
        require_delivery_timing(a)
        self.assertEqual((a["occurrences"], a["verifiedRangeOccurrences"], a["firstWordCards"],
                          a["reviewedOnlyCards"], a["timingAssurance"]),
                         (3, 3, 0, 3, "reviewed-cue-fallback"))
        self.assertEqual([r["reviewedCueStart"] for r in lesson["lines"]], [.1, 1.1, 2.1])

    def test_claims_cannot_upgrade_evidence_by_skipping_first_or_last_occurrence(self):
        for i in (0, -1):
            with self.subTest(i=i):
                original = copy.deepcopy(self.ref)
                row = self.ref["occurrences"][i]
                row.update(firstWordStart=row.pop("verifiedStart"), firstWordEvidence="synthetic sample index")
                row.pop("verifiedEnd")
                a, _ = self.check()
                self.assertFalse(a["deliveryReady"])
                self.assertEqual(a["firstWordCards"], 1)
                self.assertEqual(a["missingRangeOccurrences"], [row["id"]])
                with self.assertRaises(CoverageError):
                    require_delivery_timing(a)
                self.ref = original

    def test_conflicting_and_explicitly_placeholder_first_word_evidence_is_not_verified(self):
        for x, note in ((True, "fixture"), (float("nan"), "fixture"), (float("inf"), "fixture"),
                        (.05, "before its range"), (.90, "at exclusive end"), (1.2, "in next occurrence"),
                        (.20, "TBD"), (.20, "待核对")):
            with self.subTest(x=x, note=note):
                self.ref["occurrences"][0].update(firstWordStart=x, firstWordEvidence=note)
                with self.assertRaises(ValueError):
                    self.check()

    def test_explicit_draft_or_pending_entry_cannot_be_promoted_by_good_timestamps(self):
        self.ref.update(reviewStatus="draft", unresolved=["second section incomplete"])
        self.ref["occurrences"][1]["status"] = "unreviewed"
        a, _ = self.check()
        self.assertEqual((a["pendingReviews"], a["timingAssurance"]),
                         (["checklist", "L2"], "layout-preview-only"))
        with self.assertRaisesRegex(CoverageError, "审查标记"):
            require_delivery_timing(a)
        self.ref.update(reviewStatus="complete", unresolved=[])
        self.ref["occurrences"][1]["status"] = "verified"
        require_delivery_timing(self.check()[0])

    def test_checklist_builder_does_not_drop_local_pending_issues_into_trusted_ranges(self):
        from unittest.mock import patch
        from prepare_lyrics import build_checklist
        review = copy.deepcopy(self.ref)
        review.update(reviewStatus="complete", unresolved=[])
        for item in review["occurrences"]:
            item.update(start=item.pop("verifiedStart"), end=item.pop("verifiedEnd"), status="verified")
        review["occurrences"][-1]["unresolved"] = ["Still need to listen to this final repetition"]
        self.file.write_text(json.dumps(review), encoding="utf8")
        target = self.file.with_name("bound-checklist.json")
        with patch("prepare_lyrics.inspect_media", return_value={"mediaSha256":review["mediaSha256"],
                                                                "durationSeconds":3.0}):
            with self.assertRaisesRegex(ValueError, "L003"):
                build_checklist(self.media, self.file, target)
        self.assertFalse(target.exists())

    def test_unresolved_tail_even_at_eof_blocks_formal_delivery(self):
        for i in (0, 2):
            with self.subTest(i=i):
                self.ref["occurrences"][i]["vocalOverlap"] = "unresolved"
                a, _ = self.check()
                self.assertEqual(a["unresolvedOverlaps"], [f"L{i+1}"])
                self.assertEqual(a["timingAssurance"], "layout-preview-only")
                with self.assertRaisesRegex(CoverageError, "尾音"):
                    require_delivery_timing(a)
                del self.ref["occurrences"][i]["vocalOverlap"]

    def test_wrong_source_out_of_range_and_nonmonotone_ranges_are_rejected(self):
        a, lesson = self.check()
        with self.assertRaises(CoverageError):
            check_timeline(lesson["lines"], 2.3)
        self.ref["occurrences"][1].update(verifiedStart=.5)
        with self.assertRaises(CoverageError):
            self.check()
        self.ref["occurrences"][1].update(verifiedStart=1.1)
        self.media.write_bytes(b"different recording")
        with self.assertRaisesRegex(CoverageError, "SHA-256"):
            self.check()

    def test_split_fragment_cannot_inherit_original_line_onset(self):
        line = self.doc["lines"][0]
        self.doc["lines"][:1] = [dict(line, text="al", end=.41), dict(line, text="pha", start=.41)]
        a, _ = self.check()
        self.assertEqual(a["missingOnsetCards"], [2])
        with self.assertRaises(CoverageError): require_delivery_timing(a)
        self.ref["occurrences"][0]["fragmentFirstWords"] = [
            {"start": .12, "evidence": "specification: first fragment"},
            {"start": .46, "evidence": "specification: second fragment"}]
        a, _ = self.check()
        require_delivery_timing(a)
        self.assertEqual((a["verifiedRangeOccurrences"], a["firstWordCards"], a["reviewedOnlyCards"]), (3, 2, 2))

    def test_nonstacked_encoder_uses_exact_onset_and_outgoing_sustain_not_display_start(self):
        for item in self.ref["occurrences"]:
            item.update(firstWordStart=round(item["verifiedStart"] + .015, 3),
                        firstWordEvidence="synthetic specification: exact first word")
        self.ref["occurrences"][0].update(vocalEnd=1.36, vocalEndKind="sustained-vocal-release",
                                           vocalEndEvidence="synthetic specification: outgoing sustain")
        a, lesson = self.check()
        require_delivery_timing(a)
        self.assertEqual(a["timingAssurance"], "first-word-verified")
        frames = [i/25 for i in range(76)]
        plan = SimpleNamespace(timed=[True, True, True])
        pictures = [Path("a.png"), Path("b.png"), Path("c.png")]
        result = apply_verified_ticks(lesson, plan, pictures, _presentation_clock(frames, 3.04))
        self.assertEqual(result, pictures)
        self.assertEqual(result.rate, 1_000_000)
        self.assertEqual(result.ticks, [0, 1_360_000, 2_120_000])
        self.assertIs(apply_verified_ticks(lesson, plan, result, None), result)


if __name__ == "__main__":
    unittest.main()
