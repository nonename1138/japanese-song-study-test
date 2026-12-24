import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_delivery as rd


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.out = self.root / "output.mp4"
        self.candidate = self.root / "staged"
        self.candidate.write_bytes(b"fully verified fixture")
        self.lst = self.root / "produced.txt"
        self.receipt = Path(str(self.out) + ".receipt.json")

    def publish(self, name="Song"):
        return rd.deliver(self.candidate, self.out, {"fixture": True}, produced_list=self.lst, song_name=name)

    def test_register_after_success_and_resume_idempotently(self):
        self.lst.write_bytes(b"\xef\xbb\xbfExisting\r\nOld")
        result = self.publish()
        self.assertEqual(result["outputSha256"], rd.file_sha(self.out))
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8")), result)
        expected = b"\xef\xbb\xbfExisting\r\nOld\r\nSong\r\n"
        self.assertEqual(self.lst.read_bytes(), expected)
        rd.resume(self.out)
        self.assertEqual(self.lst.read_bytes(), expected)

    def test_no_overwrite_files_or_list_on_collision(self):
        for target in (self.out, self.receipt):
            target.write_bytes(b"previous")
            with self.assertRaises(FileExistsError): self.publish()
            self.assertEqual(target.read_bytes(), b"previous")
            self.assertFalse(self.lst.exists())
            target.unlink()

    def test_resume_rejects_output_changed_after_success(self):
        self.publish()
        self.lst.unlink()
        self.out.write_bytes(b"altered")
        with self.assertRaisesRegex(ValueError, "match"): rd.resume(self.out)
        self.assertFalse(self.lst.exists())

    def test_non_unicode_list_is_preserved_and_can_be_repaired(self):
        self.lst.write_bytes(b"\x81")
        with self.assertRaisesRegex(ValueError, "--resume"): self.publish()
        self.assertEqual(self.lst.read_bytes(), b"\x81")
        self.assertTrue(self.receipt.is_file())
        self.lst.write_bytes(b"Previous")
        rd.resume(self.out)
        self.assertEqual(self.lst.read_text(encoding="utf-8").splitlines(), ["Previous","Song"])

    def test_no_partial_export_if_commit_fails(self):
        publish = rd._publish_new
        def injected(staged, dest):
            if dest == self.out:
                raise OSError("simulated interruption")
            publish(staged,dest)
        with patch.object(rd, "_publish_new", injected):
            with self.assertRaises(OSError): self.publish()
        self.assertFalse(self.receipt.exists())
        self.assertFalse(self.out.exists())
        self.assertFalse(self.lst.exists())

    def test_orphan_receipt_is_not_delivery(self):
        self.receipt.write_text("{}",encoding="utf-8")
        with self.assertRaises(ValueError): rd.resume(self.out)
        self.assertFalse(self.lst.exists())

    def test_unsafe_or_incomplete_ledger_options_do_nothing(self):
        for listing,title in [(self.lst,None),(None,"title"),(self.lst,"One\nTwo"),
                              (self.root.parent/"produced.txt","test"),(self.root/"wrong.json","test")]:
            with self.assertRaises(ValueError):
                rd.deliver(self.candidate,self.out,{},produced_list=listing,song_name=title)
            self.assertFalse(self.out.exists())
            self.assertFalse(self.receipt.exists())

    def test_normal_deliver_without_a_list(self):
        report=rd.deliver(self.candidate,self.out,{"decodedAudio":"identical"})
        self.assertIsNone(report["songList"])
        self.assertEqual(rd.resume(self.out),report)
        self.assertFalse(self.lst.exists())

if __name__ == "__main__":
    unittest.main()
