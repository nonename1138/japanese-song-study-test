"""Evidence-bound end-to-end review using a synthetic silent video; never contacts a provider."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from PIL import Image
from lyric_fixture import write_checklist, write_json
from render_video import render
from review_render import read_json, digest


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"Requires local FFmpeg and ffprobe")
class ReviewWorkflow(unittest.TestCase):
    def test_real_source_mask_locked_and_encoded_no_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            w=Path(td); src=w/"original.mp4"; lesson=w/"lesson.json"; checklist=w/"occ.json"
            # Visible white 'legacy subtitle' marker at bottom RIGHT; expected outside teaching rail.
            subprocess.run(["ffmpeg","-v","error","-nostdin","-f","lavfi","-i","color=c=0x404050:s=960x720:r=10:d=2",
                            "-f","lavfi","-i","anullsrc=r=16000:cl=mono:d=2","-vf",
                            "drawbox=x=810:y=660:w=100:h=20:c=white:t=fill",
                            "-threads:v","1","-c:v","libx264","-bf","0","-c:a","aac",str(src)],check=True)
            words=("東","南","東")
            spans=((.1,.4),(.7,1.0),(1.3,1.8))
            rows=[dict(occurrenceId=f"L{i+1:03d}",start=t[0],end=t[1],text=v,translation=v,
                       tokens=[dict(surface=v,kana="テスト",romaji="fixture",grammar="测试",meaning=v)])
                  for i,(t,v) in enumerate(zip(spans,words))]
            write_json(lesson,dict(title="original fixture",lines=rows))
            write_checklist(checklist,src,words,spans)
            args=dict(width=960,height=720,lyric_checklist=checklist,card_box=".02,.46,.78,.52",
                      card_arrangement="single",cover_lyrics=[".83,.90,.15,.07"])
            lock=w/"plan.json"; sample=w/"pairs"; review=sample/"review.json"; dest=w/"study.mp4"
            report=render(lesson,src,None,**args,preflight_only=True,save_layout_plan=lock,sample_dir=sample)
            images=report["sampleEvidence"]["rows"]
            self.assertTrue(any("repeated-occurrence-at" in r["reasons"] for r in images))
            self.assertTrue({6,7,8,12,13,14}.issubset({r["frame"] for r in images}))
            for i,r in enumerate(images):
                with Image.open(sample/r["sourceFile"]) as raw, Image.open(sample/r["previewFile"]) as composed:
                    self.assertGreater(min(raw.convert("RGB").getpixel((850,670))),220)
                    self.assertLess(max(composed.convert("RGB").getpixel((850,670))),10)
                    self.assertEqual((960,720),composed.size)
            with self.assertRaisesRegex(ValueError,"pending"): render(lesson,src,dest,**args,use_layout_plan=lock,review_file=review)
            rec=read_json(review); rec["decision"]="accept"
            rec["checks"].update(songAndRepeatedSections="Three fixture IDs, first/last repeated.",cardAndSourcePlacement="Right marker outside left teaching rail.",
                                 burnedSubtitles="White test marker at 850,670 covered in actual composites.",
                                 cueTransitions="Adjacent frames bracket intended synthetic changes at 0.7 and 1.3 seconds.")
            boilerplate=dict(rec,checks={k:"Looks good" for k in rec["checks"]})
            write_json(review,boilerplate)
            with self.assertRaisesRegex(ValueError,"generic approval"):
                render(lesson,src,dest,**args,use_layout_plan=lock,review_file=review)
            write_json(review,rec)
            moved=dict(args); moved["cover_lyrics"]=[]
            with self.assertRaisesRegex(ValueError,"changed"): render(lesson,src,dest,**moved,use_layout_plan=lock,review_file=review)
            with self.assertRaisesRegex(ValueError,"pane"): render(lesson,src,dest,**args,mv_layout="pane",use_layout_plan=lock,review_file=review)
            fn=sample/images[0]["previewFile"]; original=fn.read_bytes(); fn.write_bytes(original+b"x")
            with self.assertRaisesRegex(ValueError,"changed"): render(lesson,src,dest,**args,use_layout_plan=lock,review_file=review)
            self.assertFalse(dest.exists()); fn.write_bytes(original)
            completed=render(lesson,src,dest,**args,use_layout_plan=lock,review_file=review)
            self.assertEqual(completed["sampleAudit"]["decodedSampleFramesCompared"],len(images))
            before=digest(dest)
            with self.assertRaises(ValueError): render(lesson,src,dest,**args,use_layout_plan=lock,review_file=review)
            self.assertEqual(before,digest(dest)); self.assertTrue(Path(str(dest)+".receipt.json").is_file())
            # Reduced-source composition is a *different*, deliberate choice with its own verified lock.
            user_choice="For this synthetic fixture only, show the original in a separate reduced panel."
            other=dict(args); other.pop("card_box")
            pane_lock=w/"pane.json"; pairs=w/"pane-pairs"
            preview=render(lesson,src,None,**other,mv_layout="pane",layout_exception=user_choice,
                           preflight_only=True,save_layout_plan=pane_lock,sample_dir=pairs)
            self.assertTrue(preview["userRequestedPane"])
            pane_review=read_json(pairs/"review.json"); pane_review.update(decision="accept", checks=rec["checks"])
            write_json(pairs/"review.json",pane_review)
            with self.assertRaisesRegex(ValueError,"changed"):
                render(lesson,src,w/"pane-final.mp4",**other,mv_layout="pane",layout_exception="another explicit request",
                       use_layout_plan=pane_lock,review_file=pairs/"review.json")
            result=render(lesson,src,w/"pane-final.mp4",**other,mv_layout="pane",layout_exception=user_choice,
                          use_layout_plan=pane_lock,review_file=pairs/"review.json")
            self.assertEqual(result["visualMode"],"pane")
