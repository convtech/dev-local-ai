"""เบอร์ทดสอบ 5600 ใน dialplan: ข้ามขั้นแรกๆ เริ่มที่คำถามสาขา — ตรวจข้อความไฟล์ dialplan ที่ติดตั้งจริง และการอ่านตัวแปรของ handle_booking"""
import re
import unittest
from pathlib import Path
from unittest import mock

import leads
import main

ROOT = Path(__file__).resolve().parents[2]


def block(text: str, exten: str) -> str:
    """บรรทัดของ extension หนึ่งตัว (จาก exten => X จนถึง exten => ถัดไป)"""
    m = re.search(rf"^exten => {exten},1,.*?(?=^exten =>|^\[|\Z)", text, re.S | re.M)
    assert m, f"ไม่พบ exten {exten}"
    return m.group(0)


class DialplanTest(unittest.TestCase):
    def test_production_dialplan_has_the_branch_start_test_number(self):
        text = (ROOT / "deploy" / "extensions_fitness_ai.conf").read_text(encoding="utf-8")
        b = block(text, "5600")
        self.assertIn("Set(__AI_START=branch)", b)
        self.assertIn("Set(__AI_CALLEE=5500)", b)  # ใช้รายชื่อของ 5500 ทักชื่อ ไม่ต้องมีลูกค้าเบอร์ 5600
        self.assertIn("AGI(agi://127.0.0.1:4574/booking)", b)
        # ต้องอยู่ก่อน _X. (pattern จับเบอร์ใดก็ได้) ไม่งั้น 5600 ถูกจับเป็นลูกค้าทั่วไป
        self.assertLess(text.index("exten => 5600"), text.index("exten => _X."))

    def test_dev_dialplan_has_it_too(self):
        text = (ROOT / "dev" / "asterisk" / "extensions.conf").read_text(encoding="utf-8")
        self.assertIn("Set(__AI_START=branch)", block(text, "5600"))

    def test_normal_numbers_do_not_set_a_start(self):
        text = (ROOT / "deploy" / "extensions_fitness_ai.conf").read_text(encoding="utf-8")
        self.assertNotIn("AI_START", block(text, "_X."))


class HandleBookingStartTest(unittest.IsolatedAsyncioTestCase):
    async def run_booking(self, variables: dict):
        calls = []

        class FakeAGI:
            env = {"agi_uniqueid": "x"}

            async def get_variable(self, name):
                return variables.get(name, "")

        class FakeCall:
            def __init__(self, agi, callee, lead, start=""):
                calls.append((callee, start))

            async def run(self):
                return None

        with mock.patch.object(main, "Call", FakeCall), mock.patch.object(leads, "find_lead", lambda callee: None):
            await main.handle_booking(FakeAGI())
        return calls

    async def test_ai_start_variable_is_passed_to_the_call(self):
        self.assertEqual(await self.run_booking({"AI_CALLEE": "5500", "AI_START": "branch"}), [("5500", "branch")])

    async def test_no_variable_means_a_normal_call(self):
        self.assertEqual(await self.run_booking({"AI_CALLEE": "0812345678"}), [("0812345678", "")])

    async def test_unknown_start_value_is_ignored(self):
        self.assertEqual(await self.run_booking({"AI_CALLEE": "5500", "AI_START": "nonsense"}), [("5500", "")])


if __name__ == "__main__":
    unittest.main()
