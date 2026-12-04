"""branch_report.py: อ่านล็อกของสายทดสอบสาขา (โทร 5600 ตามใบรายการ) แล้วตัดเกรดทีละสาย
fixture ใช้รหัสสายสมมุติและบรรทัดล็อกรูปแบบเดียวกับของจริง (มี prefix ของ journald ในบางบรรทัด)"""
import csv
import tempfile
import unittest
from pathlib import Path

import brain
import branch_report
import config
from branch_report import CallResult


def answer(call_id: str, transcript_repr: str, branch: str, declined: bool = False) -> str:
    return f"2026-11-13 16:09:01,123 INFO main: [{call_id}] branch: {transcript_repr} → {branch} declined={declined}"


def think(call_id: str, secs: float, held: bool = False) -> str:
    return f"2026-11-13 16:09:01,100 INFO main: [{call_id}] branch: AI คิด {secs} วิ{' (พูดขอเวลา)' if held else ''}"


def capped(call_id: str, turn: int = 1, part: int = 1) -> str:
    return (f"2026-11-13 16:08:50,000 INFO main: [{call_id}] รอบ {turn} ช่วง {part}: "
            "อัด 8.0 วิ (ไฟล์ 8.0 วิ) peak=9000 rms=800 หยุดเพราะ result=1 (timeout)")


def plain(text: str, picked: str) -> str:
    return f"Nov 13 16:09:01 host python[123]: 2026-11-13 16:09:01,090 INFO brain: สาขา: ถอดเสียงล้วนได้ {text!r} — AI เลือก {picked}"


def asked_line(call_id: str, *candidates: str) -> str:
    return f"2026-11-13 16:09:02,000 INFO main: [{call_id}] ถามย้ำสาขา: {','.join(candidates)}"


def reask_line(call_id: str) -> str:
    return f"2026-11-13 16:09:02,500 INFO main: [{call_id}] ถามสาขาใหม่แบบเปิด: เสียงล้วน 'x' ไม่สนับสนุน the_promenade"


def call(answers, asked=False, think_secs=(2.0,), capped_recordings=0, call_id="1790000000.1", heard=()):
    return CallResult(call_id=call_id, heard=list(heard), answers=list(answers), asked=asked,
                      think_secs=list(think_secs), capped_recordings=capped_recordings)


EXPECTED = [
    (1, "the_promenade", "เดอะ พรอมมินาด"),
    (2, "mall_bangkhae", "เดอะ มอลล์ บางแค"),
]


