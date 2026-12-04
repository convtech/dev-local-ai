import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import retention

NOW = 1_800_000_000.0  # เวลาสมมติ (วินาที) — เทสต์ไม่พึ่งนาฬิกาจริง
DAY = retention.SECONDS_PER_DAY


class DirTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def make(self, name: str, age_days: float, directory: Path | None = None) -> Path:
        path = (directory or self.dir) / name
        path.write_bytes(b"x")
        os.utime(path, (NOW - age_days * DAY, NOW - age_days * DAY))
        return path


class PurgeOldFilesTest(DirTestCase):
    def test_deletes_only_files_older_than_limit(self):
        old, new = self.make("old.wav", 8), self.make("new.wav", 6)
        self.assertEqual(retention.purge_old_files(self.dir, 7, now=NOW), 1)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())

    def test_exact_boundary_is_kept(self):
        edge = self.make("edge.wav", 7)
        self.assertEqual(retention.purge_old_files(self.dir, 7, now=NOW), 0)
        self.assertTrue(edge.exists())

    def test_only_wav_files_are_touched(self):
        other = self.make("notes.txt", 30)
        self.make("rec.wav", 30)
        retention.purge_old_files(self.dir, 7, now=NOW)
        self.assertTrue(other.exists())

    def test_subfolders_are_left_alone(self):
        sub = self.dir / "old.wav"  # โฟลเดอร์ที่ชื่อลงท้าย .wav ต้องไม่ถูกลบ
        sub.mkdir()
        os.utime(sub, (NOW - 30 * DAY, NOW - 30 * DAY))
        self.assertEqual(retention.purge_old_files(self.dir, 7, now=NOW), 0)
        self.assertTrue(sub.is_dir())

    def test_keep_list_is_never_deleted(self):
        kept = self.make("beep.wav", 365)
        self.assertEqual(retention.purge_old_files(self.dir, 7, keep=frozenset({"beep.wav"}), now=NOW), 0)
        self.assertTrue(kept.exists())

    def test_zero_or_negative_days_disables_deletion(self):
        old = self.make("old.wav", 365)
        for days in (0, -1):
            self.assertEqual(retention.purge_old_files(self.dir, days, now=NOW), 0)
        self.assertTrue(old.exists())

    def test_missing_directory(self):
        self.assertEqual(retention.purge_old_files(self.dir / "nope", 7, now=NOW), 0)

    def test_undeletable_file_is_logged_and_skipped(self):
        self.make("a.wav", 30)
        self.make("b.wav", 30)
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("denied")):
            with self.assertLogs("retention", level="WARNING") as logs:
                self.assertEqual(retention.purge_old_files(self.dir, 7, now=NOW), 0)
        self.assertEqual(len(logs.records), 2)  # ไฟล์แรกล้ม ไม่ทำให้ไฟล์ที่สองถูกข้ามไปเงียบๆ


class CleanupOnceTest(DirTestCase):
    def setUp(self):
        super().setUp()
        self.rec, self.tts = self.dir / "rec", self.dir / "tts"
        self.rec.mkdir()
        self.tts.mkdir()
        for p in (mock.patch.object(config, "REC_DIR", self.rec), mock.patch.object(config, "TTS_DIR", self.tts),
                  mock.patch.object(config, "RETENTION_DAYS", 7)):
            p.start()
            self.addCleanup(p.stop)

    def test_cleans_recordings_and_cache_but_keeps_protected_files(self):
        old_rec = self.make("call-1.wav", 10, self.rec)
        new_rec = self.make("call-2.wav", 1, self.rec)
        old_say = self.make("abc123.wav", 10, self.tts)  # ประโยคที่มีชื่อลูกค้า ไม่ได้ใช้นาน
        new_say = self.make("def456.wav", 2, self.tts)
        beep = self.make("beep.wav", 400, self.tts)
        silence = self.make("silence250.wav", 400, self.tts)
        self.assertEqual(retention.cleanup_once(now=NOW), (1, 1))
        self.assertFalse(old_rec.exists() or old_say.exists())
        self.assertTrue(all(p.exists() for p in (new_rec, new_say, beep, silence)))

    def test_disabled_when_retention_is_zero(self):
        old = self.make("call-1.wav", 400, self.rec)
        with mock.patch.object(config, "RETENTION_DAYS", 0):
            self.assertEqual(retention.cleanup_once(now=NOW), (0, 0))
        self.assertTrue(old.exists())


class CleanupLoopTest(unittest.IsolatedAsyncioTestCase):
    async def test_loop_survives_a_failed_round(self):
        calls = []

        def flaky(now=None):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("disk hiccup")
            return (0, 0)

        with mock.patch.object(retention, "cleanup_once", flaky), mock.patch.object(config, "CLEANUP_INTERVAL_SEC", 0.01):
            with self.assertLogs("retention", level="ERROR"):
                task = asyncio.create_task(retention.cleanup_loop())
                await asyncio.sleep(0.3)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertGreaterEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
