"""ตัวโหลด/ตัวตรวจ script.json + stages.json (ข้อความที่ AI พูดกับลูกค้าและตัวเลือกใน prompt ของ LLM)

ไฟล์อยู่ที่ app/flows/fitness_first/ — แก้ถ้อยคำที่นั่นได้โดยไม่ต้องแตะโค้ด
โหลดและตรวจทุกอย่างตอน import (flow = load()) ถ้า JSON ผิด โปรแกรมต้องไม่เริ่มและบอกว่าผิดที่ไหน
ไม่ใช้ eval · แทนค่าด้วย str.format กับ placeholder ที่ตรวจชื่อไว้แล้วเท่านั้น (ค่าที่แทนเข้าไปมี {} ได้ ไม่ถูกตีความซ้ำ)
"""
import copy
import json
from pathlib import Path
from string import Formatter

FLOW_DIR = Path(__file__).parent / "flows" / "fitness_first"
SCRIPT_FILE = "script.json"
STAGES_FILE = "stages.json"

_NONE: frozenset[str] = frozenset()

# key ของ script.json → ตัวแปรที่อนุญาตใน {}
TEXT_KEYS: dict[str, frozenset[str]] = {
    "intro": frozenset({"name", "brand", "agent_part"}),
    "offer": frozenset({"name"}),
    "invite": frozenset({"name", "brand"}),
    "q_focus": _NONE,
    "q_branch": _NONE,
    "q_day": _NONE,
    "q_period": _NONE,
    "thanks": _NONE,
    "bye_declined": _NONE,
    "clarify": _NONE,
    "not_heard": _NONE,
    "ask_again": _NONE,
    "give_up": _NONE,
    "system_error": _NONE,
    "hold": _NONE,
    "period_passed": frozenset({"label"}),
    "clarify_branch": frozenset({"choices"}),
    "branch_reask": _NONE,
    "confirm": frozenset({"name", "date", "period", "branch"}),
    "confirm_evening": frozenset({"name", "date", "period", "branch", "limit"}),
    "late_evening": frozenset({"limit"}),
    "late_give_up": _NONE,
    "classify_prompt": frozenset({"brand", "question", "choices", "unclear", "declined", "extra"}),
    "declined_never": _NONE,
    "declined_default": _NONE,
    "inbound_unknown_price": _NONE,
    "inbound_need_slot": _NONE,
    "inbound_handoff": _NONE,
    "inbound_recall": frozenset({"date", "time", "branch", "detail"}),
    "inbound_no_visit": _NONE,
    "inbound_greeting": _NONE,
    "inbound_ask_slot": _NONE,
    "outbound_no_answer": _NONE,
    "outbound_callback": _NONE,
    "inbound_agent_busy": _NONE,
}

STAGE_IDS = ("interest", "focus", "branch", "day", "period", "confirm")
BRANCH_STAGE = "branch"
BRANCH_ITEM_VARS = frozenset({"name", "aliases"})
UNCLEAR_ID = "unclear"  # ค่าสำรองของ brain.UNCLEAR ห้ามใช้เป็นตัวเลือก

# ตัวเลือกที่โค้ดผูก logic ไว้ — ชุดค่าต้องตรงเป๊ะ (ลำดับแสดงตามไฟล์)
STAGE_OPTION_IDS: dict[str, frozenset[str]] = {
    "interest": frozenset({"yes", "no"}),
    "focus": frozenset({"fun_class", "boditrax", "weight_training"}),
    "day": frozenset({"today", "tomorrow"}),
    "period": frozenset({"morning", "evening"}),
    "confirm": frozenset({"yes", "no"}),
}
SPOKEN_STAGES = frozenset({"day", "period"})  # ขั้นที่ทุกตัวเลือกต้องมี spoken
STAGE_FIELDS = frozenset({"options", "hint", "item_desc"})
OPTION_FIELDS = frozenset({"desc", "spoken"})


class ScriptError(ValueError):
    """ไฟล์ข้อความของ flow ผิด — ข้อความบอกไฟล์ + key + สิ่งที่ผิด"""