class ParseLogTest(unittest.TestCase):
    def test_open_reask_line_sets_reasked_but_not_asked(self):
        lines = [think("1790000000.1", 2.0), answer("1790000000.1", "'x'", "club_39"), reask_line("1790000000.1"),
                 answer("1790000000.1", "'y'", "the_promenade")]
        (c,) = branch_report.parse_log(lines)
        self.assertTrue(c.reasked)
        self.assertFalse(c.asked)

    def test_open_reask_after_the_confirmation_is_ignored(self):
        lines = [answer("1790000000.1", "'x'", "club_39"), confirm("1790000000.1", True), reask_line("1790000000.1")]
        (c,) = branch_report.parse_log(lines)
        self.assertFalse(c.reasked)

    def test_summary_shows_the_open_reask_rate_without_affecting_pass_fail(self):
        a = call(["the_promenade"])
        b = call(["the_promenade"], call_id="1790000000.2")
        b.reasked = True
        base = branch_report.report([a, b], EXPECTED)
        self.assertIn("- ถามสาขาใหม่แบบเปิด 1/2 สาย (50%)", base)
        plain_report = branch_report.report([call(["the_promenade"]), call(["the_promenade"], call_id="1790000000.2")], EXPECTED)
        self.assertEqual([l for l in base.splitlines() if "เกณฑ์" in l or "ผลรวม" in l], [l for l in plain_report.splitlines() if "เกณฑ์" in l or "ผลรวม" in l])

    def test_parses_answers_asked_and_think_time(self):
        lines = [
            plain("อ๋อ พร้อม มา นาน", "the_promenade"),
            think("1790000000.1", 2.2),
            answer("1790000000.1", "'อ๋อ พร้อม มา นาน'", "the_promenade"),
            asked_line("1790000000.1", "the_promenade", "club_39"),
            think("1790000000.1", 2.0),
            answer("1790000000.1", "'เดอะ พรอมมินาด'", "the_promenade"),
        ]
        calls = branch_report.parse_log(lines)
        self.assertEqual(len(calls), 1)
        c = calls[0]
        self.assertEqual(c.call_id, "1790000000.1")
        self.assertEqual(c.answers, ["the_promenade", "the_promenade"])
        self.assertTrue(c.asked)
        self.assertEqual(c.heard, ["อ๋อ พร้อม มา นาน"])
        self.assertEqual(c.think_secs, [2.2, 2.0])
        self.assertEqual(c.transcripts, ["อ๋อ พร้อม มา นาน", "เดอะ พรอมมินาด"])

    def test_call_without_a_branch_answer_is_skipped(self):
        lines = [
            capped("1790000000.2"),
            "2026-11-13 16:09:05,000 INFO main: [1790000000.2] ผู้โทรวางสาย",
            think("1790000000.3", 1.5),
            answer("1790000000.3", "'ปิ่นเกล้า'", "centralplaza_pinklao"),
        ]
        calls = branch_report.parse_log(lines)
        self.assertEqual([c.call_id for c in calls], ["1790000000.3"])

    def test_calls_keep_the_order_they_first_appear(self):
        lines = [
            answer("1790000000.9", "'ก'", "a"),
            answer("1790000000.5", "'ข'", "b"),
            answer("1790000000.9", "'ค'", "c"),
        ]
        self.assertEqual([c.call_id for c in branch_report.parse_log(lines)], ["1790000000.9", "1790000000.5"])

    def test_transcript_with_quotes_is_parsed(self):
        # %r ของข้อความที่มี ' จะใช้ "..." ครอบแทน
        lines = [answer("1790000000.4", '''"เดอะ 'มอลล์' บางแค"''', "mall_bangkhae")]
        c = branch_report.parse_log(lines)[0]
        self.assertEqual(c.answers, ["mall_bangkhae"])
        self.assertEqual(c.transcripts, ["เดอะ 'มอลล์' บางแค"])

    def test_counts_capped_recordings(self):
        lines = [
            capped("1790000000.6", turn=1, part=1),
            capped("1790000000.6", turn=1, part=2),
            answer("1790000000.6", "'บางแค'", "mall_bangkhae"),
        ]
        self.assertEqual(branch_report.parse_log(lines)[0].capped_recordings, 2)

    def test_recording_that_stopped_on_silence_is_not_capped(self):
        silent = capped("1790000000.6").replace("result=1 (timeout)", "result=0 (silence)")
        lines = [silent, answer("1790000000.6", "'บางแค'", "mall_bangkhae")]
        self.assertEqual(branch_report.parse_log(lines)[0].capped_recordings, 0)

    def test_plain_transcript_binds_to_the_next_answer_only(self):
        lines = [
            plain("บาง แค", "mall_bangkhae"),
            answer("1790000000.7", "'บางแค'", "mall_bangkhae"),
            answer("1790000000.8", "'ปิ่นเกล้า'", "centralplaza_pinklao"),
        ]
        first, second = branch_report.parse_log(lines)
        self.assertEqual(first.heard, ["บาง แค"])
        self.assertEqual(second.heard, [])

    def test_malformed_transcript_falls_back_to_raw_text(self):
        lines = ["main: [1790000000.1] branch: เดอะ 'มอลล์ → mall_bangkhae declined=False"]
        self.assertEqual(branch_report.parse_log(lines)[0].transcripts, ["เดอะ 'มอลล์"])


