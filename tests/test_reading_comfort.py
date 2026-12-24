"""Deterministic reading-comfort regressions; all words and geometry synthetic."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import video_cards
from visual_anchor import ANCHORS, choose_anchor
from test_whole_song_preflight import lesson, plan


class Placement(unittest.TestCase):
    def test_left_is_default_when_clear_or_a_face_tip_is_obscured(self):
        self.assertEqual(choose_anchor([[]] * 7), "left-bottom")
        x,y,w,h = ANCHORS["left-bottom"]
        # A face grazed by the top left of the candidate rail; most of it remains visible.
        grazes = (x+.025, y-.092, .085, .10)
        self.assertEqual(choose_anchor([[grazes]] * 7), "left-bottom")

    def test_persistent_left_face_crowd_not_one_cut_justifies_relocation(self):
        # Multiple faces well within left, far from right. The distinction is duration,
        # not an arbitrary texture in the background or a single unlucky frame.
        crowd = [(.055,.54,.095,.14), (.17,.57,.095,.13), (.12,.74,.08,.13)]
        self.assertEqual(choose_anchor([[]]*5+[crowd]+[[]]*5), "left-bottom")
        chosen = choose_anchor([crowd]*11)
        self.assertIn(chosen, {"right-bottom","centre-bottom"})
        self.assertEqual(choose_anchor([crowd]*5 + [[]] + [crowd]*5), chosen)

    def test_principal_subject_composition_can_outweigh_default_left(self):
        # The focus signal is reserved for the actual main subject, not a title/instrument.
        focal = (.03,.50,.23,.37)
        self.assertNotEqual(choose_anchor([[]]*7,[focal]*7), "left-bottom")

    def test_next_lower_promotes_instantly_and_both_rails_keep_one_width(self):
        data=lesson("SLSLSL")
        view=dict(width=1280,height=720,transparent=True,
                  overlay_box=ANCHORS["left-bottom"],arrangement="stacked")
        p=video_cards.plan_cards(data,**view)
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(video_cards,"_panel",wraps=video_cards._panel) as painter:
                paths=video_cards.render_cards(data,Path(td),prepared=p,**view)
            records=[call.args[5] for call in painter.call_args_list]
            self.assertEqual(records,[(0,1),(1,2),(2,3),(3,4),(4,5),(5,None)])
            x,y,w,h,gap=p.geometry[:5]
            split=y+h+gap//2
            rail=None
            for i,path in enumerate(paths):
                with Image.open(path) as im:
                    self.assertEqual(im.mode,"RGBA")
                    halves=[im.crop((0,0,im.width,split)),im.crop((0,split,im.width,im.height))]
                    boxes=[half.getchannel("A").getbbox() for half in halves]
                    self.assertIsNotNone(boxes[0])
                    self.assertEqual(boxes[1] is None,i==len(paths)-1)
                    for box in filter(None,boxes):
                        lr=box[0],box[2]
                        if rail is None: rail=lr
                        self.assertEqual(lr,rail)
                        self.assertLessEqual(abs(box[0]-x),1)

class MediaChoice(unittest.TestCase):
    def test_readable_static_poster_boost_is_not_a_global_movie_boost(self):
        data=lesson("S"*12)
        box=(.03,.32,.81,.63)
        poster=plan(data,overlay_box=box,static_poster=True).report
        mv=plan(data,overlay_box=box,static_poster=False).report
        self.assertEqual(poster["selectedMode"],"stacked")
        self.assertEqual(poster["reason"],"poster_readable_pair")
        self.assertEqual(mv["selectedMode"],"single")
        self.assertNotEqual(poster["planId"],mv["planId"])
        self.assertEqual(plan(data,overlay_box=box,static_poster=True,arrangement="single")
                         .report["selectedMode"],"single")

    def test_static_does_not_force_a_pair_with_no_companion_or_no_space(self):
        self.assertEqual(plan(lesson("S"),static_poster=True).report["selectedMode"],"single")
        sparse=lesson("SSS")
        sparse["lines"][1].update(start=None,end=None)
        missing_even=plan(sparse,static_poster=True).report
        self.assertEqual(missing_even["selectedMode"],"stacked")
        self.assertEqual(missing_even["metrics"]["posterPreference"],"readable_pair")
        tiny=(.03,.67,.94,.24)
        self.assertEqual(plan(lesson("S"*12),static_poster=True,overlay_box=tiny)
                         .report["selectedMode"],"single")

    def test_static_does_not_misread_a_single_local_chorus_as_global_alternation(self):
        data=lesson("S"*18+"SL"*10+"S"*18)
        self.assertEqual(plan(data,static_poster=True).report["selectedMode"],"single")


if __name__=="__main__":
    unittest.main()
