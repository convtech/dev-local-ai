import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import leads

# ข้อมูลปลอมทั้งหมด
PHONE = "0800000001"
NAME = "สมชาย ทดสอบ"


class DbTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        patcher = mock.patch.object(config, "DB_PATH", self.tmp / "data" / "fitness.db")
        patcher.start()
        self.addCleanup(patcher.stop)

    def rows(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        conn = sqlite3.connect(config.DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()


class PhoneTest(unittest.TestCase):
    def test_normalize(self):
        cases = {
            "0812345678": "0812345678",
            "081-234-5678": "0812345678",
            " 081 234 5678 ": "0812345678",
            "+66 81-234-5678": "0812345678",
            "66812345678": "0812345678",
            "0066812345678": "0812345678",
            "021234567": "021234567",
            "1500": "1500",
            "": "",
            "abc": "",
        }
        for raw, expected in cases.items():
            self.assertEqual(leads.normalize_phone(raw), expected, raw)

    def test_normalize_none(self):
        self.assertEqual(leads.normalize_phone(None), "")

    def test_is_valid(self):
        for ok in ("0812345678", "021234567", "1500", "1501", "123", "1" * 15):
            self.assertTrue(leads.is_valid_phone(ok), ok)
        for bad in ("", "12", "08123abcde", "1" * 16):
            self.assertFalse(leads.is_valid_phone(bad), bad)


class CallNameTest(unittest.TestCase):
    def test_adds_khun(self):
        self.assertEqual(leads.Lead(1, PHONE, "สมชาย", "").call_name(), "คุณสมชาย")

    def test_keeps_existing_khun(self):
        self.assertEqual(leads.Lead(1, PHONE, "คุณสมหญิง", "").call_name(), "คุณสมหญิง")

    def test_spoken_name_wins(self):
        self.assertEqual(leads.Lead(1, PHONE, "Pawinee", "ปวีณี").call_name(), "คุณปวีณี")


class LeadTest(DbTestCase):
    def test_find_missing(self):
        self.assertIsNone(leads.find_lead(PHONE))

    def test_find_by_any_phone_format(self):
        leads.upsert_lead("+66 80-000-0001", NAME)
        for raw in (PHONE, "080-000-0001", "66800000001"):
            lead = leads.find_lead(raw)
            self.assertIsNotNone(lead, raw)
            self.assertEqual((lead.phone, lead.name), (PHONE, NAME))

    def test_upsert_same_phone_updates_not_duplicates(self):
        first = leads.upsert_lead(PHONE, "ชื่อเก่า")
        second = leads.upsert_lead("080-000-0001", "ชื่อใหม่", "สะกดเสียง")
        self.assertEqual(first.id, second.id)
        self.assertEqual(len(leads.list_leads()), 1)
        self.assertEqual((leads.find_lead(PHONE).name, leads.find_lead(PHONE).spoken_name), ("ชื่อใหม่", "สะกดเสียง"))

    def test_internal_extension_numbers_are_leads_too(self):
        leads.upsert_lead("1500", "เพลง")
        leads.upsert_lead("1501", "ตัน")
        self.assertEqual(leads.find_lead("1500").call_name(), "คุณเพลง")
        self.assertEqual(leads.find_lead("1501").call_name(), "คุณตัน")
        self.assertIsNone(leads.find_lead("1502"))

    def test_upsert_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            leads.upsert_lead("12", NAME)
        with self.assertRaises(ValueError):
            leads.upsert_lead(PHONE, "   ")

    def test_quotes_in_name_are_data_not_sql(self):
        evil = "O'Brien\"); DROP TABLE leads;--"
        leads.upsert_lead(PHONE, evil)
        self.assertEqual(leads.find_lead(PHONE).name, evil)
        self.assertEqual(len(leads.list_leads()), 1)

    def test_new_lead_defaults(self):
        leads.upsert_lead(PHONE, NAME)
        row = leads.list_leads()[0]
        self.assertEqual((row["status"], row["call_count"], row["last_call_at"]), ("pending", 0, None))

    @unittest.skipIf(os.name == "nt", "สิทธิ์ไฟล์แบบ POSIX ใช้ไม่ได้บน Windows")
    def test_db_file_owner_only(self):
        leads.upsert_lead(PHONE, NAME)
        self.assertEqual(os.stat(config.DB_PATH).st_mode & 0o777, 0o600)


class ImportCsvTest(DbTestCase):
    def write(self, text: str) -> Path:
        path = self.tmp / "leads.csv"
        path.write_text(text, encoding="utf-8-sig")  # Excel บันทึก UTF-8 พร้อม BOM
        return path

    def test_imports_and_reports_bad_rows(self):
        path = self.write(
            "phone,name,spoken_name\n"
            f"{PHONE},{NAME},\n"
            "+66 80-000-0002,Somying Test,สมหญิง\n"
            "12,เบอร์สั้น,\n"
            "0800000003,,\n"
        )
        count, errors = leads.import_csv(path)
        self.assertEqual(count, 2)
        self.assertEqual(len(errors), 2)
        self.assertIn("แถว 4", errors[0])
        self.assertIn("แถว 5", errors[1])
        self.assertEqual(leads.find_lead("0800000002").call_name(), "คุณสมหญิง")

    def test_reimport_updates(self):
        leads.import_csv(self.write(f"phone,name\n{PHONE},ชื่อเก่า\n"))
        leads.import_csv(self.write(f"phone,name\n{PHONE},ชื่อใหม่\n"))
        self.assertEqual([r["name"] for r in leads.list_leads()], ["ชื่อใหม่"])

    def test_missing_columns(self):
        with self.assertRaises(ValueError) as ctx:
            leads.import_csv(self.write("tel,fullname\n0800000001,x\n"))
        self.assertIn("phone", str(ctx.exception))

    def test_missing_file(self):
        with self.assertRaises(OSError):
            leads.import_csv(self.tmp / "nope.csv")


class SaveCallTest(DbTestCase):
    def setUp(self):
        super().setUp()
        self.lead = leads.upsert_lead(PHONE, NAME)

    def save(self, call_id: str, result: str, **kw) -> bool:
        return leads.save_call(call_id, kw.pop("phone", PHONE), "2026-11-04T14:00:00+07:00", result, **kw)

    def test_confirmed_updates_lead(self):
        self.assertTrue(self.save("c1", leads.RESULT_CONFIRMED, interest="boditrax", branch="central_world",
                                  visit_date="2026-11-05", period="evening"))
        lead = leads.list_leads()[0]
        self.assertEqual((lead["status"], lead["call_count"]), ("appointed", 1))
        self.assertIsNotNone(lead["last_call_at"])
        call = self.rows("SELECT * FROM calls")[0]
        self.assertEqual((call["lead_id"], call["interest"], call["branch"], call["visit_date"], call["period"]),
                         (self.lead.id, "boditrax", "central_world", "2026-11-05", "evening"))

    def test_duplicate_call_id_ignored(self):
        self.assertTrue(self.save("c1", leads.RESULT_CALLBACK, reason="hangup"))
        self.assertFalse(self.save("c1", leads.RESULT_CONFIRMED))
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM calls")[0]["n"], 1)
        self.assertEqual(leads.list_leads()[0]["call_count"], 1)
        self.assertEqual(leads.list_leads()[0]["status"], "callback")

    def test_phone_format_matches_lead(self):
        self.save("c1", leads.RESULT_DECLINED, phone="+66 80-000-0001")
        self.assertEqual(self.rows("SELECT lead_id, phone FROM calls")[0]["phone"], PHONE)
        self.assertEqual(self.rows("SELECT lead_id FROM calls")[0]["lead_id"], self.lead.id)

    def test_unknown_phone_saved_without_lead(self):
        self.save("c1", leads.RESULT_CALLBACK, phone="0899999999", reason="not_heard")
        call = self.rows("SELECT * FROM calls")[0]
        self.assertIsNone(call["lead_id"])
        self.assertEqual((call["phone"], call["reason"]), ("0899999999", "not_heard"))
        self.assertEqual(leads.list_leads()[0]["call_count"], 0)

    def test_unknown_result_rejected(self):
        with self.assertRaises((KeyError, sqlite3.IntegrityError)):
            self.save("c1", "maybe")

    def test_appointments_view_only_confirmed(self):
        self.save("c1", leads.RESULT_CALLBACK, reason="hangup")
        self.save("c2", leads.RESULT_CONFIRMED, branch="central_world", visit_date="2026-11-05", period="morning")
        rows = leads.list_appointments()
        self.assertEqual([(r["call_id"], r["name"], r["branch"]) for r in rows], [("c2", NAME, "central_world")])

    def test_callbacks_only_latest_state(self):
        other = leads.upsert_lead("0800000002", "สมหญิง ทดสอบ")
        self.save("c1", leads.RESULT_CALLBACK, reason="unclear", interest="fun_class")
        leads.save_call("c2", other.phone, "2026-11-04T14:00:00+07:00", leads.RESULT_CALLBACK, "hangup")
        self.assertEqual([r["name"] for r in leads.list_callbacks()], [NAME, "สมหญิง ทดสอบ"])
        self.save("c3", leads.RESULT_CONFIRMED)  # โทรกลับแล้วยืนยันนัด → ไม่ต้องโทรกลับอีก
        self.assertEqual([r["name"] for r in leads.list_callbacks()], ["สมหญิง ทดสอบ"])
        self.assertEqual(leads.list_leads()[0]["call_count"], 2)


if __name__ == "__main__":
    unittest.main()
