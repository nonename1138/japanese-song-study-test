"""Smoke tests for the agent-side, noninteractive audio-only preparation path."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from workflow_fixture import checked_cli
from lyric_fixture import write_json

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(os.getenv("JAPANESE_STUDY_QA_SCRIPTS", ROOT / "scripts"))
FFMPEG = shutil.which("ffmpeg")
SOURCE_TAGS = {"title":"摺り紙", "artist":"Fixture Learner", "album":"Original Test"}
REFERENCE = [
    {"text":"窓を開ける。","start":.42,"end":.90,"status":"verified"},
    {"text":"雨が止んだ。","start":1.20,"end":1.65,"status":"verified"},
    {"text":"窓を開ける。","start":2.0,"end":2.50,"status":"verified"},
]


@unittest.skipUnless(FFMPEG and shutil.which("ffprobe"), "requires FFmpeg/FFprobe")
class AudioOnlyPreparationCLI(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(prefix="japanese-prepare-")
        self.addCleanup(tmp.cleanup)
        self.directory=Path(tmp.name)
        self.media=self.directory/"曲のみ.m4a"
        self.review_path=self.directory/"agent-review.json"
        self.proof=self.directory/"checklist.json"
        self.command([FFMPEG,"-v","error","-nostdin","-f","lavfi","-i","sine=r=24000:d=3",
                      "-c:a","aac","-metadata","comment=private-fixture-sentinel",
                      *[part for k,v in SOURCE_TAGS.items() for part in ("-metadata",f"{k}={v}")],
                      self.media])
        self.sha=hashlib.sha256(self.media.read_bytes()).hexdigest()
        # The test pretends the agent already checked independent text/timing
        # evidence. The synthesized diagnostic tone contains no vocal.
        self.review={"schemaVersion":1,"mediaSha256":self.sha,
                     "recording":"Original Test fixture, edition 1",
                     "source":{"type":"original","reference":"Independent pytest score for diagnostic fixture"},
                     "reviewStatus":"complete","unresolved":[],
                     "occurrences":[r.copy() for r in REFERENCE]}

    def command(self,cmd,expected=0):
        p=subprocess.run(list(map(str,cmd)),capture_output=True,timeout=40,
                         env=dict(os.environ,PYTHONUTF8="1"),encoding="utf8")
        self.assertEqual(p.returncode,expected,p.stdout+p.stderr)
        self.assertNotIn("Traceback",p.stderr)
        return p

    def prepare(self,*args,expected=0):
        return self.command([sys.executable,"-B",SCRIPTS/"prepare_lyrics.py",*args],expected)

    def checklist(self,expected=0):
        write_json(self.review_path,self.review)
        return self.prepare("checklist",self.media,"--review",self.review_path,"--out",self.proof,
                            expected=expected)

    def reject(self):
        p=self.checklist(expected=2)
        self.assertTrue(p.stderr.strip())
        self.assertFalse(self.proof.exists())
        return p.stderr

    def test_inspect_only_reveals_recording_clues_not_file_path_or_private_tags(self):
        r=json.loads(self.prepare("inspect",self.media).stdout)
        self.assertEqual(r["mediaSha256"],self.sha)
        self.assertEqual(r["fileName"],self.media.name)
        self.assertEqual(r["tags"],SOURCE_TAGS)
        self.assertEqual(r["audioTracks"][0]["codec"],"aac")
        self.assertLess(abs(r["durationSeconds"]-3.0),.025)
        self.assertNotIn(str(self.directory),str(r))
        self.assertNotIn("lyricChecklist",r)
        self.assertEqual(list(self.directory.iterdir()),[self.media])

    def test_review_to_checklist_retains_evidenced_split_sung_entries(self):
        marks=[{"start":.438,"evidence":"Synthetic first fragment"},
               {"start":.641,"evidence":"Synthetic second fragment"}]
        self.review["occurrences"][0]["fragmentFirstWords"]=marks
        self.checklist()
        records=json.loads(self.proof.read_text(encoding="utf8"))["occurrences"]
        self.assertEqual(records[0]["fragmentFirstWords"],marks)
        self.assertNotIn("fragmentFirstWords",records[1])

    def test_audio_review_preserves_explicit_first_word_tail_and_no_inferred_mark(self):
        first=dict(firstWordStart=.44875,firstWordEvidence="Original recording sample index.")
        release=dict(vocalEnd=1.26225,vocalEndKind="sustained-vocal-release",
                     vocalEndEvidence="Independently reviewed final held note.")
        self.review["occurrences"][0].update(**first,**release)
        self.review["occurrences"][1]["vocalOverlap"]="unresolved"
        self.checklist()
        items=json.loads(self.proof.read_text(encoding="utf8"))["occurrences"]
        self.assertEqual({k:items[0][k] for k in first},first)
        self.assertEqual({k:items[0][k] for k in release},release)
        self.assertEqual(items[1]["vocalOverlap"],"unresolved")
        self.assertNotIn("firstWordStart",items[2])
        self.assertNotIn("vocalEnd",items[2])

    def test_agent_created_complete_review_becomes_strict_checklist_then_renders(self):
        try: import PIL
        except ImportError: self.skipTest("requires Pillow")
        data=json.loads(self.checklist().stdout)
        self.assertEqual(data["occurrences"],3)
        check=json.loads(self.proof.read_text(encoding="utf8"))
        self.assertEqual(check["mediaSha256"],self.sha)
        self.assertEqual(check["source"],self.review["source"])
        expected=[(f"L{i:03d}",r["text"],r["start"],r["end"]) for i,r in enumerate(REFERENCE,1)]
        actual=[(r["id"],r["text"],r["verifiedStart"],r["verifiedEnd"]) for r in check["occurrences"]]
        self.assertEqual(expected,actual)
        # Split the original lines into user-facing study cards separately from
        # the independent review; punctuation is the only difference.
        pairs=[("窓を開ける","まどをあける","打开窗"),("雨が止んだ","あめがやんだ","雨停了"),
               ("窓を開ける","まどをあける","打开窗")]
        cards=[]
        for i,(text,kana,cn) in enumerate(pairs,1):
            r=REFERENCE[i-1]
            cards.append({"occurrenceId":f"L{i:03d}","start":r["start"],"end":r["end"],"text":text,
                          "translation":cn,"tokens":[{"surface":text,"romaji":"fixture","kana":kana,
                                                     "grammar":"原创测试","meaning":cn}]})
        content=write_json(self.directory/"cards.json",{"title":"Synthetic gate test","lines":cards})
        p=checked_cli([sys.executable,"-B",SCRIPTS/"render_video.py",content,self.media,
                        "--lyric-checklist",self.proof,"--output",self.directory/"study.mp4",
                        "--width","1280","--height","720"], encoding="utf8")
        self.assertEqual(p.returncode, 0, p.stderr)
        result=json.loads(p.stdout)
        self.assertEqual(result["lyricCoverage"],"complete-against-checklist")
        self.assertEqual(result["decodedAudio"],"identical")
        self.assertTrue(Path(result["output"]).is_file())
        self.assertEqual(hashlib.sha256(self.media.read_bytes()).hexdigest(),self.sha)
        # A fully worded lesson cannot quietly shift the independently checked onset.
        cards[0]["start"] += .12
        write_json(content,{"title":"Bad cue regression","lines":cards})
        out=self.directory/"shifted.mp4"
        p=self.command([sys.executable,"-B",SCRIPTS/"render_video.py",content,self.media,
                        "--lyric-checklist",self.proof,"--output",out,
                        "--width","1280","--height","720"],expected=2)
        self.assertIn("L001",p.stderr)
        self.assertFalse(list(self.directory.glob("shifted.*")))

    def test_raw_asr_is_not_verified_provenance(self):
        self.review["occurrences"][1]["status"]="unreviewed"
        self.assertIn("L002",self.reject())

    def test_nonempty_unresolved_rejects_even_with_complete_status(self):
        self.review["unresolved"]=[{"start":.9,"end":1.2,"reason":"can't distinguish the words"}]
        self.reject()

    def test_audio_review_for_another_recording_is_rejected(self):
        self.review["mediaSha256"]="0"*64
        self.assertIn("SHA-256",self.reject())

    def test_unsafe_timing_and_unrecognized_placeholder_cannot_be_certified(self):
        for pending in ({"start":.72}, {"end":3.4}, {"text":"[歌词无法识别]"}):
            with self.subTest(pending=pending):
                self.review["occurrences"][1] = {**REFERENCE[1],**pending}
                self.assertIn("L002",self.reject())

    def test_audio_only_does_not_bypass_review_step(self):
        self.prepare("checklist",self.media,"--out",self.proof,expected=2)
        self.assertFalse(self.proof.exists())

    def test_existing_checklist_never_overwritten(self):
        self.proof.write_bytes(b"leave this")
        self.checklist(expected=2)
        self.assertEqual(self.proof.read_bytes(),b"leave this")


if __name__ == "__main__":
    unittest.main()
