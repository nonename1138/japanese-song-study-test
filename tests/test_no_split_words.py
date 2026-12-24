"""Lexical cells are indivisible; geometry and actual draw calls obey the same rule."""
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from PIL import Image
from test_whole_song_preflight import lesson, plan
import build_lesson
import video_cards as c


def case():
    d=lesson("SS")
    for r in d["lines"]:
        ts = [dict(surface=w,kana=k,romaji="qa",grammar=g,meaning="中文解释",kind="noun")
              for w,k,g in [("初めて","はじめて","注释"*15),("朝","あさ","名词"),
                            ("音","おと","音的名称"),("道","みち","注释"*12)]]
        r.update(tokens=ts, text=" ".join(t["surface"] for t in ts),translation="例句")
    return d


class AtomicWords(unittest.TestCase):
    def test_all_drawn_tokens_intact_and_centered_in_every_video_layout(self):
        for mode in ("single","stacked","side-by-side"):
            with self.subTest(mode=mode):
                opts=dict(width=1920,height=1080,overlay_box=(.03,.24,.94,.72),arrangement=mode)
                d=case(); p=plan(d,**opts)
                for _,L in p.layouts:
                    _,sizes,pad,_,_,_,_,_,_,_,_,blocks,_=L
                    for group,widths,rows,_ in blocks:
                        for j,(t,w) in enumerate(zip(group,widths)):
                            for n,key in enumerate(("kana","surface")):
                                self.assertEqual(rows[n][j],[t[key]])
                                f=c.font("ja",sizes[n])
                                l,_,r,_=f.getbbox(t[key], anchor="mm")
                                self.assertGreaterEqual(w/2-pad, max(-l,r,f.getlength(t[key])/2))
                self.assertEqual(len(set(p.widths)),1)
                # Exercise a real frame painter, not merely emitted metrics.
                with tempfile.TemporaryDirectory() as td,patch.object(c,"_text",wraps=c._text) as paint:
                    out=c.render_cards(d,td,prepared=p,transparent=True,**opts)
                    with Image.open(out[0]) as img:
                        self.assertIsNotNone(img.getchannel("A").getbbox())
                    printed=[(call.args[2],call.kwargs.get("center",True)) for call in paint.call_args_list]
                    self.assertIn((["はじめて"],True), printed)

    def test_prior_starvation_takes_pixels_from_excess_not_the_word(self):
        floors=[154,92,127,103,86]
        got=c._protect_words([146,90,270,89,96],floors,691)
        self.assertEqual(sum(got),691)
        self.assertTrue(all(a>=b for a,b in zip(got,floors)))
        self.assertLess(got[2],270)
        self.assertEqual(c._protect_words(floors,floors,sum(floors)),floors)

    def test_explicit_lexical_breaks_are_rejected_not_silently_normalized(self):
        for k in ("kana","surface"):
            for br in ("\n","\r","\r\n","\u0085","\u2028","\u2029","\v","\f"):
                with self.subTest(field=k,br=repr(br)):
                    d=case();d["lines"][0]["tokens"][0][k]="はじ"+br+"めて"
                    with self.assertRaises(build_lesson.LessonError):
                        build_lesson.validate(d)
                    with self.assertRaises(c.CardError):
                        plan(d)
        d=case()
        d["lines"][0]["tokens"][0]["grammar"]="注释\n可换行"
        self.assertTrue(plan(d,arrangement="single").layouts[0])

    def test_longest_token_can_go_past_old_twelve_em_soft_cap(self):
        d=case();t=d["lines"][0]["tokens"][0]
        t.update(surface="霧",kana="か"*22)
        row=d["lines"][0]; row.update(tokens=[t],text=t["surface"],translation="雾")
        g=c._overlay_geometry(1920,1080,(0,.1,.9,.8),"single")
        w,L=c._overlay_layout(row,g)
        self.assertGreaterEqual(w,L[3]+2*L[2]+c._unbroken_span(t["kana"],"ja",L[1][0]))
        self.assertEqual(L[-2][0][2][0][0],[t["kana"]])

    def test_unplaceable_word_is_diagnostic_no_truncation(self):
        d=case();d["lines"][0]["tokens"][0]["kana"]="か"*350
        with self.assertRaisesRegex(c.CardError, "Card 1.*kana.*px.*拆卡"):
            plan(d, arrangement="single")

    def test_font_bearings_not_character_count_or_individual_glyph_sums(self):
        for s in ("WiWi", "fi", "はじめて", "か\u3099", "ニューヨーク", "Give me"):
            f=c.font("ja",23)
            left,_,right,_=f.getbbox(s,anchor="mm")
            self.assertGreaterEqual(c._unbroken_span(s,"ja",23),max(-2*left,2*right,f.getlength(s)))


if __name__=="__main__":
    unittest.main()