def _read_json(path: Path) -> dict:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ScriptError(f"ไม่พบไฟล์ {path.name} (โฟลเดอร์ {path.parent})") from None
    except UnicodeDecodeError as e:
        raise ScriptError(f"ไฟล์ {path.name} ต้องเป็น UTF-8 (ไม่มี BOM): {e}") from None
    except OSError as e:
        raise ScriptError(f"อ่านไฟล์ {path.name} ไม่ได้: {e}") from None
    def no_duplicates(pairs: list[tuple[str, object]]) -> dict:
        result: dict = {}
        for key, value in pairs:
            if key in result:
                raise ScriptError(f"ไฟล์ {path.name}: key {key!r} ซ้ำกัน (ซ้ำแล้วค่าหลังจะทับค่าแรกเงียบๆ)")
            result[key] = value
        return result

    try:
        data = json.loads(raw, object_pairs_hook=no_duplicates)
    except json.JSONDecodeError as e:
        raise ScriptError(f"ไฟล์ {path.name} ไม่ใช่ JSON ที่ถูกต้อง (บรรทัด {e.lineno} คอลัมน์ {e.colno}): {e.msg}") from None
    if not isinstance(data, dict):
        raise ScriptError(f"ไฟล์ {path.name} ต้องเป็น JSON object (ขึ้นต้นด้วย {{ )")
    return data


def _check_template(where: str, template: str, allowed: frozenset[str]) -> None:
    """ตรวจ placeholder ของข้อความ: ชื่อต้องอยู่ใน allowed, ไม่มี {{ }} / !r / :spec / วงเล็บไม่ครบ"""
    if "{{" in template or "}}" in template:
        raise ScriptError(f"{where}: ห้ามใช้ {{{{ หรือ }}}} (ข้อความที่พูดไม่ต้องมีวงเล็บปีกกาจริง)")
    try:
        parsed = list(Formatter().parse(template))
    except ValueError as e:
        raise ScriptError(f"{where}: วงเล็บปีกกาไม่ครบคู่ ({e})") from None
    for _literal, field, spec, conversion in parsed:
        if field is None:
            continue
        if field not in allowed:
            known = ", ".join(sorted(allowed)) or "ไม่มี"
            raise ScriptError(f"{where}: ตัวแปร {{{field}}} ไม่รู้จัก (ใช้ได้เฉพาะ: {known})")
        if spec or conversion:
            raise ScriptError(f"{where}: ตัวแปร {{{field}}} ห้ามมีรูปแบบ (: หรือ !) ต่อท้าย")


def _joined(where: str, value: object) -> str:
    """string หรือ list ของ string (ต่อกันตรงตัวไม่มีตัวคั่น) → string ที่ไม่ว่าง"""
    if isinstance(value, list):
        if not all(isinstance(p, str) for p in value):
            raise ScriptError(f"{where}: ทุกส่วนใน list ต้องเป็นข้อความ")
        value = "".join(value)
    if not isinstance(value, str):
        raise ScriptError(f"{where}: ต้องเป็นข้อความหรือ list ของข้อความ")
    if not value.strip():
        raise ScriptError(f"{where}: ข้อความว่าง")
    return value


