"""Offline regression tests. python -B -m unittest discover -s tests -p test_transcribe.py"""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
import wave

spec=importlib.util.spec_from_file_location("jp_draft", Path(__file__).resolve().parents[1]/"scripts"/"transcribe.py")
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class TranscribeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
    def file(self,name,data):
        f=self.root/name;f.write_bytes(data.encode("utf-8-sig"));return f
    def test_srt_cue_multiline_and_hours(self):
        p=self.file("歌.srt","1\r\n00:00:01,025 --> 00:00:03,900\r\n白い\r\n<i>花</i>。\r\n\r\n2\r\n01:05:07,000 --> 01:05:09,001\r\n次。\r\n")
        rows,w=m.subtitles(p);self.assertEqual([x["text"] for x in rows],["白い 花。","次。"])
        self.assertEqual(rows[0]["start"],1.025);self.assertEqual(rows[1]["end"],3909.001)
    def test_vtt_ids_header_comments_html(self):
        p=self.file("f.vtt","WEBVTT\n\nNOTE hello\nnot sung\n\nid-7\n00:01.100 --> 00:04.123 align:start\n<v A>青い</v> <00:02.001><b>空</b> &amp;")
        rows,_=m.subtitles(p);self.assertEqual(len(rows),1);self.assertEqual(rows[0]["text"],"青い 空 &")
    def test_lrc_repeat_silence_boundary_offset_end(self):
        p=self.file("歌.lrc","[ar:me]\n[offset:+100]\n[00:01.50][00:07.00]雨\n[00:04.00]空\n[00:09.50]\n")
        rows,w=m.subtitles(p)
        self.assertEqual([(x["text"],x["start"],x["end"]) for x in rows],[("雨",1.4,3.9),("空",3.9,6.9),("雨",6.9,9.4)])
    def test_lrc_unknown_end_not_invented(self):
        p=self.file("f.lrc","[00:02]灯\n[00:04.60]窓")
        r,_=m.subtitles(p);self.assertIsNone(r[-1]["end"])
        r,_=m.subtitles(p,8.2);self.assertEqual(r[-1]["end"],8.2)
    def test_txt_no_timing(self):
        p=self.file("f.txt","木の音\n\n窓の光");r,_=m.subtitles(p);self.assertTrue(all(x["start"] is None and x["end"] is None for x in r))
    def test_illformed_and_overlap_not_silent(self):
        p=self.file("f.srt","1\n00:00:04,000 --> 00:00:03,000\n雨")
        with self.assertRaises(m.Problem):m.subtitles(p)
        p=self.file("f.srt","1\n00:00:04,000 --> 00:00:07,000\n風\n\n2\n00:00:00,000 --> 00:00:05,000\n雨")
        r,w=m.subtitles(p);self.assertEqual(r[0]["text"],"雨");self.assertGreaterEqual(len(w),2)
        p=self.file("f.srt","1\n00:00:60,001 --> 00:01:03,002\n誤")
        with self.assertRaises(m.Problem):m.subtitles(p)
    def test_explicit_or_unambiguous_sidecar(self):
        v=self.file("歌.mp4","not opened");a=self.file("歌.srt","")
        self.assertEqual(m.choose_lyrics(v,None,False),a)
        b=self.file("歌.txt","風")
        with self.assertRaises(m.Problem):m.choose_lyrics(v,None,False)
        self.assertEqual(m.choose_lyrics(v,b,False),b);self.assertIsNone(m.choose_lyrics(v,None,True))
    def test_overwrite_and_unicode(self):
        inp=self.file("青い雨.txt","青い雨");out=self.root/"draft.json"
        self.assertEqual(m.main([str(inp),"--out",str(out)]),0)
        x=json.loads(out.read_text(encoding="utf-8"));self.assertEqual(x["lines"][0]["text"],"青い雨")
        self.assertNotEqual(m.main([str(inp),"--out",str(out)]),0)
        self.assertEqual(m.main([str(inp),"--out",str(out),"--force"]),0)
    def test_codec_read_silent(self):
        try: import av
        except ImportError:self.skipTest("PyAV unavailable")
        p=self.root/"試験.wav"
        with wave.open(str(p),"wb") as w:w.setparams((1,2,16000,0,'NONE','not compressed'));w.writeframes(b"\0\0"*16000)
        self.assertAlmostEqual(m.probe_duration(p),1,2)
        with self.assertRaisesRegex(m.Problem,"静音"):m.decode_audio(p)
    def test_empty_or_binary_never_guess(self):
        p=self.file("f.txt","");self.assertRaises(m.Problem,m.subtitles,p)
        p.write_bytes(b"\x81\x00\x89");self.assertRaises(m.Problem,m.subtitles,p)

if __name__=="__main__":unittest.main()

