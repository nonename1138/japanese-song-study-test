"""Whole-song layout: use measured teaching cards; freeze a single layout before encoding.

All words and audio used here are synthetic diagnostic material. No copyrighted
song, external model, media download or user profile is needed.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import video_cards
from PIL import Image
from workflow_fixture import accept_fixture_samples
from lyric_fixture import write_checklist

VIEW = dict(width=1280, height=720, transparent=True, overlay_box=(.03,.50,.94,.48))


def lesson(pattern):
    lines = []
    for i, shape in enumerate(pattern):
        pieces = ["a"] if shape == "S" else ["meadow", "seeds", "glisten", "under", "silver", "rain"]
        tokens = [dict(surface=p, kana=p, romaji=p, meaning=p,
                       grammar="noun" if shape == "S" else "descriptive", kind="noun")
                  for p in pieces]
        lines.append(dict(text=" ".join(pieces), translation=" ".join(pieces), tokens=tokens,
                          start=round(i*.30+.025, 3), end=round(i*.30+.23,3),
                          occurrenceId=f"L{i+1:03d}"))
    return dict(title="Original layout QA", lines=lines)


def plan(data, **options):
    return video_cards.plan_cards(data, **{**VIEW, **options})


def occupied_y_bands(im):
    """Count non-empty rows joined into bands, independent of cell aesthetics."""
    alpha = im.getchannel("A")
    rows = [alpha.crop((0,y,alpha.width,y+1)).getbbox() is not None for y in range(alpha.height)]
    return sum(value and (not i or not rows[i-1]) for i,value in enumerate(rows))


class GlobalPreflight(unittest.TestCase):
    def test_distributed_auto_selects_vertical_pair(self):
        p = plan(lesson("SL"*16)).report
        self.assertEqual(p["selectedMode"], "stacked")
        self.assertEqual(p["requestedMode"], "auto")
        self.assertTrue(p["reason"])
        self.assertTrue(p["metrics"])
        self.assertEqual(len(p["measurements"]),32)
        short,long=p["measurements"][:2]
        self.assertGreater(long["width"],short["width"]*1.6)

    def test_dense_local_chorus_in_middle_stays_single(self):
        # Fifteen adjacent switches, almost all within the same third.
        p = plan(lesson("S"*16+"SL"*8+"S"*16)).report
        self.assertEqual(p["selectedMode"],"single")

    def test_equal_transition_count_different_distribution(self):
        # Same 60-card sample, 12 long cards and 24 real switches in each.
        # Only the locations differ. A raw count or global mean cannot
        # answer this question.
        spread="SSLSS"*12
        cluster="S"*18+"SL"*12+"S"*18
        count=lambda seq:sum(a!=b for a,b in zip(seq,seq[1:]))
        self.assertEqual((len(spread),spread.count("L"),count(spread)),
                         (len(cluster),cluster.count("L"),count(cluster)))
        self.assertEqual(plan(lesson(spread)).report["selectedMode"],"stacked")
        self.assertEqual(plan(lesson(cluster)).report["selectedMode"],"single")

    def test_cadence_is_not_equivalent_to_variance(self):
        for pattern in ("S"*9+"L"+"S"*10, "S"*13+"L"*13, "L"*15,"S"):
            with self.subTest(pattern=pattern):
                self.assertEqual(plan(lesson(pattern)).report["selectedMode"],"single")

    def test_rendered_geometry_changes_without_lyric_char_count_change(self):
        # Identical surface text on every occurrence. Alternate small and
        # wide/unwrapped translations rather than changing the Japanese lyric.
        data = lesson("S"*32)
        for row in data["lines"][1::2]:
            row["translation"] = "Measured glyphs in the actual teaching translation take much more room"
        report=plan(data).report
        self.assertEqual(report["selectedMode"],"stacked")
        sw,lw=[m["width"] for m in report["measurements"][:2]]
        self.assertGreater(lw,sw*2)

    def test_prepared_decision_controls_actual_generated_plates(self):
        for pattern,manual,expected in [
            ("SL"*8, "auto", "stacked"), ("S"*5+"SLSL"+"S"*5,"auto","single"),
            ("SL"*6, "single","single"), ("S"*8,"stacked","stacked")]:
            with self.subTest(pattern=pattern, manual=manual):
                data = lesson(pattern)
                p = plan(data,arrangement=manual)
                self.assertEqual(p.report["selectedMode"],expected)
                with tempfile.TemporaryDirectory(prefix="jp-freeze-") as tmp:
                    paths=video_cards.render_cards(data,Path(tmp),arrangement=manual,prepared=p,**VIEW)
                    # The initial stacked pair is one image; a second plate
                    # for the same contents would create a cosmetic flash.
                    count=len(pattern)
                    self.assertEqual(len(paths),count)
                    if expected=="stacked":
                        self.assertEqual(p.report["cardTiming"]["contentStates"],count)
                    for i,path in enumerate(paths):
                        with Image.open(path) as image:
                            self.assertEqual(occupied_y_bands(image), 1 if expected=="single" or i==len(paths)-1 else 2,
                                             (i,pattern,manual))
                            bbox=image.getchannel("A").getbbox()
                            self.assertGreaterEqual(bbox[1],round(.5*image.height)-1)

    def test_global_pair_that_wont_fit_stops_in_preflight_not_mid_song(self):
        # This inspected lane has enough height for one table, not two.
        box=(.03,.67,.94,.24)
        self.assertEqual(plan(lesson("S"*12),overlay_box=box).report["selectedMode"],"single")
        with self.assertRaises(video_cards.CardError):
            plan(lesson("SL"*12),overlay_box=box)

    def test_canvas_settings_are_part_of_plan_identity(self):
        data=lesson("SL"*8)
        a=plan(data).report
        b=plan(data,width=1920,height=1080).report
        self.assertNotEqual(a["planId"],b["planId"])
        self.assertNotEqual(a["measurements"][0]["width"],b["measurements"][0]["width"])
        self.assertEqual(a["planId"],plan(data).report["planId"])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"requires FFmpeg")
class PreflightCLI(unittest.TestCase):
    def test_decide_before_encode_reload_then_refuse_stale_plan(self):
        env=dict(os.environ,PYTHONUTF8="1",PYTHONDONTWRITEBYTECODE="1")
        def trace(args,check=True):
            r=subprocess.run([str(a) for a in args],capture_output=True,timeout=120,env=env)
            if check:
                self.assertEqual(r.returncode,0,r.stderr.decode("utf8","replace")[-1000:])
            return r
        with tempfile.TemporaryDirectory(prefix="jp-whole-song-") as temp:
            wd=Path(temp)
            song=lesson("SL"*6)
            source, data, evidence = wd/"tone.m4a", wd/"lesson.json", wd/"ref.json"
            dst, lock, poster=wd/"result.mp4",wd/"plan.json",wd/"poster.png"
            ff=[shutil.which("ffmpeg"),"-v","error","-nostdin"]
            trace([*ff,"-f","lavfi","-i","sine=frequency=451:duration=3.7:sample_rate=44100","-c:a","aac",source])
            Image.new("RGB",(1280,720),(22,37,58)).save(poster)
            data.write_text(json.dumps(song),encoding="utf8")
            # Ground truth is generated from the independent fixture pattern.
            texts=("a","meadow seeds glisten under silver rain")*6
            write_checklist(evidence,source,texts,[(round(i*.30+.025,3), round(i*.30+.23,3)) for i in range(12)])
            cli=[sys.executable,"-B",SCRIPTS/"render_video.py", data,source,
                 "--lyric-checklist",evidence,"--width","1280","--height","720",
                 "--background-image",poster,"--card-box",".03,.50,.94,.48"]
            # Omitting an explicit rail must also work on a supplied poster
            # through the real CLI, and select an actual in-canvas lower lane.
            autoposter=json.loads(trace([*cli[:-2],"--preflight-only"]).stdout)["layoutPlan"]
            self.assertEqual(autoposter["selectedMode"],"stacked")
            bx,by,bw,bh=autoposter["cardBox"]
            # Featureless poster: prefer lower-left, with room above the midpoint.
            self.assertTrue(0 <= bx < .10 and bx+bw <= 1)
            self.assertTrue(0 < by < .5 < .90 <= by+bh <= 1)
            samples = wd/"synthetic-samples"
            raw=trace([*cli,"--preflight-only","--save-layout-plan",lock,"--sample-dir",samples]).stdout
            pre=json.loads(raw)["layoutPlan"]
            self.assertEqual(pre["selectedMode"],"stacked")
            self.assertFalse(any(wd.glob("*.mp4")))
            review = accept_fixture_samples(samples)
            done=json.loads(trace([*cli,"--use-layout-plan",lock,"--review-file",review,"--output",dst]).stdout)
            self.assertEqual(done["layoutPlan"],pre)
            self.assertEqual(done["cardArrangement"],"stacked")
            pcm=lambda f:trace([*ff,"-i",f,"-map","0:a:0","-f","s16le","-c:a","pcm_s16le","pipe:1"]).stdout
            self.assertEqual(pcm(source),pcm(Path(done["output"])))
            # Timing and lyric text remain the same; changing a teaching
            # cell invalidates preflight even if the chosen mode coincides.
            song["lines"][0]["tokens"][0]["grammar"]="another meaningful grammar annotation"
            data.write_text(json.dumps(song),encoding="utf8")
            bad=wd/"must-not-render.mp4"
            self.assertNotEqual(trace([*cli,"--use-layout-plan",lock,"--review-file",review,"--output",bad],check=False).returncode,0)
            self.assertFalse(bad.exists())


if __name__=="__main__":
    unittest.main()

