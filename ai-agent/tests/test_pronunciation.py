"""แก้คำที่เสียง TTS อ่านผิด (pronunciations.json) — ข้อความสคริปต์ในโค้ดยังเป็นคำเดิม เปลี่ยนเฉพาะข้อความที่ส่งให้ TTS"""
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import booking
import config
import main
import tts


class SpeakableTest(unittest.TestCase):
    def test_replaces_words_tts_reads_wrong(self):
        with mock.patch.object(config, "PRONUNCIATIONS", {"สามารถ": "สามาด"}):
            self.assertEqual(tts.speakable("คุณเพลงสามารถยืนยันนัด"), "คุณเพลงสามาดยืนยันนัด")

    def test_every_occurrence_is_replaced(self):
        with mock.patch.object(config, "PRONUNCIATIONS", {"สามารถ": "สามาด"}):
            self.assertEqual(tts.speakable("สามารถ สามารถ"), "สามาด สามาด")

    def test_longest_match_wins(self):
        with mock.patch.object(config, "PRONUNCIATIONS", {"อยาก": "ยาก", "เลยอยากชวน": "เลย อยากชวน"}):
            self.assertEqual(tts.speakable("มาแรงเลยอยากชวนคุณ"), "มาแรงเลย อยากชวนคุณ")

    def test_replacement_is_not_replaced_again(self):
        # ผลที่แทนแล้วมีคำในรายการ ("อยาก") ต้องไม่ถูกแทนซ้ำเป็นทอดๆ
        with mock.patch.object(config, "PRONUNCIATIONS", {"อยาก": "ยาก", "เลยอยากชวน": "เลย อยากชวน"}):
            self.assertIn("อยากชวน", tts.speakable("เลยอยากชวน"))

    def test_no_rules_or_no_match_keeps_text(self):
        with mock.patch.object(config, "PRONUNCIATIONS", {}):
            self.assertEqual(tts.speakable("ขอบคุณค่ะ"), "ขอบคุณค่ะ")
        with mock.patch.object(config, "PRONUNCIATIONS", {"สามารถ": "สามาด"}):
            self.assertEqual(tts.speakable(""), "")


