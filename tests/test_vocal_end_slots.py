"""Independent next-first-sung-word and overlap regressions. All media and words are synthetic."""
import json
import shutil
import sys
import tempfile
import unittest
from fractions import Fraction
from struct import unpack_from
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import video_cards
from workflow_fixture import checked_cli
from lyric_fixture import write_checklist
from test_persistent_cards import call


def fixture():
    rows = []
    for i, (words, a, b) in enumerate((
        ("dawn", .12, .91),
        ("sea", 1.01, 1.73),
        ("silver petals drift", 1.82, 2.18),
        ("quiet hills open wide", 2.27, 2.76),
    ), 1):
        rows.append(dict(occurrenceId=f"L{i:03d}", text=words, translation=words,
                         start=a, end=b, tokens=[
                             dict(surface=w, kana=w, romaji=w, meaning=w, grammar="noun")
                             for w in words.split()]))
    return dict(title="Original control fixture", lines=rows)


def events(lines):
    return list(video_cards.stacked_events(lines, [True] * len(lines)))


CERTIFIED = "sustained-vocal-release"


def reviewed(rows):
    for row in rows:
        row["firstWordStart"] = row["start"]
    return rows


class SlotEdges(unittest.TestCase):
    def test_roll_promotes_bottom_and_previews_next_at_first_sung_word(self):
        rows=reviewed(fixture()["lines"])
        rows[1]["firstWordStart"]=1.03340
        rows[2]["firstWordStart"]=1.85009
        rows[0]["vocalEnd"]=.52041  # legacy word end is not a release
        rows[1]["vocalEnd"]=2.01
        self.assertEqual(events(rows),[(0,(0,1)),(1034,(1,2)),(1851,(2,3)),(2270,(3,None))])

    def test_certified_overlap_holds_both_cards_without_animation(self):
        rows=reviewed(fixture()["lines"])
        rows[0].update(vocalEnd=1.13015,vocalEndKind=CERTIFIED)
        rows[1].update(vocalEnd=1.70,vocalEndKind=CERTIFIED)
        self.assertEqual(events(rows),[(0,(0,1)),(1131,(1,2)),(1820,(2,3)),(2270,(3,None))])

    def test_missing_source_evidence_is_never_reported_as_reviewed(self):
        rows=fixture()["lines"]
        rows[0].update(vocalEnd=.52041,vocalEndKind=CERTIFIED)
        rows[2]["reviewedCueStart"]=1.83
        stats={}
        result=video_cards.stacked_events(rows,[True]*4,stats=stats)
        self.assertEqual(result,[(0,(0,1)),(1010,(1,2)),(1830,(2,3)),(2270,(3,None))])
        self.assertEqual(stats["previewOnlyCards"],[2,4])
        self.assertEqual(stats["timingAssurance"],"layout-preview-only")
        self.assertEqual(stats["reviewedCueFallbacks"],1)
        self.assertEqual(stats["nextFirstWordSwitches"],0)

    def test_first_line_prefilled_and_final_alone_held_to_eof(self):
        rows=reviewed(fixture()["lines"])
        self.assertEqual(events([]),[])
        self.assertEqual(events(rows[:1]),[(0,(0,None))])
        self.assertEqual(events(rows[:2]),[(0,(0,1)),(1010,(1,None))])

    def test_two_promotions_on_one_picture_never_silently_skip(self):
        rows=reviewed(fixture()["lines"])
        with self.assertRaisesRegex(ValueError,"presentation frame"):
            video_cards.stacked_events(rows,[True]*4,clock=lambda _:12345)

    def test_same_occurrence_fragments_individually_promote_and_untimed_rows_skip(self):
        rows=reviewed(fixture()["lines"])
        rows[1]["occurrenceId"]=rows[0]["occurrenceId"]
        self.assertEqual(events(rows),[(0,(0,1)),(1010,(1,2)),(1820,(2,3)),(2270,(3,None))])
        self.assertEqual(video_cards.stacked_events(rows,[True,False,True,True]),
                         [(0,(0,2)),(1820,(2,3)),(2270,(3,None))])

    def test_cannot_silently_skip_a_line_when_two_changes_in_one_lane_share_a_frame(self):
        from copy import deepcopy
        rows=reviewed(fixture()["lines"])
        fifth=deepcopy(rows[-1]); fifth.update(occurrenceId="L005",start=2.92,end=3.01,firstWordStart=2.94)
        with self.assertRaises(ValueError):
            video_cards.stacked_events(rows+[fifth],[True]*5,clock=lambda t:1)

    def test_unresolved_overlap_blocks_stacked_but_not_single(self):
        doc=fixture()
        reviewed(doc["lines"])
        doc["lines"][0]["vocalOverlap"]="unresolved"
        with self.assertRaises(ValueError):
            video_cards.plan_cards(doc,width=1280,height=720,arrangement="stacked")
        self.assertEqual(video_cards.plan_cards(doc,width=1280,height=720,arrangement="single")
                         .report["selectedMode"],"single")

    def test_verified_release_after_same_slot_successor_is_rejected(self):
        rows=reviewed(fixture()["lines"])
        rows[0].update(vocalEnd=rows[2]["start"]+.012,vocalEndKind=CERTIFIED)
        with self.assertRaises(ValueError):
            events(rows)

    def test_overlap_in_external_lesson_cannot_cut_an_active_line(self):
        from build_lesson import validate
        doc=fixture()
        doc["lines"][0]["end"]=1.98
        with self.assertRaises(ValueError):
            validate(doc)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"requires FFmpeg")
