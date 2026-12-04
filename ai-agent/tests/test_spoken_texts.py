"""Golden test: ทุกประโยคที่ AI พูดกับลูกค้าและทุก prompt ที่ส่งให้ LLM ต้องเหมือนเดิมทุกตัวอักษร
(เสียง TTS cache ผูกกับข้อความ — เปลี่ยนแม้ช่องว่างเดียวต้องสร้างเสียงใหม่เสียเครดิต)
fixture อยู่ที่ tests/fixtures/spoken_texts.json — สร้างจากโค้ดก่อนย้ายข้อความไป JSON ห้ามแก้มือ"""
import copy
import json
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import booking
import brain
import config
import main
import phonetic

FIXTURE = Path(__file__).with_name("fixtures") / "spoken_texts.json"

# ค่าที่ผลลัพธ์ขึ้นกับ env ของเครื่อง — ตรึงไว้ให้ผลเหมือนกันทุกเครื่อง
BRAND = "Fitness First"
AGENT_NAMES = {"empty": "", "set": "น้องทดสอบ"}
CUSTOMER_NAMES = ("คุณสมชาย", "คุณลูกค้า")
DATES = (date(2026, 11, 1), date(2026, 11, 21), date(2026, 12, 31))
SAMPLE_QUESTION = "ตัวอย่างคำถามที่ AI เพิ่งถามลูกค้าคะ"
STAGES = (brain.STAGE_INTEREST, brain.STAGE_FOCUS, brain.STAGE_BRANCH,
          brain.STAGE_DAY, brain.STAGE_PERIOD, brain.STAGE_CONFIRM)


def _fixed_branches() -> list[dict]:
    """สาขาจาก branches.json ด้วยชื่อไทย (ไม่ขึ้นกับ BRANCH_NAME_LANG ของเครื่อง)"""
    path = Path(config.__file__).with_name("branches.json")
    raw = json.loads(path.read_text(encoding="utf-8"))["branches"]
    return config.apply_branch_names(copy.deepcopy(raw), "th")


def collect() -> dict[str, str]:
    """ทุกข้อความที่ผู้โทรหรือ AI ได้รับ: คีย์ = ชื่ออธิบายสิ่งที่เรียก, ค่า = ข้อความ"""
    branches = _fixed_branches()
    by_id = {b["id"]: b for b in branches}
    out: dict[str, str] = {}
    with (mock.patch.object(config, "BRAND_NAME", BRAND),
          mock.patch.object(config, "AGENT_NAME", ""),
          mock.patch.object(config, "BRANCHES", branches),
          mock.patch.object(config, "BRANCH_BY_ID", by_id)):
        for key in ("Q_FOCUS", "Q_BRANCH", "Q_DAY", "Q_PERIOD", "THANKS", "BYE_DECLINED", "CLARIFY",
                    "NOT_HEARD", "ASK_AGAIN", "GIVE_UP", "SYSTEM_ERROR", "HOLD", "BRANCH_REASK"):
            out[f"main.{key}"] = getattr(main, key)
        for period, text in main.PERIOD_PASSED.items():
            out[f"main.PERIOD_PASSED|{period}"] = text

        for label, agent in AGENT_NAMES.items():
            with mock.patch.object(config, "AGENT_NAME", agent):
                for name in CUSTOMER_NAMES:
                    for fn in ("intro_text", "offer_text", "opening_text", "invite_text"):
                        out[f"main.{fn}|agent={label}|{name}"] = getattr(main, fn)(name)

        for table in ("INTERESTS", "DAYS", "PERIODS"):
            for k, v in getattr(booking, table).items():
                out[f"booking.{table}|{k}"] = v

        for name in CUSTOMER_NAMES:
            for branch in branches:
                for day in booking.DAYS:
                    for period in booking.PERIODS:
                        for d in DATES:
                            out[f"confirm|{name}|{branch['id']}|{day}|{period}|{d.isoformat()}"] = \
                                booking.confirm_text(name, branch["id"], day, d, period)

        only_two = [b["id"] for b in branches[:2]]
        for stage in STAGES:
            out[f"brain._system_prompt|{stage}|only=None"] = brain._system_prompt(stage, SAMPLE_QUESTION)
            out[f"brain.options|{stage}"] = json.dumps(brain.options(stage), ensure_ascii=False)
        out["brain._system_prompt|branch|only=first_two"] = \
            brain._system_prompt(brain.STAGE_BRANCH, SAMPLE_QUESTION, only_two)
        out["brain.options|branch|only=first_two"] = \
            json.dumps(brain.options(brain.STAGE_BRANCH, only_two), ensure_ascii=False)

        ids = [b["id"] for b in branches]
        out["phonetic.clarify_text|2_branches"] = phonetic.clarify_text(ids[:2], by_id)
        out["phonetic.clarify_text|3_branches"] = phonetic.clarify_text(ids[:3], by_id)
    return out


class GoldenSpokenTextsTest(unittest.TestCase):
    def test_every_spoken_text_is_unchanged(self):
        expected = json.loads(FIXTURE.read_text(encoding="utf-8"))
        actual = collect()
        self.assertEqual(sorted(actual), sorted(expected), "ชุดคีย์ไม่ตรงกับ fixture")
        for key, text in expected.items():
            with self.subTest(key=key):
                self.assertEqual(actual[key], text)


if __name__ == "__main__":
    unittest.main()
