"""สรุปผลทดสอบการจับสาขาด้วยเสียงจริง: อ่านล็อกจาก stdin แล้วตัดเกรดทีละสายเทียบกับใบรายการ (branch_test_list.csv)

ใช้งาน (บนตู้):
    journalctl -u fitness-ai --since "<เวลาเริ่ม>" --no-pager | python branch_report.py branch_test_list.csv

สายที่ N ในล็อก (เรียงตามลำดับที่ปรากฏ) เทียบกับแถวที่ N ของใบรายการ — โทรซ้ำ/ผิดลำดับต้องเริ่มใหม่
ใช้ stdlib เท่านั้น และไม่ import โมดูลของแอป (config/brain อ่าน .env และเรียกเครือข่าย) — ค่าที่ต้องตรงกับโค้ดจึงเขียนซ้ำไว้ข้างล่าง
และมี test ตรวจว่าเท่ากับค่าจริง"""
import ast
import csv
import re
import statistics
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

UNCLEAR = "unclear"  # = brain.UNCLEAR
STAGE_BRANCH = "branch"  # = brain.STAGE_BRANCH
STAGE_CONFIRM = "confirm"  # = brain.STAGE_CONFIRM

# เกณฑ์ผ่านของการทดสอบสาขาด้วยเสียงจริง
SILENT_WRONG_MAX = 0  # ผิดแบบเงียบ (ผิดโดยไม่ถามย้ำ) ต้องไม่มีเลย
CLARIFY_RATE_MAX = 0.15  # ถามย้ำได้ไม่เกิน 15% ของสายที่ตอบขั้นสาขา
THINK_MEDIAN_MAX_SECS = 3.0  # มัธยฐานเวลา "AI คิด" ของขั้นสาขา

CORRECT = "ถูก"
CORRECT_AFTER_ASK = "ถามย้ำแล้วถูก"
SILENT_WRONG = "ผิดเงียบ"
WRONG_AFTER_ASK = "ถามย้ำแล้วยังผิด"
UNSURE = "ไม่ชัด"
GRADES = (CORRECT, CORRECT_AFTER_ASK, SILENT_WRONG, WRONG_AFTER_ASK, UNSURE)

# journald ใส่ prefix หน้าบรรทัด จึงใช้ search ไม่ใช่ match
_CALL_ID = r"\[(?P<id>[^\]\s]+)\]"
_ANSWER = re.compile(_CALL_ID + rf" {STAGE_BRANCH}: (?P<transcript>.*) → (?P<answer>\S+) declined=(?:True|False)\s*$")
_CONFIRM_ANSWER = re.compile(_CALL_ID + rf" {STAGE_CONFIRM}: .* → \S+ declined=(?:True|False)\s*$")
_THINK = re.compile(_CALL_ID + rf" {STAGE_BRANCH}: AI คิด (?P<secs>\d+(?:\.\d+)?) วิ")
_ASKED = re.compile(_CALL_ID + r" ถามย้ำสาขา: ")
_REASKED = re.compile(_CALL_ID + r" ถามสาขาใหม่แบบเปิด: ")  # คนละบรรทัดกับ ถามย้ำสาขา (ไม่นับเป็น asked)
_CAPPED = re.compile(_CALL_ID + r" รอบ \d+ ช่วง \d+: อัด .*หยุดเพราะ result=1 \(timeout\)")
# บรรทัดของ brain ไม่มีรหัสสาย
_PLAIN = re.compile(r"สาขา: ถอดเสียงล้วนได้ (?P<transcript>.+?) — AI เลือก ")


