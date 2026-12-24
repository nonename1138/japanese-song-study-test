"""1.2: verify actual decoded study frames, onset switches, and original sound.

Only original synthetic diagnostic material; offline, no media/source downloads.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(os.getenv("JAPANESE_STUDY_QA_SCRIPTS", ROOT / "scripts"))
sys.path.insert(0, str(SCRIPTS))
from render_video import _cue_images, RenderError
from workflow_fixture import checked_cli
from lyric_fixture import write_checklist


class HoldTimeline(unittest.TestCase):
    def manifest(self, rows, duration=3):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            return _cue_images({"lines": rows}, [p/f"class-{n}.png" for n in range(len(rows))],
                               p/"blank.png", p, duration).read_text(encoding="ascii")

    def test_pending_lines_do_not_advance_or_clear_current(self):
        text = self.manifest([
            dict(start=None, end=None),                         # no timing
            dict(start=.21, end=.42),                           # first trusted pair
            dict(start=.51, end=.56, confidence="low"),         # unreviewed
            dict(start=.66, end=.85, translation="无法识别"),    # diagnostic, not teaching
            dict(start=1.621, end=1.80),                        # next trusted onset
            dict(start=2.4, end=2.53, note="听辨待核"),           # not an outro change
        ])
        files = [s for s in text.splitlines() if s.startswith("file ")]
        self.assertEqual(files, ["file 'class-1.png'", "file 'class-4.png'", "file 'class-4.png'"])
        self.assertIn("duration 1.621", text)
        self.assertNotIn("blank.png", text)

    def test_whole_song_without_a_teachable_timing_fails(self):
        with self.assertRaises((RenderError, ValueError)):
            self.manifest([dict(start=None, end=None), dict(start=.22, end=.42, confidence="low")])

    def test_eligible_time_after_end_is_rejected_not_pinned_to_outro(self):
        with self.assertRaises((RenderError, ValueError)):
            self.manifest([dict(start=.1,end=.3), dict(start=5.,end=6.)], duration=3)

    def test_gap_holds_with_only_one_cue(self):
        text = self.manifest([dict(start=.73, end=.8)], duration=15)
        self.assertNotIn("blank.png", text)
        self.assertEqual(text.count("file 'class-0.png'"), 2)


def call(argv):
    p = subprocess.run([str(x) for x in argv], capture_output=True, timeout=100,
                       env=dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1"))
    if p.returncode:
        raise AssertionError(f"{Path(argv[0]).name} returned {p.returncode}: {p.stderr[-1800:].decode('utf-8', 'replace')}")
    return p.stdout


def row(text, kana, romaji, meaning, start, end):
    return dict(text=text, translation=meaning, start=start, end=end,
                tokens=[dict(surface=text, kana=kana, romaji=romaji, meaning=meaning,
                             grammar="名词", kind="noun")])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class CLIDecodedFrames(unittest.TestCase):
    def test_no_blank_or_unscheduled_cut_in_any_output_frame(self):
        self.check_no_blank_or_unscheduled_cut("auto")

    def test_no_blank_or_unscheduled_cut_with_two_forced_cards(self):
        self.check_no_blank_or_unscheduled_cut("stacked")

    def check_no_blank_or_unscheduled_cut(self, arrangement):
        try:
            import PIL
        except ImportError:
            self.skipTest("requires Pillow")
        # Three study cards with a long break and a silent tail.
        lesson = dict(title="自作動作試験", lines=[
            row("窓", "まど", "ma do", "窗", .423, .762),
            row("自転車", "じてんしゃ", "ji te n sha", "自行车", 1.617, 1.800),
            row("野菜", "やさい", "ya sa i", "蔬菜", 2.423, 2.59),
        ])
        for n,line in enumerate(lesson['lines'],1):
            line['occurrenceId']=f'L{n:03d}'
        with tempfile.TemporaryDirectory(prefix="study-hold-") as tmp:
            folder = Path(tmp)
            raw, src, dst = folder/"课.json", folder/"原音.m4a", folder/"学习.mp4"
            raw.write_text(json.dumps(lesson, ensure_ascii=False), encoding="utf-8")
            f = shutil.which("ffmpeg")
            c = [f, "-v","error","-nostdin"]
            # Silence is in the middle and at the end of the actual audio as well.
            call([*c,"-f","lavfi","-i","sine=frequency=437:sample_rate=44100:duration=3.6",
                  "-af","volume=0:enable='between(t,0.8,1.5)+gte(t,2.65)'","-c:a","aac",src])
            original = hashlib.sha256(src.read_bytes()).digest()
            evidence = write_checklist(folder/'evidence.json',src,('窓','自転車','野菜'),[(.423,.762),(1.617,1.800),(2.423,2.59)])
            rendered = checked_cli([sys.executable,"-B",SCRIPTS/"render_video.py",raw,src,
                                      "--card-arrangement",arrangement,"--output",dst,"--width","1280","--height","720", "--lyric-checklist",evidence])
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            result = json.loads(rendered.stdout)
            output = Path(result["output"])
            self.assertTrue(output.is_file())
            self.assertEqual(result["audioMode"],"copy")
            self.assertEqual(hashlib.sha256(src.read_bytes()).digest(), original)
            # Verify independently, not just the renderer's own report.
            to_pcm = lambda file: call([*c,"-i",file,"-map","0:a:0","-c:a","pcm_f32le","-f","f32le","pipe:1"])
            self.assertEqual(to_pcm(src),to_pcm(output))
            # Read all output frames; a one-frame drop during a break must fail.
            w,h = 144,80
            payload=call([*c,"-i",output,"-map","0:v:0","-vf",f"scale={w}:{h}:flags=area,format=gray",
                          "-fps_mode","passthrough","-f","rawvideo","pipe:1"])
            size=w*h
            self.assertEqual(len(payload)%size,0)
            frames=[payload[n:n+size] for n in range(0,len(payload),size)]
            self.assertLessEqual(abs(len(frames)-108),1)
            # Auto may intentionally use a single card: test its visibility
            # independently in EVERY frame. Forced stacked additionally must
            # show both cards, so a missing companion cannot pass.
            for n,frame in enumerate(frames):
                self.assertGreater(sum(v>180 for v in frame)/size, .06, n)
                if arrangement == "stacked":
                    # No dummy companion after the last line starts.
                    for i in ((0,1) if n<math.ceil(2.423*30) else (0,)):
                        roi=frame[i*size//2:(i+1)*size//2]
                        self.assertGreater(sum(v>180 for v in roi)/len(roi),.025,(n,i))
            keys=[frames[17],frames[52],frames[76]]
            def gap(a,b):
                return sum(abs(x-y) for x,y in zip(a,b))/len(a)
            for a,b in zip(keys,keys[1:]):
                self.assertGreater(gap(a,b),.14)
            states=[min(range(len(keys)),key=lambda i:gap(frame,keys[i])) for frame in frames]
            changes=[(i,k) for i,k in enumerate(states) if not i or k!=states[i-1]]
            self.assertEqual([k for _,k in changes],list(range(len(keys))),changes)
            starts=(1.617,2.423)
            for (index,_),start in zip(changes[1:],starts):
                if arrangement=="stacked":
                    self.assertEqual(index,math.ceil(start*30),changes)
                else:
                    self.assertLessEqual(abs(index-math.ceil(start*30)),1,changes)

if __name__ == "__main__":
    unittest.main()
