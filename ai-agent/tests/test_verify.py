"""ตรวจทานเสียง TTS: ถอดเสียงกลับแล้วเทียบกับข้อความที่ตั้งใจให้พูด — เสียง Ara อ่านไม่เหมือนกันทุกครั้ง (คำหาย/คำเพี้ยนแบบสุ่ม)
ตัวอย่างในเทสต์เป็นคู่ (ข้อความที่ส่ง, สิ่งที่ถอดได้) จากการตรวจเสียงจริง"""
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import config
import tts
import verify

CONFIRM = "เวลาช่วงเย็น สาขา {0} นะคะ แล้วพบกันที่คลับ {0} ค่ะ"


class GapTest(unittest.TestCase):
    def gap(self, expected: str, heard: str) -> int:
        return verify.longest_gap(expected, heard)[0]

    def test_identical_text_has_no_gap(self):
        self.assertEqual(self.gap("ลูกค้าสะดวกทดลองที่สาขาไหนคะ", "ลูก ค้า สะดวก ทด ลอง ที่ สาขา ไหน คะ"), 0)

    def test_dropped_word_is_a_long_gap(self):
        # "ฟิวเจอร์พาร์ค รังสิต" ถูกอ่านเหลือ "รังสิต"
        size, missing = verify.longest_gap(CONFIRM.format("ฟิวเจอร์พาร์ค รังสิต"),
                                           "เวลาช่วงเย็นสาขารังสิตนะคะแล้วพบกันที่คลับฟิวเจอร์พาร์ครังสิตค่ะ")
        self.assertGreaterEqual(size, 10)
        self.assertIn("ฟิวเจอร์", missing)

    def test_mangled_words_are_caught(self):
        self.assertGreaterEqual(self.gap(CONFIRM.format("พารากอน"), "เวลาช่วงเย็นสาขากลอนนะคะแล้วพบกันที่คลับกลอนค่ะ"), 3)
        self.assertGreaterEqual(self.gap(CONFIRM.format("สามย่าน"), "เวลา ช่วง เย็น สาขา สาม แยก นะ คะ แล้ว พบ กัน ที่ คลับ สาม แยก ค่ะ"), 3)

    def test_spelling_variants_of_the_same_sound_are_not_errors(self):
        heard = "เวลาช่วงเย็นสาขาเซนทรัลบางนานะคะแล้วพบกันที่คลับเซนทรัลบางนาค่ะ"
        self.assertLess(self.gap(CONFIRM.format("เซ็นทรัล บางนา"), heard), 3)
        self.assertLess(self.gap("สนใจไหมคะ", "สนใจมั้ยค่ะ"), 3)

    def test_digits_count_as_the_spoken_number(self):
        self.assertEqual(self.gap("วันพรุ่งนี้ ที่ สิบสาม พฤศจิกายน", "วันพรุ่งนี้ที่ 13 พฤศจิกายน"), 0)
        self.assertEqual(self.gap("ฟรี หนึ่ง ครั้ง", "ฟรี 1 ครั้ง"), 0)

    def test_english_words_and_voice_tags_are_ignored(self):
        expected = "<higher-pitch>ดิฉัน</higher-pitch> กวิณธิดา จาก Fitness First สำนักงานใหญ่ ค่ะ! [pause]"
        self.assertLess(self.gap(expected, "ดิฉัน กวินธิดา จาก ฟิตเนส เฟิร์ส สำนักงานใหญ่ ค่ะ"), 3)

    def test_text_without_thai_cannot_fail(self):
        self.assertEqual(verify.longest_gap("the promenade", "เดอะ พรอมานาด"), (0, ""))