class UnansweredTest(unittest.TestCase):
    def test_timed_out_call_is_found_but_not_parsed_as_a_result(self):
        lines = [
            think("1790000000.1", 2.0),
            answer("1790000000.1", "'บางแค'", "mall_bangkhae"),
            think("1790000000.3", 9.0, held=True),  # LLM_TIMEOUT_SEC: ไม่มีบรรทัดคำตอบ
            capped("1790000000.4"),  # อัดแล้ววางสาย ไม่มี AI คิด = ไม่ใช่กรณีนี้
        ]
        self.assertEqual([c.call_id for c in branch_report.parse_log(lines)], ["1790000000.1"])
        un = branch_report.parse_unanswered(lines)
        self.assertEqual([(u.call_id, u.think_secs) for u in un], [("1790000000.3", [9.0])])

    def test_call_with_an_answer_is_never_unanswered(self):
        lines = [think("1.1", 2.0), answer("1.1", "'x'", "a")]
        self.assertEqual(branch_report.parse_unanswered(lines), [])

    def test_report_lists_unanswered_without_changing_grades_or_pass_line(self):
        calls = [call(["the_promenade"], think_secs=[1.0], call_id="1790000000.1"),
                 call(["mall_bangkhae"], think_secs=[2.0], call_id="1790000000.2")]
        base = branch_report.report(calls, EXPECTED)
        un = [branch_report.UnansweredCall("1790000000.3", [9.0])]
        text = branch_report.report(calls, EXPECTED, unanswered=un)
        self.assertIn("สายที่มีกิจกรรมสาขาแต่ไม่มีคำตอบ: 1", text)
        self.assertIn("1790000000.3", text)
        self.assertIn("คิด 9.0 วิ", text)
        self.assertIn("ผลรวม: ผ่าน", text)
        self.assertIn("มัธยฐาน 1.5", text)  # 9.0 ไม่เข้าสถิติ
        self.assertIn("สายที่มีกิจกรรมสาขาแต่ไม่มีคำตอบ: ไม่มี", base)

    def test_cli_shows_unanswered_call(self):
        import subprocess
        import sys
        log = "\n".join([think("1790000000.1", 2.0), answer("1790000000.1", "'บางแค'", "mall_bangkhae"),
                         think("1790000000.3", 9.0)]) + "\n"
        with tempfile.TemporaryDirectory() as d:
            csv_path = Path(d) / "list.csv"
            csv_path.write_text("order,branch_id,say\n1,mall_bangkhae,บางแค\n", encoding="utf-8")
            out = subprocess.run([sys.executable, branch_report.__file__, str(csv_path)], input=log.encode("utf-8"),
                                 capture_output=True, check=True).stdout.decode("utf-8")
        self.assertIn("สายที่มีกิจกรรมสาขาแต่ไม่มีคำตอบ: 1", out)
        self.assertIn("1790000000.3", out)


def confirm(call_id: str, yes: bool) -> str:
    verdict = "yes" if yes else "no"
    return f"2026-11-13 16:09:30,000 INFO main: [{call_id}] confirm: {'ใช่' if yes else 'ไม่ใช่'!r} → {verdict} declined=False"


class ConfirmRoundsTest(unittest.TestCase):
    """CONFIRM_ROUNDS=2: ลูกค้าตอบ "ไม่ใช่" ตอนทวน ระบบถามสาขาใหม่ — คำตอบรอบที่สองห้ามมาลบล้างสาขาผิดของรอบแรก"""

    ROUND_2 = [
        plain("คลับ สาม เก้า", "club_39"),
        think("1790000000.1", 2.0),
        answer("1790000000.1", "'พร้อมมินาด'", "club_39"),  # รอบแรกผิดโดยไม่ถาม
        confirm("1790000000.1", yes=False),
        plain("เดอะ พรอมมินาด", "the_promenade"),
        think("1790000000.1", 2.5),
        asked_line("1790000000.1", "the_promenade", "club_39"),
        answer("1790000000.1", "'เดอะ พรอมมินาด'", "the_promenade"),
        confirm("1790000000.1", yes=True),
    ]

    def test_round_two_does_not_hide_a_silent_wrong(self):
        c = branch_report.parse_log(self.ROUND_2)[0]
        self.assertEqual(c.answers, ["club_39"])
        self.assertEqual(c.transcripts, ["พร้อมมินาด"])
        self.assertEqual(c.heard, ["คลับ สาม เก้า"])
        self.assertEqual(c.think_secs, [2.0])
        self.assertFalse(c.asked)
        self.assertEqual(branch_report.grade(c, "the_promenade"), "ผิดเงียบ")
        text = branch_report.report([c], [(1, "the_promenade", "เดอะ พรอมมินาด")])
        self.assertIn("ผลรวม: ไม่ผ่าน", text)
        self.assertIn("ผิดเงียบ: 1", text)

    def test_round_two_plain_transcript_does_not_leak_into_the_next_call(self):
        lines = self.ROUND_2 + [answer("1790000000.2", "'บางแค'", "mall_bangkhae")]
        first, second = branch_report.parse_log(lines)
        self.assertEqual(second.heard, [])

    def test_clarified_then_correct_with_a_confirm_yes_is_unaffected(self):
        lines = [
            think("1790000000.1", 2.0),
            answer("1790000000.1", "'พรอม'", "club_39"),
            asked_line("1790000000.1", "club_39", "the_promenade"),
            think("1790000000.1", 2.0),
            answer("1790000000.1", "'เดอะ พรอมมินาด'", "the_promenade"),
            confirm("1790000000.1", yes=True),
        ]
        c = branch_report.parse_log(lines)[0]
        self.assertEqual(c.answers, ["club_39", "the_promenade"])
        self.assertTrue(c.asked)
        self.assertEqual(c.think_secs, [2.0, 2.0])
        self.assertEqual(branch_report.grade(c, "the_promenade"), "ถามย้ำแล้วถูก")

    def test_call_that_never_reaches_confirm_is_unaffected(self):
        lines = [think("1790000000.1", 2.0), answer("1790000000.1", "'x'", "club_39"),
                 think("1790000000.1", 3.0), answer("1790000000.1", "'y'", "the_promenade")]
        c = branch_report.parse_log(lines)[0]
        self.assertEqual(c.answers, ["club_39", "the_promenade"])
        self.assertEqual(c.think_secs, [2.0, 3.0])

    def test_confirm_of_another_call_does_not_cut_this_call(self):
        lines = [answer("1790000000.1", "'x'", "club_39"), confirm("1790000000.9", yes=False),
                 answer("1790000000.1", "'y'", "the_promenade")]
        self.assertEqual(branch_report.parse_log(lines)[0].answers, ["club_39", "the_promenade"])

    def test_round_two_timeout_is_not_listed_as_unanswered(self):
        lines = [answer("1790000000.1", "'x'", "club_39"), confirm("1790000000.1", yes=False),
                 think("1790000000.1", 9.0)]
        self.assertEqual(branch_report.parse_unanswered(lines), [])

    def test_confirm_stage_constant_matches_the_code(self):
        self.assertEqual(branch_report.STAGE_CONFIRM, brain.STAGE_CONFIRM)


