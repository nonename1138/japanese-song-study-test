"""Independent poster/MV compositing checks with local original diagnostics only."""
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
from lyric_fixture import write_checklist, write_json

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(os.getenv("JAPANESE_STUDY_QA_SCRIPTS", ROOT/"scripts"))
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
try:
    from PIL import Image, ImageChops, ImageDraw, ImageStat
except ImportError:
    Image = None

SIZE = (1280,720)
REF = ("窓を開けよう。","角を曲がろう。")
CARD_BOX = "0.08,0.48,0.84,0.45"
MASK = "0.40,0.05,0.40,0.20"


@unittest.skipUnless(FFMPEG and FFPROBE and Image, "requires FFmpeg / Pillow")
class PosterAndNativeMV(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory(prefix="jp-poster-mv-")
        self.addCleanup(t.cleanup)
        self.d=Path(t.name)
        self.out=self.d/"study.mp4"
        lines=[]
        for i,(text,kana,cn,start,end) in enumerate((
            ("窓を開けよう","まどをあけよう","打开窗吧",.30,.81),
            ("角を曲がろう","かどをまがろう","拐过街角吧",1.60,2.19),
        ),1):
            lines.append(dict(text=text,translation=cn,start=start,end=end,occurrenceId=f"L{i:03d}",
                tokens=[dict(surface=text,kana=kana,romaji="test fixture",meaning=cn,grammar="日语原创测试句")]))
        self.lesson=write_json(self.d/"lesson.json",dict(title="原创视觉回归",lines=lines))

    def command(self, args, expected=0):
        p=subprocess.run(list(map(str,args)), capture_output=True, timeout=80,
                         env=dict(os.environ, PYTHONUTF8="1"))
        self.assertEqual(p.returncode,expected,p.stderr[-3300:].decode("utf8","replace"))
        return p

    def ff(self,*args):
        return self.command([FFMPEG,"-v","error","-nostdin",*args]).stdout

    def probe(self,file,*args):
        return json.loads(self.command([FFPROBE,"-v","error",*args,"-of","json",file]).stdout)

    def make_audio(self):
        media=self.d/"music only.m4a"
        self.ff("-f","lavfi","-i","sine=f=683:r=48000:d=3","-c:a","aac",media)
        return media

    def make_mv(self):
        sub=self.d/"additional lyrics.srt"
        sub.write_text("1\n00:00:00,040 --> 00:00:02,900\nA distinct soft-subtitle marker.\n",
                       encoding="utf8")
        source=self.d/"source MV.mp4"
        # Irregular frame presentation + moving multicolor scenery. The
        # authored white strip represents old burned captions as raw pixels.
        # White and gold stripes deliberately overlap only the cover test zone.
        self.ff("-f","lavfi","-i","testsrc2=s=320x240:r=25:d=3",
                "-f","lavfi","-i","sine=f=568:r=48000:d=3","-i",sub,
                "-vf","select='not(eq(mod(n,4),1))',drawbox=x=144:y=16:w=96:h=32:c=white:t=fill,"
                      "drawbox=x=148:y=20:w=20:h=20:c=yellow:t=fill,"
                      "drawbox=x=8:y=14:w=50:h=36:c=magenta:t=fill",
                "-map","0:v:0","-map","1:a:0","-map","2:s:0","-c:v","libx264",
                "-crf","12","-bf","0","-fps_mode:v","passthrough","-c:a","aac","-c:s","mov_text",source)
        return source

    def render(self, source, *args, expected=0, strict=True):
        extra=[]
        if strict:
            proof=write_checklist(self.d/"independent-checklist.json",source,REF,[(.30,.81),(1.60,2.19)])
            extra=["--lyric-checklist",proof]
        p=checked_cli([sys.executable,"-B",SCRIPTS/"render_video.py",self.lesson,source,
                        "--width",SIZE[0],"--height",SIZE[1],"--output",self.out,*extra,*args])
        self.assertEqual(p.returncode,expected,p.stderr.decode("utf8","replace"))
        if expected:
            self.assertFalse(list(self.d.glob("study.*")),p.stderr)
            self.assertFalse(list(self.d.glob(".jp-lesson-*")),p.stderr)
            self.assertNotIn(b"Traceback",p.stderr)
            return p.stderr.decode("utf8","replace")
        r=json.loads(p.stdout)
        self.assertEqual(r["lyricCoverage"],"complete-against-checklist")
        self.assertEqual(r["untimedLinesNotDisplayed"],0)
        self.assertEqual(r["unreviewedLinesNotDisplayed"],0)
        return Path(r["output"]),r

    def image(self,file,size,index):
        pixels=self.ff("-i",file,"-map","0:v:0","-vf",f"select='eq(n,{index})',format=rgb24",
                       "-frames:v","1","-threads:v","1","-f","rawvideo","pipe:1")
        return Image.frombytes("RGB",size,pixels)

    def timestamps(self,file):
        d=self.probe(file,"-select_streams","v:0","-show_frames","-show_entries",
            "frame=best_effort_timestamp_time")
        return [float(f["best_effort_timestamp_time"]) for f in d["frames"]]

    def fingerprint(self,file):
        decoded=self.ff("-i",file,"-map","0:a:0","-c:a","pcm_f32le","-f","f32le","pipe:1")
        data=self.probe(file,"-select_streams","a:0","-show_packets","-show_data_hash","sha256",
                        "-show_entries","packet=data_hash,pts_time,dts_time,duration_time")
        return decoded,data["packets"]

    def test_audio_uses_aspect_fit_poster_behind_cards_and_preserves_sound(self):
        media=self.make_audio()
        poster=self.d/"cover image.png"
        img=Image.new("RGB",(600,600),(198,33,130))
        ImageDraw.Draw(img).rectangle((0,0,599,80),fill=(33,208,86))
        img.save(poster)
        audio0=hashlib.sha256(media.read_bytes()).digest()
        poster0=hashlib.sha256(poster.read_bytes()).digest()
        out,result=self.render(media,"--background-image",poster,"--card-box",CARD_BOX)
        self.assertEqual(result["visualMode"],"poster")
        for n in (0,37,87):
            frame=self.image(out,SIZE,n)
            # A square full-fit poster has ~280 px pillars in 16:9 output.
            # The green upper strip and a blank side near the top prove the
            # poster is visible, not an opaque teaching-panel replacement or crop.
            r,g,b=frame.getpixel((1024//2,10))
            self.assertGreater(g-max(r,b),30,frame.getpixel((512,10)))
            self.assertLess(max(frame.getpixel((20,10))),110)
        self.assertEqual(self.fingerprint(media),self.fingerprint(out))
        self.assertEqual(hashlib.sha256(media.read_bytes()).digest(),audio0)
        self.assertEqual(hashlib.sha256(poster.read_bytes()).digest(),poster0)

    def test_native_vfr_keeps_frame_order_and_masks_only_baked_subtitle_box(self):
        media=self.make_mv()
        before=hashlib.sha256(media.read_bytes()).digest()
        audio=self.fingerprint(media)
        timestamps=self.timestamps(media)
        self.assertGreater(len({round(b-a,3) for a,b in zip(timestamps,timestamps[1:])}),1)
        src_sub=self.probe(media,"-select_streams","s","-show_streams")["streams"]
        self.assertEqual(len(src_sub),1)
        output,r=self.render(media,"--mv-layout","overlay","--card-box",CARD_BOX,
                             "--cover-lyrics",MASK,"--cover-color","#152336")
        self.assertEqual(r["visualMode"],"overlay")
        self.assertEqual(r['subtitleTracksOmitted'],1)
        self.assertEqual(r['burnedLyricMasks'],1)
        self.assertFalse(self.probe(output,"-select_streams","s","-show_streams").get("streams"))
        after=self.timestamps(output)
        self.assertEqual(len(after),len(timestamps))
        self.assertEqual(r["originalVideoFrames"],len(timestamps))
        self.assertLessEqual(max(abs(a-b) for a,b in zip(timestamps,after)),.0015)
        self.assertEqual(audio,self.fingerprint(output))
        self.assertEqual(hashlib.sha256(media.read_bytes()).digest(),before)
        for i in (0,11,36,55):
            native=self.image(media,(320,240),i)
            frame=self.image(output,SIZE,i)
            # Source aspect fit geometry: 960×720 with x=160 pillar.
            # This sample stays inside the baked white strip, far from card UI.
            self.assertGreater(min(native.getpixel((224,30))),218)
            shade=frame.getpixel((160+3*224,3*30))
            self.assertTrue(all(abs(x-y)<16 for x,y in zip(shade,(0x15,0x23,0x36))),shade)
            # A conspicuous magenta source position proves that same frame and
            # nearby picture are still there, outside the targeted cover.
            xp=160+3*20
            color=frame.getpixel((xp,3*25))
            self.assertTrue(color[0]>180 and color[2]>180 and color[1]<65,color)
            # An independent patch in the moving background passes through
            # with only normal resize/recode error (no pane shift/crop/matte).
            move=(66,72,111,106)
            at_out=(160+3*move[0],3*move[1],160+3*move[2],3*move[3])
            ref=native.crop(move)
            actual=frame.crop(at_out).resize(ref.size,Image.Resampling.LANCZOS)
            avg=sum(ImageStat.Stat(ImageChops.difference(ref,actual)).mean)/3
            self.assertLess(avg,10.0,(i,avg))

    def test_side_by_side_keeps_two_cards_inside_a_shallow_lower_strip(self):
        media=self.make_audio()
        poster=self.d/"portrait poster.png"
        Image.new("RGB",(600,600),(53,114,80)).save(poster)
        # The arrangement must work at height 202 (too short to stack two
        # full cards), leave the upper screen untouched, and remain held.
        out,result=self.render(media,"--background-image",poster,"--card-box",
                               "0.04,0.70,0.92,0.28","--card-arrangement","side-by-side")
        self.assertEqual(result["cardArrangement"],"side-by-side")
        for n in (0,31,88):
            frame=self.image(out,SIZE,n)
            for region in ((66,512,610,704),(668,512,1210,704)):
                roi=frame.crop(region).convert("L")
                self.assertGreater(sum(roi.histogram()[199:])/(roi.width*roi.height),.19,
                                   (n,region))
            self.assertLess(max(frame.getpixel((640,410))),145)
        self.assertEqual(self.fingerprint(media),self.fingerprint(out))


    def test_out_of_bounds_baked_cover_fails_without_export(self):
        media=self.make_mv()
        err=self.render(media,"--cover-lyrics","0.90,0.80,0.40,0.35",expected=2)
        self.assertTrue(err.strip())

    def test_assets_cannot_bypass_full_lyrics_gate(self):
        media=self.make_audio()
        cover=self.d/"cover.png"
        Image.new("RGB",(128,128),"red").save(cover)
        explain=self.render(media,"--background-image",cover,strict=False,expected=2)
        self.assertIn("--lyric-checklist",explain)


if __name__ == "__main__":
    unittest.main()
