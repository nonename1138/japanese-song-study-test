"""Experimental visual invariants; synthetic, directly observable, no private data."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from test_whole_song_preflight import lesson, plan
import video_cards as cards


class FixedTrack(unittest.TestCase):
    def test_measure_post_split_then_freeze_after_choice(self):
        data = lesson("SSLSS"*6)
        p = plan(data)
        self.assertEqual(p.report["selectedMode"], "stacked")
        self.assertGreater(len(set(p.report["selectedNaturalWidths"])), 1)
        W = max(p.report["selectedNaturalWidths"])
        self.assertEqual(set(p.widths), {W})
        self.assertEqual(p.report["fixedTableWidth"], W)
        self.assertEqual(p.report["widestCardNumbers"],
                         [i+1 for i,w in enumerate(p.report["selectedNaturalWidths"]) if w==W])
        for (_,L),w in zip(p.layouts,p.widths):
            for group,cols,data,heights in L[-2]:
                self.assertEqual(sum(cols)+L[3], w)
                self.assertEqual(len(cols), len(group))

    def test_small_song_is_not_padded_to_canvas_and_unreviewed_lines_do_not_count(self):
        data=lesson("SSL")
        data["lines"][-1].update(start=None,end=None)
        p=plan(data, arrangement="single")
        self.assertIsNone(p.widths[2])
        self.assertEqual(p.report["widestCardNumbers"], [1,2])
        self.assertLess(p.report["fixedTableWidth"], p.geometry[2]//2)

    def test_note_and_token_widths_under_and_over_budget(self):
        sizes = (20,20,23,18,20)
        def item(s,g):
            return dict(kana=s,surface=s,grammar=g,meaning=s)
        items=[item("a","x"),item("abbreviation","a longer explanation"),item("z","q")]
        for budget in (250,380,710,1100):
            widths=cards._fitted_column_widths(items,budget,sizes,20,9)
            self.assertEqual(sum(widths),budget)
            hard = cards._word_floors(items, sizes, 9)
            self.assertTrue(all(w>=m for w,m in zip(widths,hard)))
            if sum(max(78,m) for m in hard) <= budget:
                self.assertTrue(all(w>=78 for w in widths))
            self.assertGreater(widths[1],widths[0])
            self.assertLessEqual(abs(widths[0]-widths[2]),1)
            self.assertEqual(cards._fitted_column_widths([items[0]],budget,sizes,20,9),[budget])

    def test_no_header_or_translation_is_left_aligned(self):
        doc=lesson("SL")
        doc["lines"][0]["note"]="A note"
        q=plan(doc, arrangement="single")
        with tempfile.TemporaryDirectory() as d, patch.object(cards,"_text",wraps=cards._text) as paint:
            files=cards.render_cards(doc,Path(d),width=1280,height=720,transparent=True,prepared=q)
            widths=[]
            for f in files:
                with Image.open(f) as b:
                    x1,_,x2,_=b.getchannel("A").getbbox()
                    widths.append(x2-x1)
            self.assertEqual(set(widths),{q.report["fixedTableWidth"]})
            self.assertTrue(all(call.kwargs.get("center",True) for call in paint.call_args_list))
            labels=[c.args[2] for c in paint.call_args_list]
            self.assertIn(["A note"],labels)
            self.assertIn(["01"],labels)

    def test_dense_six_column_reweight_cannot_destroy_proven_fit(self):
        doc=lesson("S")
        row = doc["lines"][0]
        lens = [(1,17),(1,42),(3,34),(5,8),(6,1),(1,8)]
        row["tokens"] = [dict(surface="歌"*n,kana="歌"*n,meaning="歌"*n,
                              grammar="詞"*g,romaji="qa") for n,g in lens]
        row.update(text=" ".join(t["surface"] for t in row["tokens"]), translation="意味")
        opts=dict(width=1920,height=1080,overlay_box=(.025,.38,.62,.585),arrangement="stacked")
        p=plan(doc, **opts)
        w,natural=cards._overlay_layout(row,p.geometry)
        self.assertEqual(p.widths,[w])
        self.assertGreaterEqual(p.layouts[0][1][0],natural[0])
        with patch.object(cards,"_layout",side_effect=cards.CardError("simulate fit failure")):
            fitted=cards._lock_layout(row,w+97,p.geometry,w,natural)
        self.assertEqual(fitted[-1],natural[-1])
        for old,new in zip(natural[-2],fitted[-2]):
            self.assertEqual(old[2:],new[2:])
            self.assertTrue(all(b>=a for a,b in zip(old[1],new[1])))
            self.assertEqual(sum(new[1])+fitted[3],w+97)

    def test_identical_visible_words_can_differ_in_intrinsic_width(self):
        doc=lesson("SS")
        doc["lines"][1]["translation"]="A longer translation needs room even when the sung words match."
        q=plan(doc, arrangement="single")
        a,b=q.report["selectedNaturalWidths"]
        self.assertGreater(b,a)
        self.assertEqual(q.widths,[b,b])


if __name__ == "__main__":
    unittest.main()
