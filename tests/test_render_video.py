"""Offline regression checks for continuous video and exact original sound."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from render_video import _asamples, _canonical, _cue_images, render, RenderError
from workflow_fixture import checked_api
from lyric_fixture import ORIGINAL_FIXTURE_TEXTS, write_checklist
try:
    import PIL
except ImportError:
    PIL = None


class TimelineTests(unittest.TestCase):
    def test_audio_validation_uses_exact_integer_precision(self):
        self.assertEqual(_canonical({"sample_fmt":"s64"}), "pcm_s64le")
        self.assertEqual(_canonical({"sample_fmt":"dblp"}), "pcm_f64le")
        a=[dict(pts_time="0.500", nb_samples=100), dict(pts_time="0.600", nb_samples=100)]
        b=[dict(pts_time="2.500", nb_samples=200)]
        self.assertEqual(_asamples(a,{"sample_rate":"1000"},0,.002),
                         _asamples(b,{"sample_rate":"1000"},2,.002))

    def test_sparse_cue_timeline_holds_first_card_and_ignores_unknown(self):
        with tempfile.TemporaryDirectory() as path:
            folder=Path(path)
            blank=folder/"blank.png"
            cue=folder/"cue.png"
            pending=folder/"pending.png"
            data={"lines":[{"start":.75,"end":1.25},{"start":None,"end":None}]}
            text=_cue_images(data,[cue,pending],blank,folder,2).read_text(encoding="ascii")
            self.assertNotIn("blank.png",text)
            self.assertEqual(text.count("file 'cue.png'"),2)
            self.assertNotIn("pending.png",text)


@unittest.skipUnless(PIL and shutil.which("ffmpeg") and shutil.which("ffprobe"),"Requires Pillow + ffmpeg + ffprobe")
class ContinuousVideoTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(prefix="jp-video-unit-")
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)
        self.lesson=self.path/"original words.json"
        data=json.loads((ROOT/"fixtures/original-lesson.json").read_text(encoding="utf-8-sig"))
        for idx,(a,b) in enumerate(((.40,.85),(1.15,1.65))):
            data["lines"][idx].update(start=a,end=b,occurrenceId=f"L{idx+1:03d}")
        self.lesson.write_text(json.dumps(data,ensure_ascii=False),encoding="utf8")
        self.exe=shutil.which("ffmpeg")

    def gen(self,file,*args):
        subprocess.run([self.exe,"-nostdin","-v","error","-n",*args,str(file)],
                       check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=45)

    def test_untimed_line_not_laid_out_or_used_as_companion(self):
        import copy
        from unittest.mock import patch
        import video_cards

        data=json.loads(self.lesson.read_text(encoding="utf8"))
        unknown=copy.deepcopy(data["lines"][0])
        unknown["start"]=unknown["end"]=None
        unknown["tokens"][0]["grammar"]="too long " * 10000
        data["lines"].insert(1,unknown)
        new=copy.deepcopy(data["lines"][2]); new.update(occurrenceId="L003",start=1.80,end=1.94)
        data["lines"].append(new)
        # Untimed entries have no pixels and cannot enter the preview or current slot.
        # Keep original occurrence numbering even when a middle line is untimed.
        expected = {
            "auto": [(0, None), (None, None), (2, None), (3, None)],
            "stacked": [(0,2),(2,3),(3,None)],
        }
        for arrangement, wanted in expected.items():
            with self.subTest(arrangement=arrangement):
                with patch.object(video_cards, "_panel", wraps=video_cards._panel) as paint:
                    paths = video_cards.render_cards(data, self.path / arrangement,
                                                      width=1920, height=1080, arrangement=arrangement)
                self.assertEqual(len(paths), len(wanted))
                self.assertEqual([call.args[5] for call in paint.call_args_list], wanted)
                self.assertTrue(all(path.is_file() for path in paths))

    def test_wav_generates_complete_lossless_video_with_or_without_fallback(self):
        source=self.path/"Original # 日本語.wav"
        self.gen(source,"-f","lavfi","-i","sine=frequency=742:sample_rate=48000:duration=2.18","-c:a","pcm_s16le")
        before=source.read_bytes()
        checklist=write_checklist(self.path/'independent-evidence.json',source,ORIGINAL_FIXTURE_TEXTS,[(.40,.85),(1.15,1.65)])
        out=checked_api(self.lesson,source,self.path/"Study # 語彙.mp4",width=1280,height=720,lyric_checklist=checklist)
        self.assertEqual(out["decodedAudio"],"identical")
        self.assertEqual(out["samples"],[104640])
        self.assertLessEqual(out["outputDurationDeltaSeconds"],.0354)
        self.assertEqual(source.read_bytes(),before)
        self.assertTrue(Path(out["output"]).is_file())
        blocked=self.path/"already exists.mp4"
        blocked.write_bytes(b"no overwrite")
        with self.assertRaises(RenderError):
            render(self.lesson,source,blocked,lyric_checklist=checklist)
        self.assertEqual(blocked.read_bytes(),b"no overwrite")

    def test_video_keeps_every_original_frame_and_two_audio_tracks(self):
        source=self.path/"portrait # 変則.mp4"
        self.gen(source,"-f","lavfi","-i","testsrc2=s=120x240:r=12:d=2.5",
                 "-f","lavfi","-i","sine=frequency=430:sample_rate=48000:duration=2.7",
                 "-f","lavfi","-i","sine=frequency=900:sample_rate=48000:duration=2.6",
                 "-map","0:v","-map","1:a","-map","2:a","-c:v","libx264","-c:a","aac")
        before=source.read_bytes()
        checklist=write_checklist(self.path/'independent-evidence.json',source,ORIGINAL_FIXTURE_TEXTS,[(.40,.85),(1.15,1.65)])
        out=checked_api(self.lesson,source,self.path/"Video study.mp4",width=1920,height=1080,lyric_checklist=checklist)
        self.assertEqual(out["originalVideoFrames"],30)
        self.assertEqual(out["audioTracks"],2)
        self.assertEqual(out["audioMode"],"copy")
        self.assertEqual(out["decodedAudio"],"identical")
        self.assertEqual(out["outputDurationDeltaSeconds"],0)
        self.assertTrue(out["audioPacketPayloadsIdentical"])
        self.assertEqual(source.read_bytes(),before)


if __name__=="__main__":
    unittest.main()