class ProblemTest(unittest.TestCase):
    """verify.problem = คำที่หาย/เพี้ยน หรือพยางค์ที่พูดเกินมา (เสียง Ara บางครั้งพูดซ้ำหรือแทรกพยางค์)"""

    def size(self, expected: str, heard: str) -> int:
        return verify.problem(expected, heard)[0]

    def test_repeated_or_inserted_syllables_are_caught(self):
        self.assertGreaterEqual(self.size("เป็นวันนี้หรือพรุ่งนี้ดีคะ", "เป็นวันนี้นี้หรือพรุ่งนี้ดีค่ะ"), 3)
        self.assertGreaterEqual(self.size("ติดต่อพวกเราได้เสมอนะคะ", "ติดต่อพวกเราได้เสมอหน้านะคะ"), 3)
        self.assertGreaterEqual(self.size(CONFIRM.format("ชลบุรี"), "เวลาช่วงเย็นสาขาสาขาชลบุรีนะคะแล้วพบกันที่คลับชลบุรีค่ะ"), 3)

    def test_missing_words_still_count(self):
        self.assertGreaterEqual(self.size(CONFIRM.format("สยามพารากอน"), "เวลาช่วงเย็นสาขากลอนนะคะแล้วพบกันที่คลับกลอนค่ะ"), 3)

    def test_correct_reading_has_no_problem(self):
        self.assertLess(self.size(CONFIRM.format("เดอะมอลล์ บางกะปิ"), "เวลาช่วงเย็นสาขาเดอะมอลบางกะปินะคะแล้วพบกันที่คลับเดอะมอลบางกะปิค่ะ"), 3)

    def test_english_brand_heard_in_thai_is_not_an_inserted_word(self):
        # ข้อความมีคำอังกฤษ (Fitness First, Boditrax) → เสียงที่ถอดเป็นตัวไทยจะ "เกิน" เสมอ จึงไม่ตรวจพยางค์เกินในประโยคแบบนี้
        heard = "ดิฉัน กวินธิดา จาก ฟิตเนส เฟิร์ส สำนักงานใหญ่ ค่ะ"
        self.assertLess(self.size("ดิฉัน กวิณธิดา จาก Fitness First สำนักงานใหญ่ ค่ะ", heard), 3)

    def test_twenty_one_spoken_in_english_matches_however_it_is_transcribed(self):
        # สาขา "เทอร์มินอล ทเวนตี้วัน": ตัวถอดเสียงเขียนได้ทั้ง ทเวนตี้วัน / 21 / ยี่สิบเอ็ด — เคยทำให้สร้างเสียงใหม่ทิ้งทุกครั้ง
        expected = CONFIRM.format("เทอร์มินอล ทเวนตี้วัน")
        for heard_name in ("เทอร์มินอล ทเวนตี้วัน", "เทอร์มินอล 21", "เทอร์มินอล ยี่สิบเอ็ด"):
            self.assertLess(self.size(expected, CONFIRM.format(heard_name)), 3, heard_name)

    def test_transcriber_is_told_not_to_use_digits_or_latin(self):
        # "ทเวนตี้วัน" เคยถูกถอดเป็น "21" แล้วเทียบไม่ตรง ทำให้สร้างเสียงใหม่โดยไม่จำเป็น
        self.assertIn("เลขอารบิก", verify._PROMPT)
        self.assertIn("ตัวอักษรอังกฤษ", verify._PROMPT)