class GradeTest(unittest.TestCase):
    def test_grades(self):
        expected = "centralplaza_grand_rama9"
        cases = {
            "ถูก": call([expected]),
            "ถามย้ำแล้วถูก": call(["club_39", expected], asked=True),
            "ผิดเงียบ": call(["club_39"]),
            "ถามย้ำแล้วยังผิด": call([expected, "club_39"], asked=True),
            "ไม่ชัด": call([brain.UNCLEAR, brain.UNCLEAR]),
        }
        for want, c in cases.items():
            self.assertEqual(branch_report.grade(c, expected), want, c)

    def test_final_branch_is_the_last_answer_that_is_not_unclear(self):
        c = call(["club_39", brain.UNCLEAR])
        self.assertEqual(branch_report.final_branch(c), "club_39")
        self.assertEqual(branch_report.grade(c, "club_39"), "ถูก")

    def test_unclear_only_call_is_unclear(self):
        c = call([brain.UNCLEAR])
        self.assertIsNone(branch_report.final_branch(c))
        self.assertEqual(branch_report.grade(c, "club_39"), "ไม่ชัด")

    def test_mirrored_constants_match_the_code(self):
        self.assertEqual(branch_report.UNCLEAR, brain.UNCLEAR)
        self.assertEqual(branch_report.STAGE_BRANCH, brain.STAGE_BRANCH)


