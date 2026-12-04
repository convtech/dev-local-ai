"""ภาษาของชื่อสาขาที่ AI พูด (BRANCH_NAME_LANG=th|en) — ลองเปลี่ยนเป็นอังกฤษได้โดยไม่แก้ไฟล์
ชื่อทั้งสองภาษาต้องอยู่ใน aliases เสมอ เพื่อให้จับคำตอบลูกค้าได้ไม่ว่าลูกค้าพูดไทยหรืออังกฤษ"""
import copy
import json
import unittest
from datetime import date
from pathlib import Path

import booking
import brain
import config
import phonetic


def raw_branches() -> list[dict]:
    path = Path(config.__file__).with_name("branches.json")
    return json.loads(path.read_text(encoding="utf-8"))["branches"]


def has_thai(text: str) -> bool:
    return any("฀" <= ch <= "๿" for ch in text)


class ShippedNamesTest(unittest.TestCase):
    def test_every_branch_has_an_english_spoken_name(self):
        for b in raw_branches():
            self.assertTrue(b.get("name_en", "").strip(), b["id"])
            self.assertFalse(has_thai(b["name_en"]), f"{b['id']}: ชื่ออังกฤษต้องไม่มีตัวไทย (ตัวเลขเขียนเป็นคำ กัน TTS อ่านเลขเพี้ยน)")
            self.assertFalse(any(ch.isdigit() for ch in b["name_en"]), b["id"])

    def test_default_is_thai_because_it_was_measured_to_be_read_more_reliably(self):
        # วัดแล้ว: ชื่อไทยอ่านผิด 7% ชื่ออังกฤษ 25% (36 สาขา x 3 รอบ) — ค่าเริ่มต้นจึงเป็นไทย ลองอังกฤษด้วย BRANCH_NAME_LANG=en
        self.assertEqual(config.BRANCH_NAME_LANG, "th")
        for b in config.BRANCHES:
            self.assertTrue(has_thai(b["name"]), b["id"])


class ApplyNamesTest(unittest.TestCase):
    def apply(self, lang: str) -> list[dict]:
        return config.apply_branch_names(copy.deepcopy(raw_branches()), lang)

    def test_english_mode_speaks_english_and_keeps_thai_as_a_spoken_alias(self):
        for raw, b in zip(raw_branches(), self.apply("en")):
            self.assertEqual(b["name"], raw["name_en"], b["id"])
            self.assertIn(raw["name"], b["aliases"], b["id"])

    def test_thai_mode_speaks_thai_and_keeps_english_as_a_spoken_alias(self):
        for raw, b in zip(raw_branches(), self.apply("th")):
            self.assertEqual(b["name"], raw["name"], b["id"])
            self.assertIn(raw["name_en"], b["aliases"], b["id"])

    def test_full_clarifying_name_is_only_used_in_thai_mode(self):
        th = {b["id"]: b for b in self.apply("th")}
        en = {b["id"]: b for b in self.apply("en")}
        self.assertEqual(th["centralplaza_udonthani"]["clarify_name"], "เซ็นทรัล อุดรธานี")
        for b in en.values():
            self.assertNotIn("clarify_name", b, b["id"])  # โหมดอังกฤษพูดชื่ออังกฤษทั้งประโยค ห้ามมีชื่อไทยปน

    def test_no_alias_is_shared_between_branches_in_either_language(self):
        for lang in ("th", "en"):
            seen: dict[str, str] = {}
            for b in self.apply(lang):
                for a in (b["name"], *b["aliases"]):
                    key = a.strip().lower()
                    if key in seen:
                        self.assertEqual(seen[key], b["id"], f"{lang}: {a!r} ซ้ำระหว่าง {seen[key]} กับ {b['id']}")
                    seen[key] = b["id"]

    def test_unknown_language_is_rejected(self):
        with self.assertRaises(ValueError):
            config.apply_branch_names(copy.deepcopy(raw_branches()), "fr")

    def test_branch_without_an_english_name_keeps_the_thai_one(self):
        branches = copy.deepcopy(raw_branches())
        del branches[0]["name_en"]
        out = config.apply_branch_names(branches, "en")
        self.assertEqual(out[0]["name"], raw_branches()[0]["name"])


class SpokenSentencesTest(unittest.TestCase):
    """ประโยคที่ AI พูดใช้ชื่อตามภาษาที่เลือก (ใช้ config.BRANCH_BY_ID เหมือนโปรแกรมจริง)"""

    def setUp(self):
        from unittest import mock
        by_id = {b["id"]: b for b in config.apply_branch_names(copy.deepcopy(raw_branches()), "en")}
        for p in (mock.patch.object(config, "BRANCHES", list(by_id.values())), mock.patch.object(config, "BRANCH_BY_ID", by_id)):
            p.start()
            self.addCleanup(p.stop)

    def test_confirmation_sentence_uses_the_english_name(self):
        text = booking.confirm_text("คุณเพลง", "centralplaza_rama3", "tomorrow", date(2026, 11, 13), "evening")
        self.assertIn("สาขา central rama three นะคะ", text)
        self.assertIn("แล้วพบกันที่คลับ central rama three ค่ะ", text)

    def test_clarifying_question_uses_the_english_names(self):
        text = phonetic.clarify_text(["centralplaza_rama3", "the_promenade"], config.BRANCH_BY_ID)
        self.assertEqual(text, "ขออภัยค่ะ ลูกค้าหมายถึง central rama three หรือ the promenade คะ")

    def test_callers_can_still_answer_in_thai_in_english_mode(self):
        # ชื่อไทยยังอยู่ใน aliases ที่ส่งให้ AI → ลูกค้าตอบไทยได้
        options = brain.options(brain.STAGE_BRANCH)["centralplaza_rama3"]
        self.assertIn("central rama three", options)
        self.assertIn("เซ็นทรัล พระราม สาม", options)

    def test_thai_speech_still_matches_by_sound_in_english_mode(self):
        self.assertEqual(phonetic.pick_branch("สาขา พรมานาถ", "centralplaza_rama3", config.BRANCHES), "the_promenade")
        self.assertEqual(phonetic.alternatives("พระรามสามครับ", "centralplaza_rama3", config.BRANCHES), [])


if __name__ == "__main__":
    unittest.main()