class FirstWordCLI(unittest.TestCase):
    def test_unbound_legacy_display_cues_can_be_preflighted_but_not_exported(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp); media=d/"test.m4a"; lesson=d/"lesson.json"; out=d/"export.mp4"
            call([shutil.which("ffmpeg"),"-v","error","-f","lavfi","-i","sine=frequency=430:duration=3",
                  "-c:a","aac",media])
            doc=fixture()
            for row in doc["lines"]: row["reviewedCueStart"]=row["start"]  # not evidence
            lesson.write_text(json.dumps(doc),encoding="utf8")
            ref=write_checklist(d/"source.json",media,[r["text"] for r in doc["lines"]])
            cli=[sys.executable,"-B",SCRIPTS/"render_video.py",lesson,media,"--lyric-checklist",ref,
                 "--card-arrangement","stacked","--width","1280","--height","720"]
            pre=json.loads(call([*cli,"--preflight-only"]))
            self.assertEqual(pre["layoutPlan"]["cardTiming"]["previewOnlyCards"],[2,3,4])
            blocked=subprocess.run([str(x) for x in [*cli,"--output",out]],
                                   capture_output=True,timeout=45)
            self.assertNotEqual(blocked.returncode,0)
            self.assertIn(b"recording-bound",blocked.stderr.lower())
            self.assertFalse(out.exists())

    def test_all_vfr_frames_respect_first_word_and_certified_vocal_overlap(self):
        self.verify_encoded("mv")

    def test_poster_first_eligible_cfr_frame_exact_and_fractional(self):
        self.verify_encoded("poster")

    def verify_encoded(self,kind):
        from PIL import Image
        rate=48000
        poster=(kind=="poster")
        # Distinct channels let the test independently locate both vocal lines
        # during overlap. Each has audible samples right from the onset.
        starts=(5760,25941,67200,108960) if poster else (5760,49941,90240,108960)
        ends=(23666,63631,102240,130080) if poster else (47837,92181,102240,130080)
        edges=(starts[1],starts[2] if poster else ends[1],starts[3])
        windows=lambda indexes: "+".join(f"between(n,{starts[i]},{ends[i]-1})" for i in indexes)
        chan=lambda indexes,hz: f"(0.10+0.07*sin(2*PI*{hz}*t))*({windows(indexes)})"
        tone=f"aevalsrc=exprs='{chan((0,2),611)}|{chan((1,3),397)}':s=48000:d=3.12"
        with tempfile.TemporaryDirectory(prefix="jps-firstword-") as td:
            d=Path(td)
            media=d/("source.m4a" if poster else "source.mp4")
            out=d/"output.mp4"
            ff=[shutil.which("ffmpeg"),"-v","error","-nostdin"]
            if poster:
                call([*ff,"-f","lavfi","-i",tone,"-c:a","alac",media])
                background=d/"poster.png"
                Image.new("RGB",(1280,720),(14,26,38)).save(background)
                extra=["--background-image",background]
            else:
                # PTS 1.040,1.0405 and 1.920,1.9205 straddle the two
                # boundaries by less than 1ms. Dropped frames make VFR real.
                call([*ff,"-f","lavfi","-i","color=black:s=1280x720:r=25:d=3.12",
                      "-f","lavfi","-i",tone,"-vf",
                      "settb=1/90000,setpts='if(eq(N,27),93645,if(eq(N,49),172845,PTS))',"
                      "select='not(eq(mod(n,5),4)*not(eq(n,49)))'","-fps_mode:v","passthrough",
                      "-enc_time_base:v","1:90000","-video_track_timescale","90000",
                      "-map","0:v:0","-map","1:a:0","-c:v","libx264","-bf","0","-c:a","alac",media])
                extra=[]
            doc=fixture()
            for i,row in enumerate(doc["lines"]):
                # Generic checked cue can precede the real first word: never
                # use it to approximate a separately verified pronunciation.
                row["start"]=starts[i]/rate-.010
                row["end"]=min(ends[i]/rate,starts[i+1]/rate-.032) if i+1<len(starts) else ends[i]/rate
                row.update(firstWordStart=row["start"],vocalEnd=row["end"],
                           vocalEndKind=CERTIFIED,vocalOverlap="unresolved")
            lesson=d/"lesson.json"
            lesson.write_text(json.dumps(doc),encoding="utf8")
            check=write_checklist(d/"independent.json",media,[r["text"] for r in doc["lines"]])
            data=json.loads(check.read_text(encoding="utf8"))
            for i,(row,occ) in enumerate(zip(doc["lines"],data["occurrences"])):
                occ.update(verifiedStart=row["start"],verifiedEnd=row["end"],firstWordStart=starts[i]/rate,
                           firstWordEvidence="Measured channel entry at exact original recording sample")
            # A machine-recognised lexical endpoint cuts the (audible) first
            # phrase in half. It must never drive card removal.
            data["occurrences"][0].update(vocalEnd=.29,vocalEndEvidence="Legacy recognized word endpoint")
            if not poster:
                data["occurrences"][1].update(vocalEnd=ends[1]/rate,vocalEndKind=CERTIFIED,
                              vocalEndEvidence="Isolated right-channel voice continues past next entrance")
            check.write_text(json.dumps(data),encoding="utf8")
            rendered=checked_cli([sys.executable,"-B",SCRIPTS/"render_video.py",lesson,media,
                    "--output",out,"--width","1280","--height","720","--card-arrangement","stacked",
                    "--card-box",".03,.03,.90,.90","--lyric-checklist",check,*extra])
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            report = json.loads(rendered.stdout)
            self.assertEqual(report["audioMode"],"copy")
            timing=report["layoutPlan"]["cardTiming"]
            self.assertEqual(timing["nextFirstWordSwitches"],3)
            self.assertEqual(timing["verifiedOverlapHolds"],0 if poster else 1)
            self.assertEqual(timing["previewCueFallbacks"],0)
            pcm=lambda p:call([*ff,"-i",p,"-map","0:a:0","-c:a","pcm_f32le","-f","f32le","pipe:1"])
            wave=pcm(media)
            self.assertEqual(wave,pcm(out))
            # Prove the source really contains sustained vocals, onsets, and
            # (VFR only) a singing overlap, not just matching JSON labels.
            v=lambda n,ch:unpack_from("<f",wave,8*n+4*ch)[0]
            self.assertGreater(v(int(.35*rate),0),.02)
            for i in range(4):
                channel=i%2
                self.assertEqual(v(starts[i]-1,channel),0)
                self.assertGreater(v(starts[i],channel),.02)
                self.assertGreater(v(ends[i]-1,channel),.02)
                self.assertEqual(v(ends[i],channel),0)
            if not poster:
                self.assertTrue(all(v(starts[2],ch)>.02 for ch in (0,1)))
            def pts(path):
                info=json.loads(call([shutil.which("ffprobe"),"-v","error","-select_streams","v:0",
                            "-show_frames","-show_streams","-show_entries",
                            "frame=best_effort_timestamp:stream=time_base","-of","json",path]))
                clock=Fraction(info["streams"][0]["time_base"])
                return [int(f["best_effort_timestamp"])*clock for f in info["frames"]]
            times=pts(out)
            if poster:
                self.assertEqual(times,[Fraction(i,30) for i in range(94)])
            else:
                self.assertEqual(times,pts(media))
                self.assertGreater(len(set(b-a for a,b in zip(times,times[1:]))),1)
                for s in ("1.04","1.0405","1.92","1.9205"):
                    self.assertIn(Fraction(s),times)
            first_indices=[next(i for i,t in enumerate(times) if t>=Fraction(bound,rate)) for bound in edges]
            if poster:
                self.assertEqual(first_indices,[17,42,69])
            else:
                self.assertEqual([times[i] for i in first_indices[:2]],[Fraction("1.0405"),Fraction("1.9205")])
            w,h=320,180
            gray=call([*ff,"-i",out,"-map","0:v:0","-vf",f"scale={w}:{h}:flags=area,format=gray",
                       "-fps_mode","passthrough","-f","rawvideo","pipe:1"])
            self.assertEqual(len(gray),len(times)*w*h)
            gap=lambda a,b:sum(abs(x-y) for x,y in zip(a,b))/len(a)
            # Check both slots on every decoded master frame against stable
            # references from each state (not a comparison tolerant of skipping one).
            bounds=[0,*first_indices,len(times)]
            for y0,y1 in ((0,84),(96,180)):
                frames=[gray[i*w*h+y0*w:i*w*h+y1*w] for i in range(len(times))]
                refs=[frames[(lo+hi)//2] for lo,hi in zip(bounds,bounds[1:])]
                separations=[gap(x,y) for i,x in enumerate(refs) for y in refs[i+1:]]
                self.assertGreater(min(separations),.25)
                for j,(lo,hi) in enumerate(zip(bounds,bounds[1:])):
                    for n in range(lo,hi):
                        distances=[gap(frames[n],ref) for ref in refs]
                        self.assertEqual(distances.index(min(distances)),j,(kind,y0,j,n,times[n]))
                        self.assertLess(distances[j],.33*min(separations)+.05)

class ReleaseEvidence(unittest.TestCase):
    def test_only_media_bound_checklist_can_mark_final_fragment(self):
        from lyric_coverage import check_lyric_coverage
        from video_cards import teachable
        doc = fixture()
        rows = doc["lines"]
        rows[2]["occurrenceId"] = rows[1]["occurrenceId"]
        for line in rows:
            line["vocalEnd"] = line["start"]+.03
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            media = base/"audio"; media.write_bytes(b"test recording identity")
            check = write_checklist(base/"evidence.json", media,
                [rows[0]["text"],rows[1]["text"]+rows[2]["text"],rows[3]["text"]])
            evidence = json.loads(check.read_text())
            evidence["occurrences"][2]["id"] = rows[3]["occurrenceId"]
            evidence["occurrences"][1].update(firstWordStart=1.025,firstWordEvidence="First sung sample of the first fragment",
                                              vocalEnd=2.111,vocalEndKind=CERTIFIED,vocalEndEvidence="final measured release")
            check.write_text(json.dumps(evidence))
            check_lyric_coverage(doc,check,media,teachable)
            self.assertEqual([r.get("vocalEnd") for r in rows], [None,None,2.111,None])
            self.assertEqual([r.get("firstWordStart") for r in rows], [None,1.025,None,None])
            # The same note on a different recording cannot lend it a measured release.
            media.write_bytes(b"other recording")
            with self.assertRaises(ValueError):
                check_lyric_coverage(doc,check,media,teachable)

    def test_exact_fragment_marks_roundtrip_and_untrusted_reviewed_onset_stripped(self):
        from lyric_coverage import check_lyric_coverage
        doc=fixture(); rows=doc["lines"]; rows[2]["occurrenceId"]=rows[1]["occurrenceId"]
        for row in rows: row["reviewedCueStart"]=.00001
        with tempfile.TemporaryDirectory() as td:
            base=Path(td); media=base/"media"; media.write_bytes(b"independent recording identity")
            path=write_checklist(base/"ref",media,[rows[0]["text"],rows[1]["text"]+rows[2]["text"],rows[3]["text"]])
            ref=json.loads(path.read_text(encoding="utf8")); ref["occurrences"][-1]["id"]="L004"
            marks=[{"start":1.04,"evidence":"source second sung phrase"},{"start":1.88,"evidence":"source next segment"}]
            ref["occurrences"][1].update(verifiedStart=1.01,verifiedEnd=2.18,fragmentFirstWords=marks)
            path.write_text(json.dumps(ref))
            check_lyric_coverage(doc,path,media,video_cards.teachable)
            self.assertEqual([r.get("firstWordStart") for r in rows],[None,1.04,1.88,None])
            self.assertEqual([r.get("reviewedCueStart") for r in rows],[None,1.01,None,None])
            ref["occurrences"][1]["fragmentFirstWords"].pop()
            path.write_text(json.dumps(ref))
            with self.assertRaisesRegex(ValueError,"count"): check_lyric_coverage(doc,path,media,video_cards.teachable)

    def test_incomplete_evidence_rejected_not_treated_as_reviewed(self):
        from lyric_coverage import parse_reference
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            media = base/"audio"; media.write_bytes(b"synthetic identity")
            check=write_checklist(base/"src.json",media,["word"])
            original=json.loads(check.read_text())
            for patch in (dict(vocalEnd=.4),dict(vocalEndEvidence="note"),
                          dict(vocalEnd=.4,vocalEndEvidence="   "),
                          dict(vocalEnd=True,vocalEndEvidence="not numeric"),
                          dict(vocalEnd=-.1,vocalEndEvidence="negative"),
                          dict(vocalEnd=.5,vocalEndEvidence="inconsistent",verifiedStart=.5,verifiedEnd=1)):
                with self.subTest(patch=patch):
                    ref=json.loads(json.dumps(original))
                    ref["occurrences"][0].update(patch)
                    with self.assertRaises(ValueError):
                        parse_reference(ref)

    def test_new_timing_fields_must_be_paired_and_ordered(self):
        from lyric_coverage import parse_reference
        import copy
        with tempfile.TemporaryDirectory() as td:
            base=Path(td)
            media=base/"recording";media.write_bytes(b"diagnostic")
            check=write_checklist(base/"proof.json",media,["one","two"])
            template=json.loads(check.read_text())
            template["occurrences"][0].update(firstWordStart=.12,firstWordEvidence="Exact audio entry")
            for bad in (dict(firstWordStart=.19),dict(firstWordEvidence="no time"),
                        dict(firstWordStart=.09,firstWordEvidence="Out of order"),
                        dict(firstWordStart=True,firstWordEvidence="boolean"),
                        dict(firstWordStart=.14,firstWordEvidence="   "),
                        dict(vocalEndKind=CERTIFIED),
                        dict(vocalEnd=.34,vocalEndEvidence="note",vocalEndKind="asr"),
                        dict(vocalEnd=.34,vocalEndEvidence="note",vocalEndKind=CERTIFIED,vocalOverlap="unresolved")):
                with self.subTest(bad=bad):
                    sample=copy.deepcopy(template)
                    sample["occurrences"][1].update(bad)
                    with self.assertRaises(ValueError):
                        parse_reference(sample)

    def test_single_painter_and_cue_manifest_are_identical_with_or_without_releases(self):
        from render_video import _cue_images
        from PIL import Image
        doc = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            groups = []
            for state in ("legacy","withEnds"):
                if state == "withEnds":
                    for row in doc["lines"]:
                        row.update(vocalEnd=row["start"]+.1,vocalEndKind=CERTIFIED,firstWordStart=row["start"]+.02)
                dest=base/state
                paths=video_cards.render_cards(doc,dest,width=1280,height=720,arrangement="single")
                concat=_cue_images(doc,paths,None,dest,3.12).read_text("ascii")
                pixels=[]
                for path in paths:
                    with Image.open(path) as img:
                        pixels.append(img.tobytes())
                groups.append((concat,pixels))
            self.assertEqual(groups[0][0],groups[1][0])
            self.assertTrue(all(a==b for a,b in zip(groups[0][1],groups[1][1])))
            self.assertEqual(len(groups[0][1]),len(groups[1][1]))


class StableRenderedSlots(unittest.TestCase):
    def test_atomic_stable_images_for_four_promotions(self):
        from PIL import Image
        doc=fixture()
        reviewed(doc["lines"])
        doc["lines"][0].update(vocalEnd=1.1304375,vocalEndKind=CERTIFIED)
        doc["lines"][1]["vocalEnd"]=1.4004375
        view=dict(width=1280,height=720,transparent=True,overlay_box=(.03,.03,.90,.90),arrangement="stacked")
        plan=video_cards.plan_cards(doc,**view)
        with tempfile.TemporaryDirectory() as tmp:
            files=video_cards.render_cards(doc,Path(tmp),prepared=plan,**view)
            self.assertEqual(files.rate,1000)
            self.assertEqual(files.ticks,[0,1131,1820,2270])
            x,y,w,h,gap=plan.geometry[:5]
            split=y+h+gap//2
            halves=[]
            for f in files:
                with Image.open(f) as im:
                    halves.append([im.crop(box) for box in
                                   ((0,0,im.width,split),(0,split,im.width,im.height))])
            for prev,nxt in zip(halves,halves[1:]):
                self.assertNotEqual(prev[0].tobytes(),nxt[0].tobytes())
                self.assertNotEqual(prev[1].tobytes(),nxt[1].tobytes())
            self.assertIsNone(halves[-1][1].getchannel("A").getbbox())
            self.assertIsNotNone(halves[-1][0].getchannel("A").getbbox())

if __name__ == "__main__":
    unittest.main()