@dataclass
class CallResult:
    call_id: str
    heard: list[str]  # ข้อความที่ถอดเสียงล้วนได้ (brain) ผูกกับคำตอบขั้นสาขาที่ตามมา
    answers: list[str]  # สาขาที่ AI ตอบทุกรอบ รวมรอบถามย้ำ (ตัวสุดท้ายที่ไม่ใช่ unclear = สาขาสุดท้าย)
    asked: bool  # ระบบถามย้ำสาขาในสายนี้
    think_secs: list[float]  # เวลา "AI คิด" ของขั้นสาขาทุกรอบ
    capped_recordings: int  # จำนวนช่วงอัดเสียงที่หยุดเพราะชนเพดานเวลา (result=1 timeout)
    transcripts: list[str] = field(default_factory=list)  # ข้อความจากบรรทัดคำตอบขั้นสาขา (ใช้แทน heard ถ้าไม่มีถอดเสียงล้วน)
    reasked: bool = False  # ระบบถามสาขาใหม่แบบเปิด (เสียงไม่สนับสนุนคำตอบ/ตอบรอบถามย้ำไม่ได้) — แสดงในสรุป ไม่เข้าเกณฑ์ผ่าน


@dataclass
class UnansweredCall:
    """สายที่ AI เริ่มคิดขั้นสาขาแล้วแต่ไม่มีบรรทัดคำตอบ — เช่น AI ไม่ตอบภายใน LLM_TIMEOUT_SEC
    แสดงเป็นข้อมูลเตือนในรายงานเท่านั้น ไม่จับคู่กับแถวใบรายการและไม่เข้าสถิติ"""
    call_id: str
    think_secs: list[float]


def _literal_or_raw(text: str) -> str:
    """ข้อความในล็อกเป็น %r — แปลงกลับเป็นข้อความจริง · อ่านรูปแบบไม่ได้ก็แสดงตามที่เห็น (ไม่ทิ้งสาย)"""
    try:
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return text
    return value if isinstance(value, str) else text


def _scan(lines: Iterable[str]) -> Iterator[tuple[str, re.Match | None]]:
    """แยกบรรทัดล็อกเป็นเหตุการณ์ (ชนิด, match) — ชนิด: plain / answer / think / asked / reasked / capped / dropped_answer
    CONFIRM_ROUNDS=2: ลูกค้าตอบ "ไม่ใช่" ตอนทวน ระบบจะถามสาขาใหม่ (รอบที่ 2) — คำตอบขั้นสาขาหลังบรรทัดคำตอบขั้นยืนยันบรรทัดแรกของสาย
    ไม่นับ (ไม่งั้นสาขาผิดที่ AI ตอบเงียบในรอบแรกจะถูกรอบสองกลบจนรายงานบอกว่าถูก) ·
    ถูกตัดทั้งคำตอบ AI คิด ถามย้ำ · บรรทัดคำตอบที่ถูกตัดคืนเป็น dropped_answer ให้ผู้เรียกล้างถอดเสียงล้วนที่ค้างอยู่"""
    confirmed: set[str] = set()
    for line in lines:
        line = line.rstrip("\r\n")
        if m := _PLAIN.search(line):
            yield "plain", m
        elif m := _CONFIRM_ANSWER.search(line):
            confirmed.add(m["id"])
        elif m := _ANSWER.search(line):
            yield ("dropped_answer" if m["id"] in confirmed else "answer"), m
        elif (m := _THINK.search(line)) and m["id"] not in confirmed:
            yield "think", m
        elif (m := _ASKED.search(line)) and m["id"] not in confirmed:
            yield "asked", m
        elif (m := _REASKED.search(line)) and m["id"] not in confirmed:
            yield "reasked", m
        elif m := _CAPPED.search(line):  # ชนเพดานนับทุกรอบ เพราะเป็นตัวชี้วัดเสียง ไม่ใช่ผลการจับสาขา
            yield "capped", m


