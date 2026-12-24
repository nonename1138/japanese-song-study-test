"""Public-CLI misuse regressions on original geometric pictures + digital silence.

The cue fixture is a test oracle, not evidence of a real singer. No external music.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from lyric_fixture import write_checklist, write_json
from workflow_fixture import accept_fixture_samples

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
FF = shutil.which("ffmpeg")
FP = shutil.which("ffprobe")


@unittest.skipUnless(FF and FP, "needs FFmpeg and ffprobe")
class PublicCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="qa-public-render-")
        cls.addClassCleanup(cls.tmp.cleanup)
        d = cls.d = Path(cls.tmp.name)
        cls.src = d/"master.mp4"
        def media(path, color):
            subprocess.run([FF, "-nostdin", "-loglevel", "error", "-f","lavfi","-i",
                            f"color={color}:size=320x180:rate=12:duration=2",
                            "-f","lavfi","-i","anullsrc=r=24000:cl=mono","-t","2",
                            "-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac",str(path)],check=True)
        media(cls.src, "navy")
        cls.other = d/"other.mp4"
        media(cls.other, "maroon")
        cls.spans = ((.12,.53),(.73,1.20),(1.34,1.83))
        cls.texts = ("north", "south", "north")
        rows = [dict(occurrenceId=f"L{i:03d}", start=a,end=b,text=t,translation=t,
                     tokens=[dict(surface=t,kana=t,romaji=t,grammar="direction",meaning=t)])
                for i,(t,(a,b)) in enumerate(zip(cls.texts,cls.spans),1)]
        cls.card = write_json(d/"lesson.json", dict(title="Synthetic markers",lines=rows))
        cls.proof = write_checklist(d/"proof.json",cls.src,cls.texts, cls.spans)
        cls.lock = d/"plan.json"
        cls.samples = d/"samples"
        cls.base = [sys.executable,"-B",SCRIPTS/"render_video.py",cls.card,cls.src,"--lyric-checklist",
                    cls.proof,"--width","1280","--height","720","--card-box",".035,.45,.92,.50"]
        cls.pre = cls.exe([*cls.base,"--preflight-only","--save-layout-plan",cls.lock,"--sample-dir",cls.samples])
        if cls.pre.returncode:
            raise RuntimeError(cls.pre.stderr)
        cls.review = accept_fixture_samples(cls.samples)

    @staticmethod
    def exe(cmd, **environ):
        return subprocess.run(list(map(str,cmd)), capture_output=True, encoding="utf8", timeout=120,
                              env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", **environ))

    def reject(self, cmd, stem, pattern, **environ):
        video, receipt = self.d/f"{stem}.mp4", self.d/f"{stem}.mp4.receipt.json"
        ledger = self.d/f"{stem}.txt"
        p = self.exe([*cmd,"--output",video,"--produced-list",ledger,"--song-name","QA"], **environ)
        self.assertNotEqual(p.returncode,0,p.stdout)
        self.assertRegex(p.stderr,pattern,p.stderr)
        self.assertNotIn("Traceback",p.stderr)
        self.assertFalse(video.exists())
        self.assertFalse(receipt.exists())
        self.assertFalse(ledger.exists())
        self.assertFalse(video.with_suffix(".mkv").exists())

    def final(self, base=None, lock=None, review=None):
        return [*(self.base if base is None else base),"--use-layout-plan",lock or self.lock,
                "--review-file",review or self.review]

    def test_same_text_repeats_are_distinct_and_pending_or_partial_review_cannot_deliver(self):
        pre=json.loads(self.pre.stdout)
        self.assertIs(pre["preflightOnly"],True)
        self.assertEqual(pre["lyricChecklistOccurrences"],3)
        self.assertEqual(pre["visualMode"],"overlay")
        self.assertEqual(pre["cardArrangement"],"single")
        self.assertEqual({r["currentCard"] for r in pre["sampleEvidence"]["rows"]},{1,2,3})
        p=self.samples/"test-review-pending.json"
        data=json.loads(self.review.read_text(encoding="utf8"))
        data["decision"]="pending"
        self.reject(self.final(review=write_json(p,data)),"reject-pending","pending")
        data["decision"]="accept"
        data["checks"]["cueTransitions"]=""
        self.reject(self.final(review=write_json(p,data)),"reject-unobserved","observation")

    def test_layout_reason_is_not_an_authorization_to_change_renderer_or_geometry(self):
        self.reject(self.final([*self.base,"--mv-layout","pane"]),"reject-pane","pane")
        for label, extra in (("mode",["--card-arrangement","stacked"]),
                             ("mask",["--cover-lyrics",".01,.05,.20,.10"])):
            self.reject(self.final([*self.base,*extra]),"reject-"+label,"[Pp]reflight changed")

    def test_reused_other_proof_other_media_changed_text_or_plan_cannot_register(self):
        other=list(self.base)
        other[other.index(self.src)]=self.other
        self.reject(self.final(other),"wrong-recording","SHA-256")
        new=write_checklist(self.d/"other-proof.json",self.other,self.texts,self.spans)
        other[other.index(self.proof)]=new
        self.reject(self.final(other),"same-time-different-recording","[Pp]reflight changed")
        derived=json.loads(self.card.read_text(encoding="utf8"))
        derived["lines"][0]["tokens"][0]["grammar"]="direction word"
        modified=write_json(self.d/"changed-text.json",derived)
        other=list(self.base); other[other.index(self.card)]=modified
        self.reject(self.final(other),"changed-cell","[Pp]reflight changed")
        report=json.loads(self.lock.read_text(encoding="utf8"))
        report["layoutPlan"]["fixedTableWidth"]-=1
        bad=write_json(self.d/"modified-plan.json",report)
        self.reject(self.final(lock=bad),"changed-width","[Pp]reflight changed")

    def test_self_written_timing_without_independent_marks_fails_even_in_single(self):
        proof=write_checklist(self.d/"only-text.json",self.src,self.texts)  # deliberately no checked timing
        args=list(self.base); args[args.index(self.proof)]=proof
        for mode in ("single","stacked"):
            with self.subTest(mode=mode):
                cli=[*args,"--card-arrangement",mode]
                p=self.exe([*cli,"--preflight-only"])
                self.assertEqual(p.returncode,0,p.stderr)
                self.assertFalse(json.loads(p.stdout)["layoutPlan"]["timingEvidence"]["deliveryReady"])
                self.reject(self.final(cli),"text-only-"+mode,"recording-bound")

    def test_changed_font_bytes_reject_stale_plan_even_with_identical_glyph_metrics(self):
        sys.path.insert(0, str(SCRIPTS))
        try:
            from video_cards import font_path
            original = Path(font_path("ja")[0])
        finally:
            sys.path.pop(0)
        fonts = self.d/"synthetic-font-test"
        fonts.mkdir()
        alternate = fonts/original.name  # same name, glyphs and face index
        shutil.copyfile(original, alternate)
        with alternate.open("ab") as f:
            f.write(b"QA metadata tail")
        self.reject(self.final(), "font-bytes-drift", "[Pp]reflight changed",
                    SONG_JAPANESE_JA_FONT=str(alternate))

    def test_changed_review_image_must_not_register_song(self):
        alt = self.d/"edited-samples"
        shutil.copytree(self.samples,alt)
        p = next(alt.glob("preview-*.png"))
        # Preserve the decoded image: even a byte-only mutation must count.
        with p.open("ab") as f:
            f.write(b"QA changed")
        self.reject(self.final(review=alt/self.review.name),"changed-preview","missing/changed")

    def test_accepted_silent_fixture_produces_exact_declared_video_and_one_title_only(self):
        out, ledger=self.d/"final.mp4", self.d/"produced.txt"
        p=self.exe([*self.final(),"--output",out,"--produced-list",ledger,"--song-name","Fixture QA"])
        self.assertEqual(p.returncode,0,p.stderr)
        result=json.loads(p.stdout)
        self.assertEqual(Path(result["output"]),out)
        self.assertEqual(result["originalVideoFrames"],24)
        self.assertEqual(result["decodedAudio"],"identical")
        self.assertEqual(hashlib.sha256(out.read_bytes()).hexdigest(),result["outputSha256"])
        for _ in range(2):
            resumed=self.exe([sys.executable,"-B",SCRIPTS/"release_delivery.py","--resume",out])
            self.assertEqual(resumed.returncode,0,resumed.stderr)
        self.assertEqual(ledger.read_text(encoding="utf8").splitlines(),["Fixture QA"])
        self.assertEqual(json.loads(Path(result["receipt"]).read_text(encoding="utf8"))["outputBytes"],out.stat().st_size)


if __name__ == "__main__":
    unittest.main()