class ReportTest(unittest.TestCase):
    def test_report_lists_call_ids_and_pass_line(self):
        good = [call(["the_promenade"], call_id="1790000000.1"),
                call(["mall_bangkhae"], call_id="1790000000.2")]
        text = branch_report.report(good, EXPECTED)
        for c in good:
            self.assertIn(c.call_id, text)
        self.assertIn("ผลรวม: ผ่าน", text)
        self.assertNotIn("ผลรวม: ไม่ผ่าน", text)

        bad = [call(["the_promenade"], call_id="1790000000.1"),
               call(["club_39"], call_id="1790000000.2")]
        text = branch_report.report(bad, EXPECTED)
        self.assertIn("ผลรวม: ไม่ผ่าน", text)
        self.assertIn("ผิดเงียบ: 1", text)
        self.assertIn("คาด mall_bangkhae", text)

    def test_too_many_clarifications_fails(self):
        calls = [call(["the_promenade"], call_id="1.1"),
                 call(["a", "mall_bangkhae"], asked=True, call_id="1.2")]
        text = branch_report.report(calls, EXPECTED)
        self.assertIn("ผลรวม: ไม่ผ่าน", text)  # 1/2 = 50% > เกณฑ์

    def test_slow_thinking_fails(self):
        calls = [call(["the_promenade"], think_secs=[3.5], call_id="1.1"),
                 call(["mall_bangkhae"], think_secs=[3.2], call_id="1.2")]
        self.assertIn("ผลรวม: ไม่ผ่าน", branch_report.report(calls, EXPECTED))

    def test_no_calls_is_not_a_pass(self):
        text = branch_report.report([], EXPECTED)
        self.assertIn("ผลรวม: ไม่ผ่าน", text)
        self.assertIn("ยังไม่ได้ทดสอบ", text)

    def test_extra_calls_are_reported_not_matched(self):
        calls = [call(["the_promenade"], call_id="1790000000.1"),
                 call(["mall_bangkhae"], call_id="1790000000.2"),
                 call(["club_39"], call_id="1790000000.3")]
        text = branch_report.report(calls, EXPECTED)
        self.assertIn("เกินรายการ", text)
        self.assertIn("1790000000.3", text)
        self.assertIn("ผลรวม: ผ่าน", text)  # สายเกินไม่ถูกเอาไปตัดเกรด

    def test_rows_not_tested_yet_are_listed(self):
        text = branch_report.report([call(["the_promenade"])], EXPECTED)
        self.assertIn("ยังไม่ได้ทดสอบ", text)
        self.assertIn("แถว 2", text)

    def test_heard_column_prefers_plain_transcript_then_answer_transcript(self):
        with_plain = call(["the_promenade"], heard=["เดอะ พรอม"], call_id="1.1")
        with_plain.transcripts = ["ข้อความอื่น"]
        only_answer = call(["mall_bangkhae"], call_id="1.2")
        only_answer.transcripts = ["บางแค"]
        text = branch_report.report([with_plain, only_answer], EXPECTED)
        self.assertIn("เดอะ พรอม", text)
        self.assertNotIn("ข้อความอื่น", text)
        self.assertIn("บางแค", text)

    def test_untested_rows_are_collapsed_into_ranges(self):
        expected = [(i, "the_promenade", "x") for i in range(1, 8)]
        text = branch_report.report([call(["the_promenade"])], expected)
        self.assertIn("แถว 2-7", text)

    def test_report_shows_median_max_and_capped(self):
        calls = [call(["the_promenade"], think_secs=[1.0, 2.0], capped_recordings=2, call_id="1.1"),
                 call(["mall_bangkhae"], think_secs=[3.0], call_id="1.2")]
        text = branch_report.report(calls, EXPECTED)
        self.assertIn("มัธยฐาน 2.0", text)
        self.assertIn("สูงสุด 3.0", text)
        self.assertIn("อัดชนเพดาน 1 สาย", text)


class LoadExpectedTest(unittest.TestCase):
    def test_reads_rows_in_order(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "list.csv"
            with path.open("w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["order", "branch_id", "say"])
                w.writerow([2, "mall_bangkhae", "บางแค"])
                w.writerow([1, "the_promenade", "พรอมมินาด"])
            self.assertEqual(branch_report.load_expected(path),
                             [(1, "the_promenade", "พรอมมินาด"), (2, "mall_bangkhae", "บางแค")])

    def test_csv_saved_with_a_bom_is_read(self):
        # Excel/Notepad บน Windows ใส่ BOM ให้ UTF-8 — ไม่ควรทำให้ชื่อคอลัมน์ order เพี้ยน
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bom.csv"
            path.write_bytes("order,branch_id,say\n1,mall_bangkhae,บางแค\n".encode("utf-8-sig"))
            self.assertEqual(branch_report.load_expected(path), [(1, "mall_bangkhae", "บางแค")])

    def test_shipped_list_loads_and_ids_are_real_branches(self):
        path = Path(config.__file__).with_name("branch_test_list.csv")
        rows = branch_report.load_expected(path)
        self.assertEqual(len(rows), len(config.BRANCHES) * 2)
        self.assertTrue(all(bid in config.BRANCH_BY_ID for _, bid, _ in rows))

    def test_missing_column_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bad.csv"
            path.write_text("order,say\n1,x\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                branch_report.load_expected(path)


if __name__ == "__main__":
    unittest.main()