def parse_log(lines: Iterable[str]) -> list[CallResult]:
    """สายเรียงตามลำดับที่ปรากฏในล็อก · เก็บเฉพาะสายที่มีคำตอบขั้นสาขาอย่างน้อย 1 บรรทัด (ก่อนขั้นยืนยัน — ดู _scan)
    ถอดเสียงล้วนของ brain ถูกบันทึกก่อนบรรทัดคำตอบของ hear() เสมอ จึงผูกกับคำตอบถัดไป"""
    calls: dict[str, CallResult] = {}
    pending_plain: list[str] = []

    def get(call_id: str) -> CallResult:
        if call_id not in calls:
            calls[call_id] = CallResult(call_id, [], [], False, [], 0)
        return calls[call_id]

    for kind, m in _scan(lines):
        if kind == "plain":
            pending_plain.append(_literal_or_raw(m["transcript"]))
        elif kind == "answer":
            c = get(m["id"])
            c.answers.append(m["answer"])
            c.transcripts.append(_literal_or_raw(m["transcript"]))
            c.heard.extend(pending_plain)
            pending_plain.clear()
        elif kind == "dropped_answer":
            pending_plain.clear()
        elif kind == "think":
            get(m["id"]).think_secs.append(float(m["secs"]))
        elif kind == "asked":
            get(m["id"]).asked = True
        elif kind == "reasked":
            get(m["id"]).reasked = True
        elif kind == "capped":
            get(m["id"]).capped_recordings += 1
    return [c for c in calls.values() if c.answers]


def parse_unanswered(lines: Iterable[str]) -> list[UnansweredCall]:
    """สายที่มีบรรทัด "AI คิด" ขั้นสาขาแต่ไม่มีบรรทัดคำตอบขั้นสาขาเลย (parse_log ตัดสายเหล่านี้ทิ้ง) · เรียงตามลำดับที่ปรากฏ"""
    thinks: dict[str, list[float]] = {}
    answered: set[str] = set()
    for kind, m in _scan(lines):
        if kind == "answer":
            answered.add(m["id"])
        elif kind == "think":
            thinks.setdefault(m["id"], []).append(float(m["secs"]))
    return [UnansweredCall(i, secs) for i, secs in thinks.items() if i not in answered]


def load_expected(path: Path) -> list[tuple[int, str, str]]:
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = {"order", "branch_id", "say"} - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path}: ขาดคอลัมน์ {', '.join(sorted(missing))} (ต้องมี order,branch_id,say)")
        rows = [(int(r["order"]), r["branch_id"], r["say"]) for r in reader]
    return sorted(rows, key=lambda r: r[0])


def final_branch(call: CallResult) -> str | None:
    """คำตอบล่าสุดที่ไม่ใช่ unclear — ไม่มีเลย = None"""
    for a in reversed(call.answers):
        if a != UNCLEAR:
            return a
    return None


def grade(call: CallResult, expected_id: str) -> str:
    final = final_branch(call)
    if final is None:
        return UNSURE
    if final == expected_id:
        return CORRECT_AFTER_ASK if call.asked else CORRECT
    return WRONG_AFTER_ASK if call.asked else SILENT_WRONG


def _heard(call: CallResult) -> str:
    text = call.heard[0] if call.heard else call.transcripts[0] if call.transcripts else "-"
    return text.replace("\n", " ").replace("|", "/")


def _fmt(value: float) -> str:
    return f"{value:.1f}"


def _ranges(orders: list[int]) -> str:
    """[3,4,5,9] → "แถว 3-5, แถว 9" — ใบรายการ 72 แถวที่ยังไม่ได้ทดสอบทั้งชุดจะไม่ยาวเป็นหน้า"""
    parts: list[str] = []
    start = prev = None
    for o in orders + [None]:
        if start is not None and o is not None and o == prev + 1:
            prev = o
            continue
        if start is not None:
            parts.append(f"แถว {start}" if start == prev else f"แถว {start}-{prev}")
        start = prev = o
    return ", ".join(parts)


