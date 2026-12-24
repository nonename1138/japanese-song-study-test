"""Media-relative timing regressions using original diagnostic test tones."""
import importlib.util
import pathlib
import shutil
import subprocess
import tempfile
import unittest

p=pathlib.Path(__file__).resolve().parents[1]/"scripts"/"transcribe.py"
spec=importlib.util.spec_from_file_location("jp_timeline",p)
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

@unittest.skipUnless(shutil.which("ffmpeg"),"FFmpeg not present")
class MediaTimelineTest(unittest.TestCase):
    def run_mux(self,*args):
        subprocess.run(["ffmpeg","-hide_banner","-v","error","-nostdin","-n",*args],
                       check=True,capture_output=True,timeout=30)
    def test_late_audio_extended_edit_and_nonzero_file_origin(self):
        try:
            import av
            import numpy as np
        except ImportError:
            self.skipTest("PyAV/NumPy not present")
        with tempfile.TemporaryDirectory() as td:
            base,late,absolute=[pathlib.Path(td)/x for x in ("base.mp4","late.mp4","offset.mp4")]
            self.run_mux("-f","lavfi","-i","color=black:s=96x64:r=20:d=2",
                         "-f","lavfi","-i","sine=f=683:r=24000:d=2",
                         "-c:v","mpeg4","-threads","1","-c:a","aac",str(base))
            self.run_mux("-i",str(base),"-itsoffset","0.7","-i",str(base),
                         "-map","0:v:0","-map","1:a:0","-c","copy",str(late))
            self.run_mux("-itsoffset","2","-i",str(late),"-map","0:v:0",
                         "-map","0:a:0","-c","copy",str(absolute))
            a=m.decode_audio(late); b=m.decode_audio(absolute)
            self.assertTrue(np.all(a[:int(m.RATE*.60)] == 0))
            self.assertTrue(np.max(np.abs(a[int(m.RATE*.77):int(m.RATE*1.24)]))>.03)
            self.assertEqual(len(a),round(m.probe_duration(late)*m.RATE))
            np.testing.assert_array_equal(a,b)


if __name__ == "__main__":
    unittest.main()