class ShippedRulesTest(unittest.TestCase):
    def test_known_fixes_from_real_calls(self):
        # จากการโทรจริง: "เลยอยากชวน" ถูกอ่านเป็น "เลยยะชวน" — แบบที่ผู้ใช้เลือกหลังฟังตัวอย่างคือ A1 "มาแรง เลย อยากชวน"
        self.assertEqual(config.PRONUNCIATIONS["มาแรงเลยอยากชวน"], "มาแรง เลย อยากชวน")

    def test_confirm_sentence_keeps_original_wording(self):
        # ผู้ใช้เลือก B0 (อ่าน "สามารถ" ตามเดิม ไม่แก้คำอ่าน)
        self.assertNotIn("สามารถ", config.PRONUNCIATIONS)
        confirm = booking.confirm_text("คุณเพลง", "central_northville", "tomorrow", date(2026, 11, 10), "evening")
        self.assertEqual(tts.speakable(confirm), confirm)

    def test_opening_sentence_reaches_tts_with_the_chosen_variant(self):
        spoken = tts.speakable(main.intro_text("คุณเพลง"))
        self.assertIn("ช่วงนี้เทรนด์รักสุขภาพกำลังมาแรง เลย อยากชวนคุณเพลงมาฟิตหุ่นด้วยกันค่ะ", spoken)
        self.assertNotIn("เลยอยากชวน", spoken)

    def test_opening_matches_the_r2_sample_the_user_picked(self):
        # R2 = ประโยคเปิดสาย + ประโยคเสนอสิทธิ์ เป็นเสียงเดียวต่อเนื่อง คั่นด้วยการขึ้นบรรทัดเดียว (ไม่เว้นย่อหน้า) + "!" ท้ายคำทักทายและท้ายประโยคชวน
        with mock.patch.object(config, "BRAND_NAME", "Fitness First"), mock.patch.object(config, "AGENT_NAME", "กวิณธิดา"):
            spoken = tts.speakable(main.opening_text("คุณเพลง"))
        self.assertEqual(
            spoken,
            "สวัสดีค่ะ คุณเพลง!\nดิฉัน กวิณธิดา จาก Fitness First สำนักงานใหญ่ ค่ะ\n"
            "ช่วงนี้เทรนด์รักสุขภาพกำลังมาแรง เลย อยากชวนคุณเพลงมาฟิตหุ่นด้วยกันค่ะ!\n"
            "จากที่ลูกค้าลงทะเบียนรับสิทธิ์เข้ามา ตอนนี้เรามีสิทธิ์ทดลองออกกำลังกายพร้อมเทรนเนอร์ส่วนตัวฟรี หนึ่ง ครั้ง "
            "คุณเพลงสนใจไหมคะ",
        )

    def test_no_blank_line_paragraph_breaks_remain_in_the_opening(self):
        self.assertNotIn("\n\n", tts.speakable(main.opening_text("คุณเพลง")))

    def test_delivery_rules_never_add_or_remove_spoken_words(self):
        # กฎปรับน้ำเสียงเปลี่ยนได้เฉพาะ เว้นวรรค ย่อหน้า และ ! ? , — คำที่พูดต้องเหมือนสคริปต์ทุกคำ
        def words_only(text: str) -> str:
            return "".join(ch for ch in text if not ch.isspace() and ch not in "!?,.")

        sentences = [
            main.intro_text("คุณเพลง"), main.offer_text("คุณเพลง"), main.opening_text("คุณเพลง"), main.invite_text("คุณเพลง"),
            main.Q_FOCUS, main.Q_BRANCH, main.Q_DAY, main.Q_PERIOD, main.THANKS, main.BYE_DECLINED,
            booking.confirm_text("คุณเพลง", "central_northville", "tomorrow", date(2026, 11, 10), "evening"),
        ]
        for sentence in sentences:
            self.assertEqual(words_only(tts.speakable(sentence)), words_only(sentence), sentence[:30])

    def test_offer_sentence_is_not_restyled_yet(self):
        offer = main.offer_text("คุณเพลง")
        self.assertEqual(tts.speakable(offer), offer)

    def test_rules_are_non_empty_text(self):
        for word, spoken in config.PRONUNCIATIONS.items():
            self.assertTrue(word.strip() and spoken.strip(), word)

    def test_script_text_itself_is_unchanged(self):
        # การแก้คำอ่านต้องไม่เปลี่ยนข้อความของสคริปต์ (ที่บันทึก/แสดง/ทดสอบความตรงกับชีต)
        self.assertIn("เลยอยากชวนคุณสมชาย", main.intro_text("คุณสมชาย"))


class SynthesizeUsesSpokenTextTest(unittest.IsolatedAsyncioTestCase):
    async def test_tts_receives_corrected_text(self):
        sent = []

        async def fake_edge(text, allow_fallback=True):
            sent.append(text)
            return b"\x00\x00" * 100

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(config, "TTS_DIR", Path(tmp)), \
                mock.patch.object(config, "TTS_PROVIDER", "edge"), \
                mock.patch.object(config, "PRONUNCIATIONS", {"สามารถ": "สามาด"}), \
                mock.patch.object(tts, "_edge_tts", fake_edge):
            await tts.synthesize("คุณเพลงสามารถยืนยันนัด")
        self.assertEqual(sent, ["คุณเพลงสามาดยืนยันนัด"])

    async def test_changing_a_rule_does_not_reuse_old_audio(self):
        # cache ผูกกับข้อความที่ส่งให้ TTS — แก้คำอ่านแล้วต้องได้เสียงใหม่ ไม่ใช้ไฟล์เสียงที่อ่านผิดเดิม
        calls = []

        async def fake_edge(text, allow_fallback=True):
            calls.append(text)
            return b"\x00\x00" * 100

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(config, "TTS_DIR", Path(tmp)), \
                mock.patch.object(config, "TTS_PROVIDER", "edge"), \
                mock.patch.object(tts, "_edge_tts", fake_edge):
            with mock.patch.object(config, "PRONUNCIATIONS", {}):
                await tts.synthesize("สามารถ")
            with mock.patch.object(config, "PRONUNCIATIONS", {"สามารถ": "สามาด"}):
                await tts.synthesize("สามารถ")
        self.assertEqual(calls, ["สามารถ", "สามาด"])


if __name__ == "__main__":
    unittest.main()