def _nonempty(where: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ScriptError(f"{where}: ต้องเป็นข้อความที่ไม่ว่าง")
    return value


def _load_texts(path: Path) -> dict[str, str]:
    data = _read_json(path)
    for key in data:
        if key not in TEXT_KEYS:
            raise ScriptError(f"{path.name}: key {key!r} ไม่รู้จัก (พิมพ์ผิดหรือเปล่า)")
    texts: dict[str, str] = {}
    for key, allowed in TEXT_KEYS.items():
        if key not in data:
            raise ScriptError(f"{path.name}: ขาด key {key!r}")
        where = f"{path.name} key {key!r}"
        texts[key] = _joined(where, data[key])
        _check_template(where, texts[key], allowed)
    return texts


def _load_stages(path: Path) -> dict[str, dict]:
    data = _read_json(path)
    for stage_id in data:
        if stage_id not in STAGE_IDS:
            raise ScriptError(f"{path.name}: ขั้น {stage_id!r} ไม่รู้จัก (ต้องเป็น {', '.join(STAGE_IDS)})")
    stages: dict[str, dict] = {}
    for stage_id in STAGE_IDS:
        if stage_id not in data:
            raise ScriptError(f"{path.name}: ขาดขั้น {stage_id!r}")
        raw = data[stage_id]
        where = f"{path.name} ขั้น {stage_id!r}"
        if not isinstance(raw, dict):
            raise ScriptError(f"{where}: ต้องเป็น object")
        for field in raw:
            if field not in STAGE_FIELDS:
                raise ScriptError(f"{where}: ฟิลด์ {field!r} ไม่รู้จัก (ใช้ได้: {', '.join(sorted(STAGE_FIELDS))})")
        stage: dict = {}
        if "hint" in raw:
            stage["hint"] = _nonempty(f"{where} hint", raw["hint"])
        if stage_id == BRANCH_STAGE:
            if "options" in raw:
                raise ScriptError(f"{where}: ขั้นสาขาห้ามมี options (รายชื่อสาขามาจาก branches.json)")
            if "item_desc" not in raw:
                raise ScriptError(f"{where}: ขาด item_desc (คำอธิบายสาขาแต่ละรายการ)")
            item = _nonempty(f"{where} item_desc", raw["item_desc"])
            _check_template(f"{where} item_desc", item, BRANCH_ITEM_VARS)
            stage["item_desc"] = item
        else:
            if "item_desc" in raw:
                raise ScriptError(f"{where}: item_desc ใช้ได้เฉพาะขั้น {BRANCH_STAGE!r}")
            options = raw.get("options")
            if not isinstance(options, dict) or not options:
                raise ScriptError(f"{where}: ขาด options หรือไม่มีตัวเลือกเลย")
            if UNCLEAR_ID in options:
                raise ScriptError(f"{where}: ห้ามใช้ {UNCLEAR_ID!r} เป็นตัวเลือก (เป็นค่าสงวนของระบบ)")
            required = STAGE_OPTION_IDS[stage_id]
            if set(options) != required:
                missing, extra = required - set(options), set(options) - required
                detail = "; ".join(p for p in (
                    f"ขาด {', '.join(sorted(missing))}" if missing else "",
                    f"เกิน {', '.join(sorted(extra))}" if extra else "") if p)
                raise ScriptError(f"{where}: ชุดตัวเลือกไม่ตรง ({detail}) ต้องเป็น {', '.join(sorted(required))} พอดี")
            parsed: dict[str, dict] = {}
            for value, spec in options.items():
                opt_where = f"{where} ตัวเลือก {value!r}"
                if not isinstance(spec, dict):
                    raise ScriptError(f"{opt_where}: ต้องเป็น object ที่มี desc")
                for field in spec:
                    if field not in OPTION_FIELDS:
                        raise ScriptError(f"{opt_where}: ฟิลด์ {field!r} ไม่รู้จัก (ใช้ได้: desc, spoken)")
                if stage_id in SPOKEN_STAGES and "spoken" not in spec:
                    raise ScriptError(f"{opt_where}: ขาด spoken (ใช้พูดในประโยคยืนยัน/แจ้งช่วงที่ผ่านแล้ว)")
                if stage_id not in SPOKEN_STAGES and "spoken" in spec:
                    raise ScriptError(f"{opt_where}: ขั้นนี้ไม่ใช้ spoken ให้ลบออก")
                option = {"desc": _nonempty(f"{opt_where} desc", spec.get("desc"))}
                if "spoken" in spec:
                    option["spoken"] = _nonempty(f"{opt_where} spoken", spec["spoken"])
                parsed[value] = option
            stage["options"] = parsed
        stages[stage_id] = stage
    return stages


class Flow:
    """ข้อความ + ตัวเลือกของ flow ที่ตรวจแล้ว — ใช้ผ่าน text() / stage()"""

    def __init__(self, texts: dict[str, str], stages: dict[str, dict]):
        self._texts = texts
        self._stages = stages

    def text(self, key: str, **values: str) -> str:
        template = self._texts.get(key)
        if template is None:
            raise ScriptError(f"ไม่มีข้อความ key {key!r} ใน {SCRIPT_FILE}")
        allowed = TEXT_KEYS[key]
        unexpected = set(values) - allowed
        if unexpected:
            raise ScriptError(f"ข้อความ {key!r} ไม่รับตัวแปร: {', '.join(sorted(unexpected))}")
        missing = allowed - set(values)
        if missing:
            raise ScriptError(f"ข้อความ {key!r} ขาดค่าตัวแปร: {', '.join(sorted(missing))}")
        return template.format(**values)

    def stage(self, stage_id: str) -> dict:
        """ข้อมูลของขั้น (สำเนา — แก้ไม่กระทบ flow): {"options": {ค่า: {desc, spoken?}}, "hint"?} หรือขั้น branch: {"item_desc", "hint"?}"""
        stage = self._stages.get(stage_id)
        if stage is None:
            raise ScriptError(f"ไม่รู้จักขั้น {stage_id!r} ใน {STAGES_FILE}")
        return copy.deepcopy(stage)


def load(flow_dir: Path = FLOW_DIR) -> Flow:
    flow_dir = Path(flow_dir)
    return Flow(_load_texts(flow_dir / SCRIPT_FILE), _load_stages(flow_dir / STAGES_FILE))


flow = load()


def text(key: str, **values: str) -> str:
    return flow.text(key, **values)


def stage(stage_id: str) -> dict:
    return flow.stage(stage_id)