def report(calls: list[CallResult], expected: list[tuple[int, str, str]],
           unanswered: list[UnansweredCall] | None = None) -> str:
    matched = list(zip(expected, calls))
    extra = calls[len(expected):]
    untested = expected[len(calls):]
    out = ["ลำดับ | คำที่ให้พูด | ได้ยิน | สาขาสุดท้าย | หมวด | รหัสสาย"]
    grades: Counter[str] = Counter()
    for (order, branch_id, say), c in matched:
        g = grade(c, branch_id)
        grades[g] += 1
        final = final_branch(c) or "-"
        shown = final if final in (branch_id, "-") else f"{final} (คาด {branch_id})"
        out.append(f"{order} | {say} | {_heard(c)} | {shown} | {g} | {c.call_id}")

    n = len(matched)
    asked = sum(c.asked for _, c in matched)
    think_all = [s for _, c in matched for s in c.think_secs]
    capped_calls = [c for _, c in matched if c.capped_recordings]
    clarify_rate = asked / n if n else 0.0

    out += ["", f"สรุป ({n} สายที่เทียบกับใบรายการ)"]
    out += [f"- {g}: {grades[g]}" for g in GRADES]
    out.append(f"- ถามย้ำ {asked}/{n} สาย ({clarify_rate:.0%})")
    reasked = sum(c.reasked for _, c in matched)
    out.append(f"- ถามสาขาใหม่แบบเปิด {reasked}/{n} สาย ({reasked / n if n else 0.0:.0%})")
    if think_all:
        out.append(f"- AI คิดขั้นสาขา: มัธยฐาน {_fmt(statistics.median(think_all))} วิ สูงสุด {_fmt(max(think_all))} วิ ({len(think_all)} ครั้ง)")
    else:
        out.append("- AI คิดขั้นสาขา: ไม่มีข้อมูลในล็อก")
    capped_ids = ", ".join(c.call_id for c in capped_calls)
    out.append(f"- อัดชนเพดาน {len(capped_calls)} สาย (รวม {sum(c.capped_recordings for c in capped_calls)} ช่วง)"
               + (f": {capped_ids}" if capped_ids else ""))

    checks = [
        (f"ผิดเงียบ {grades[SILENT_WRONG]} (เกณฑ์ ไม่เกิน {SILENT_WRONG_MAX})", n > 0 and grades[SILENT_WRONG] <= SILENT_WRONG_MAX),
        (f"ถามย้ำ {clarify_rate:.0%} (เกณฑ์ ไม่เกิน {CLARIFY_RATE_MAX:.0%})", n > 0 and clarify_rate <= CLARIFY_RATE_MAX),
        (f"มัธยฐาน AI คิด {_fmt(statistics.median(think_all)) if think_all else '-'} วิ (เกณฑ์ ไม่เกิน {THINK_MEDIAN_MAX_SECS:g} วิ)",
         bool(think_all) and statistics.median(think_all) <= THINK_MEDIAN_MAX_SECS),
    ]
    out += ["", "เกณฑ์ผ่าน"]
    out += [f"- {text}: {'ผ่าน' if ok else 'ไม่ผ่าน'}" for text, ok in checks]
    out.append(f"ผลรวม: {'ผ่าน' if all(ok for _, ok in checks) else 'ไม่ผ่าน'}")

    unanswered = unanswered or []
    # เตือนเฉย ๆ: สายเหล่านี้ไม่ถูกจับคู่กับแถวและไม่เข้าสถิติ/เกณฑ์ผ่านด้านบน แต่แถวหลังจากนั้นอาจเลื่อนถ้าเป็นสายทดสอบ
    out += ["", "สายที่มีกิจกรรมสาขาแต่ไม่มีคำตอบ: "
            + (f"{len(unanswered)} (" + "; ".join(f"{u.call_id} คิด {', '.join(_fmt(x) for x in u.think_secs)} วิ" for u in unanswered) + ")"
               if unanswered else "ไม่มี")]
    out += ["สายเกินรายการ: " + (", ".join(c.call_id for c in extra) if extra else "ไม่มี")]
    out.append("แถวที่ยังไม่ได้ทดสอบ: " + (_ranges([order for order, _, _ in untested]) if untested else "ไม่มี"))
    return "\n".join(out)


def main(argv: list[str]) -> int:
    # คอนโซล Windows (cp874/cp1252) พิมพ์ไทยไม่ได้ถ้าไม่ตั้ง
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    if len(argv) != 2:
        print("วิธีใช้: ... | python branch_report.py <branch_test_list.csv>", file=sys.stderr)
        return 2
    lines = sys.stdin.buffer.read().decode("utf-8", errors="replace").splitlines()
    print(report(parse_log(lines), load_expected(Path(argv[1])), unanswered=parse_unanswered(lines)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
