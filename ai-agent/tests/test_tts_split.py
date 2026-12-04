"""คำที่อ่านเพี้ยนเมื่ออยู่กลางประโยคแต่อ่านนิ่งเมื่อขึ้นต้นประโยค (เช่น "สามารถ" ต่อท้ายชื่อ) — สร้างเสียงแยกเป็นท่อนแล้วต่อกัน"""
import asyncio
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import booking
import config
import tts
from datetime import date

PART_SEC = 0.5
RATE = 8000
GAP_MS = 120


class SegmentsTest(unittest.TestCase):
    def split(self, text: str, words=("สามารถ",)) -> list[str]:
        with mock.patch.object(config, "SPLIT_BEFORE", list(words)):
            return tts.segments(text)

    def test_splits_before_the_word_when_it_follows_a_name(self):
        self.assertEqual(self.split("คุณเพลงสามารถยืนยันนัด"), ["คุณเพลง", "สามารถยืนยันนัด"])

    def test_word_already_at_start_is_not_split(self):
        self.assertEqual(self.split("สามารถยืนยันนัด"), ["สามารถยืนยันนัด"])

    def test_text_without_the_word_is_untouched(self):
        self.assertEqual(self.split("ขอบคุณค่ะ"), ["ขอบคุณค่ะ"])

    def test_no_rules_means_no_split(self):
        self.assertEqual(self.split("คุณเพลงสามารถยืนยันนัด", words=()), ["คุณเพลงสามารถยืนยันนัด"])

    def test_parts_are_trimmed_and_never_empty(self):
        self.assertEqual(self.split("คุณเพลง  สามารถยืนยัน "), ["คุณเพลง", "สามารถยืนยัน"])
        self.assertEqual(self.split("  สามารถ"), ["สามารถ"])

    def test_word_repeated_splits_each_time(self):
        self.assertEqual(self.split("ก สามารถ ข สามารถ ค"), ["ก", "สามารถ ข", "สามารถ ค"])

    def test_longest_word_wins_when_rules_overlap(self):
        self.assertEqual(self.split("คุณเพลงสามารถพิเศษ", words=("สามารถ", "สามารถพิเศษ")), ["คุณเพลง", "สามารถพิเศษ"])

    def test_confirmation_sentence_splits_between_name_and_the_rest(self):
        confirm = booking.confirm_text("คุณลูกค้า", "central_northville", "tomorrow", date(2026, 11, 10), "evening")
        parts = self.split(tts.speakable(confirm))
        self.assertEqual(parts[0], "คุณลูกค้า")
        self.assertTrue(parts[1].startswith("สามารถยืนยันนัดวันพรุ่งนี้"))
        self.assertEqual(len(parts), 2)

    def test_shipped_rules_split_the_confirmation_sentence(self):
        # กฎที่ติดตั้งมากับโปรแกรมต้องมี "สามารถ" (ปัญหาจริง: อ่านเป็น สา-มา-รส ~14% เมื่อต่อท้ายชื่อ ขึ้นต้นประโยคอ่านถูก 64/64)
        self.assertIn("สามารถ", config.SPLIT_BEFORE)


class SynthesizeSplitTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sent: list[str] = []
        for p in (mock.patch.object(config, "TTS_DIR", Path(tmp.name)),
                  mock.patch.object(config, "TTS_PROVIDER", "edge"),
                  mock.patch.object(config, "PRONUNCIATIONS", {}),
                  mock.patch.object(config, "SPLIT_BEFORE", ["สามารถ"]),
                  mock.patch.object(config, "SPLIT_GAP_MS", GAP_MS),
                  mock.patch.object(tts, "_edge_tts", self.fake_edge)):
            p.start()
            self.addCleanup(p.stop)

    async def fake_edge(self, text: str, allow_fallback: bool = True) -> bytes:
        self.sent.append(text)
        return b"\x00\x00" * int(RATE * PART_SEC)

    @staticmethod
    def seconds(path_no_ext: str) -> float:
        with wave.open(path_no_ext + ".wav") as w:
            return w.getnframes() / w.getframerate()

    async def test_split_sentence_is_synthesized_in_two_parts_and_joined(self):
        path = await tts.synthesize("คุณเพลงสามารถยืนยันนัด")
        self.assertEqual(self.sent, ["คุณเพลง", "สามารถยืนยันนัด"])
        self.assertAlmostEqual(self.seconds(path), 2 * PART_SEC + GAP_MS / 1000, places=2)

    async def test_parts_are_synthesized_at_the_same_time(self):
        # ประโยคยืนยันสร้างสดกลางสาย — แต่ละท่อนรอ TTS หลายวินาที ถ้าทำทีละท่อนลูกค้าเงียบรอเป็นสองเท่า
        running, peak = 0, 0

        async def slow_edge(text: str, allow_fallback: bool = True) -> bytes:
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.05)
            running -= 1
            return bytes(2 * int(RATE * PART_SEC))

        with mock.patch.object(tts, "_edge_tts", slow_edge):
            path = await tts.synthesize("คุณเพลงสามารถยืนยันนัด")
        self.assertEqual(peak, 2)
        self.assertAlmostEqual(self.seconds(path), 2 * PART_SEC + GAP_MS / 1000, places=2)

    async def test_one_failed_part_fails_the_sentence(self):
        async def broken_edge(text: str, allow_fallback: bool = True) -> bytes:
            raise RuntimeError("TTS ล้ม")

        with mock.patch.object(tts, "_edge_tts", broken_edge):
            with self.assertRaises(RuntimeError):
                await tts.synthesize("คุณเพลงสามารถยืนยันนัด")

    async def test_unsplit_sentence_is_a_single_request(self):
        await tts.synthesize("ขอบคุณค่ะ")
        self.assertEqual(self.sent, ["ขอบคุณค่ะ"])

    async def test_second_call_reuses_every_cached_file(self):
        first = await tts.synthesize("คุณเพลงสามารถยืนยันนัด")
        again = await tts.synthesize("คุณเพลงสามารถยืนยันนัด")
        self.assertEqual(first, again)
        self.assertEqual(len(self.sent), 2)  # ไม่สร้างเสียงซ้ำเลย ทั้งสองท่อนและไฟล์ที่ต่อแล้ว

    async def test_parts_are_cached_separately_so_the_rest_is_shared_between_customers(self):
        await tts.synthesize("คุณเพลงสามารถยืนยันนัด")
        await tts.synthesize("คุณตันสามารถยืนยันนัด")
        self.assertEqual(self.sent, ["คุณเพลง", "สามารถยืนยันนัด", "คุณตัน"])  # "สามารถยืนยันนัด" ใช้ซ้ำ

    async def test_pronunciation_rules_apply_before_splitting(self):
        with mock.patch.object(config, "PRONUNCIATIONS", {"ยืนยัน": "ยืน ยัน"}):
            await tts.synthesize("คุณเพลงสามารถยืนยันนัด")
        self.assertEqual(self.sent, ["คุณเพลง", "สามารถยืน ยันนัด"])

    async def test_failure_of_one_part_propagates(self):
        async def broken(text, allow_fallback=True):
            raise RuntimeError("tts down")

        with mock.patch.object(tts, "_edge_tts", broken):
            with self.assertRaises(RuntimeError):
                await tts.synthesize("คุณเพลงสามารถยืนยันนัด")

    async def test_joined_file_age_is_refreshed_on_reuse_so_retention_keeps_it(self):
        import os
        path = Path(await tts.synthesize("คุณเพลงสามารถยืนยันนัด") + ".wav")
        long_ago = path.stat().st_mtime - 30 * 86400
        os.utime(path, (long_ago, long_ago))
        await tts.synthesize("คุณเพลงสามารถยืนยันนัด")
        self.assertGreater(path.stat().st_mtime, long_ago + 29 * 86400)


if __name__ == "__main__":
    unittest.main()