class EnsureVerifiedTest(unittest.IsolatedAsyncioTestCase):
    """tts.ensure_verified: สร้างเสียง (ใช้ได้ทันที) → ฟังทวน → อ่านไม่ตรงให้สร้างใหม่แล้วแทนไฟล์เดิม"""
    GOOD, BAD = b"\x01\x00" * 800, b"\x02\x00" * 800

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.audio: list[bytes] = []  # เสียงที่ Ara จะคืนตามลำดับ
        self.transcribed = 0
        for p in (mock.patch.object(config, "TTS_DIR", self.dir),
                  mock.patch.object(config, "TTS_PROVIDER", "ara"),
                  mock.patch.object(config, "OPENROUTER_API_KEY", "test-key-not-real"),
                  mock.patch.object(config, "PRONUNCIATIONS", {}),
                  mock.patch.object(config, "SPLIT_BEFORE", ["สามารถ"]),
                  mock.patch.object(config, "TTS_VERIFY", True),
                  mock.patch.object(config, "TTS_VERIFY_RETRIES", 2),
                  mock.patch.object(tts, "_ara_tts", self.fake_ara),
                  mock.patch.object(verify, "transcribe", self.fake_transcribe)):
            p.start()
            self.addCleanup(p.stop)

    async def fake_ara(self, text: str) -> bytes:
        self.sent = text
        return self.audio.pop(0)

    async def fake_transcribe(self, wav: bytes) -> str:
        self.transcribed += 1
        return "สาขาพารากอน" if self.GOOD[:8] in wav else "สาขากลอน"

    @staticmethod
    def pcm(path_no_ext: str) -> bytes:
        with wave.open(path_no_ext + ".wav") as w:
            return w.readframes(w.getnframes())

    async def test_good_audio_is_kept_and_checked_only_once(self):
        self.audio = [self.GOOD]
        path = await tts.ensure_verified("สาขา พารากอน")
        await tts.ensure_verified("สาขา พารากอน")
        self.assertEqual(self.pcm(path), self.GOOD)
        self.assertEqual(self.transcribed, 1)

    async def test_misread_audio_is_replaced_by_a_correct_take(self):
        self.audio = [self.BAD, self.BAD, self.GOOD]
        with self.assertLogs("tts", level="INFO"):
            path = await tts.ensure_verified("สาขา พารากอน")
        self.assertEqual(self.pcm(path), self.GOOD)
        self.assertEqual(self.audio, [])

    async def test_gives_up_after_the_retry_limit_and_does_not_loop_forever(self):
        self.audio = [self.BAD] * 5
        with self.assertLogs("tts", level="WARNING"):
            await tts.ensure_verified("สาขา พารากอน")
        self.assertEqual(len(self.audio), 2)  # ไฟล์แรก + ลองใหม่ 2 ครั้ง
        before = self.transcribed
        await tts.ensure_verified("สาขา พารากอน")
        self.assertEqual(self.transcribed, before)  # ไม่ตรวจซ้ำทุกสาย

    async def test_checker_failure_keeps_the_audio_and_never_raises(self):
        self.audio = [self.BAD]
        with mock.patch.object(verify, "transcribe", mock.AsyncMock(side_effect=RuntimeError("LLM ล่ม"))), \
                self.assertLogs("tts", level="WARNING"):
            path = await tts.ensure_verified("สาขา พารากอน")
        self.assertEqual(self.pcm(path), self.BAD)

    async def test_split_sentence_is_rejoined_with_the_corrected_part(self):
        # ท่อนที่สอง ("สามารถ...") อ่านผิดครั้งแรก — ไฟล์ที่ต่อแล้วต้องใช้เสียงท่อนที่แก้ ไม่ใช่ของเดิม
        self.audio = [self.GOOD, self.BAD, self.GOOD]
        with mock.patch.object(verify, "transcribe", self.transcribe_split), self.assertLogs("tts", level="INFO"):
            first = await tts.synthesize("คุณเพลงสามารถพารากอน")
            stale = self.pcm(first)
            path = await tts.ensure_verified("คุณเพลงสามารถพารากอน")
        self.assertEqual(path, first)
        self.assertIn(self.BAD[:8], stale)
        self.assertNotIn(self.BAD[:8], self.pcm(path))

    async def transcribe_split(self, wav: bytes) -> str:
        if self.BAD[:8] in wav:
            return "สามารถกลอน"
        return "คุณเพลง" if self.sent_first(wav) else "สามารถพารากอน"

    def sent_first(self, wav: bytes) -> bool:
        self._seen = getattr(self, "_seen", 0) + 1
        return self._seen == 1

    async def test_switch_off_means_no_checking(self):
        self.audio = [self.BAD]
        with mock.patch.object(config, "TTS_VERIFY", False):
            await tts.ensure_verified("สาขา พารากอน")
        self.assertEqual(self.transcribed, 0)

    async def test_orphan_markers_are_removed_with_their_audio(self):
        self.audio = [self.GOOD]
        path = await tts.ensure_verified("สาขา พารากอน")
        marker = Path(path + ".ok")
        self.assertTrue(marker.exists())
        self.assertEqual(tts.drop_orphan_markers(), 0)
        Path(path + ".wav").unlink()
        self.assertEqual(tts.drop_orphan_markers(), 1)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
