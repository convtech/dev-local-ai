"""เลือกเรื่องจากคอนฟิก แล้วอ่านสคริปกับพรอมต์ของเรื่องนั้น

เพิ่มเรื่องใหม่ได้โดยเพิ่มโฟลเดอร์ใน flows/fitness_first/topics พร้อม script.json กับ prompt.txt
แล้วลงทะเบียนใน topics/index.json ไม่ต้องแก้ประโยคในโค้ด
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from script_data import ScriptError

FLOW_DIR = Path(__file__).parent / "flows" / "fitness_first"
TOPICS_DIR = FLOW_DIR / "topics"
INDEX_FILE = TOPICS_DIR / "index.json"
_PLACEHOLDER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ScriptError(f"ไม่พบไฟล์ {path}") from None
    except json.JSONDecodeError as exc:
        raise ScriptError(f"{path.name} ไม่ใช่ JSON ที่ถูกต้อง: {exc.msg}") from None
    if not isinstance(data, dict):
        raise ScriptError(f"{path} ต้องเป็น object")
    return data


def _compact(text: str) -> str:
    return "".join(text.split()).casefold()


def _strip_lead_in(heard: str, strip: dict | None, fillers: tuple[str, ...] = ()) -> str:
    """ตัดคำเปิดประโยคและคำลงท้าย ("ติดต่อเรื่องแจ้งของหายค่ะ") ให้เหลือเฉพาะคำตอบ คำที่อยู่กลางประโยคไม่แตะ
    เหลือว่าง = ผู้โทรยังไม่ได้บอกคำตอบ"""
    text = _compact(heard)
    if not strip:
        return heard.strip()
    for word in sorted((_compact(w) for w in strip.get("anywhere") or []), key=len, reverse=True):
        if word:
            text = text.replace(word, "")
    extra = [_compact(w) for w in fillers]
    if strip.get("fillers_anywhere"):
        for word in sorted(extra, key=len, reverse=True):
            if word:
                text = text.replace(word, "")
    leads = sorted((_compact(w) for w in strip.get("lead") or []), key=len, reverse=True)
    tails = sorted((_compact(w) for w in strip.get("tail") or []), key=len, reverse=True)
    # คำเติม ("อ่า", "เอ่อ") นำหน้าหรือตามท้ายได้ ไม่งั้นมันกันไม่ให้ตัดคำเปิดตัวถัดไป
    leads = sorted({*leads, *extra}, key=len, reverse=True)
    tails = sorted({*tails, *extra}, key=len, reverse=True)
    # คำเปิดตัดให้หมดก่อนค่อยตัดคำท้าย ไม่งั้นคำท้าย "หาย" กินครึ่งหลังของคำเปิด "ของหาย"
    for words, cut_start in ((leads, True), (tails, False)):
        changed = True
        while text and changed:
            changed = False
            for word in words:
                if word and (text.startswith(word) if cut_start else text.endswith(word)):
                    text = text[len(word):] if cut_start else text[: -len(word)]
                    changed = True
                    break
    return text


def _placeholders(template: str) -> list[str]:
    if "{{" in template or "}}" in template:
        raise ScriptError("สคริปเรื่องห้ามใช้วงเล็บปีกกาซ้อน")
    return _PLACEHOLDER.findall(template)


# ช่องภายใน (ไม่ใช่ข้อมูลเคส): สาขาที่รอให้ผู้โทรเลือกในรอบถามย้ำ
CHOICES_SLOT = "_branch_choices"
RETRY_SLOT = "_confirm_retry"  # ถามยืนยันซ้ำไปแล้วหนึ่งครั้ง


@dataclass(frozen=True)
class StepResult:
    say: str
    topic: str
    phase: str
    branch_id: str
    slots: tuple[tuple[str, str], ...]
    handoff: bool
    # miss = เทิร์นนี้ไม่ได้ข้อมูลใหม่ (นับขั้นบันได) · choices = สาขาที่ต้องถามย้ำ
    # outcome: "end" = พูดประโยคนี้แล้ววางสาย, "reject" = ผู้โทรบอกว่าที่ทวนผิด
    miss: bool = False
    choices: tuple[str, ...] = ()
    outcome: str = ""


class Topic:
    def __init__(self, spec: dict, lines: dict[str, str], prompt: str, missing: str):
        self.id = str(spec["id"])
        self.lines = lines
        self.prompt = prompt
        self.missing = missing
        self.call_result = str(spec.get("call_result") or "")
        self.case = bool(spec.get("case"))
        self.category = str(spec.get("category") or "")
        self.priority_rules = list(spec.get("priority") or [])
        self.markers_any = tuple(spec.get("markers_any_phase") or [])
        self.markers_open = tuple(spec.get("markers_open") or [])
        # คำที่คาดว่าผู้โทรจะพูดในเรื่องนี้ บอกตัวถอดเสียงให้เอนเอียงมาทางคำเหล่านี้ (หูฟัง ไม่ใช่ ผู้ป่วย)
        self.stt_hints = tuple(spec.get("stt_hints") or [])
        self.stt_phases = tuple(spec.get("stt_phases") or [])
        # คำที่บอกว่าผู้โทรสนใจสมัครสมาชิก ใช้เลือกประโยคถามซ้ำเท่านั้น ไม่ใช้จับเรื่อง (ไม่เข้า matches)
        self.markers_signup = tuple(spec.get("markers_signup") or [])
        self.open_phases = set(spec.get("open_phases") or [])
        self.capture = list(spec.get("capture") or [])
        self.steps = list(spec.get("steps") or [])
        self.confirm_line = str(spec.get("confirm_line") or "")
        self.done_phase = str(spec.get("done_phase") or "")
        self.done_line = str(spec.get("done_line") or "")
        self.retry_line = str(spec.get("retry_line") or "")
        # ผู้โทรตอบประโยคทวนด้วยคำเหล่านี้ = ข้อมูลผิด ส่งเจ้าหน้าที่แก้ (การแก้เองยังไม่รองรับ)
        self.reject_words = tuple(spec.get("reject_words") or [])
        self.affirm_words = tuple(spec.get("affirm_words") or [])
        # ถามขั้นนี้ซ้ำครั้งที่สอง ใช้ประโยคที่ต่างออกไป (ขั้น -> ชื่อประโยคในสคริปต์)
        self.retry_asks: dict[str, str] = dict(spec.get("retry_asks") or {})
        self.detail_slot =next((str(r.get("slot")) for r in (spec.get("capture") or []) if r.get("slot") == "detail"), "")
        self.fillers: tuple[str, ...] = ()
        self.handoff_ref = spec.get("handoff") if isinstance(spec.get("handoff"), dict) else None
        self.roles = tuple(spec.get("roles") or [])
        self.phases = {step["phase"] for step in self.steps if "phase" in step}
        if self.done_phase:
            self.phases.add(self.done_phase)
        self._handoff_say = ""

    def say(self, key: str, **values: str) -> str:
        template = self.lines.get(key)
        if template is None:
            raise ScriptError(f"เรื่อง {self.id} ไม่มีประโยค {key!r}")
        filled = {name: (values.get(name) or "").strip() or self.missing for name in _placeholders(template)}
        return template.format(**filled)

    def priority(self, slots: dict[str, str]) -> str:
        for rule in self.priority_rules:
            slot = str(rule.get("slot") or "")
            if not slot:
                return str(rule.get("value") or "Medium")
            text = slots.get(slot) or ""
            if any(word in text for word in rule.get("contains") or []):
                return str(rule.get("value") or "Medium")
        return "Medium"

    def matches(self, heard: str, phase: str) -> bool:
        if phase in self.phases:
            return True
        # ตัวถอดเสียงเว้นวรรคกลางคำ ("ลืม ของ") จึงเทียบหลังตัดช่องว่าง
        text = _compact(heard or "")
        if any(_compact(marker) in text for marker in self.markers_any):
            return True
        return phase in self.open_phases and any(_compact(word) in text for word in self.markers_open)

    def _title_key(self, fields: dict[str, str]) -> str:
        """หัวข้อที่ไม่มีคำว่า "ไม่ระบุในไฟล์เสียง" ปนกลางประโยค: เลือกประโยคหัวข้อตามส่วนที่ยังไม่รู้
        (title_empty / title_no_item / title_no_branch ในสคริปต์ของเรื่อง ถ้ามี)"""
        no_branch = not fields.get("branch")
        no_item = "item" in self.lines.get("title", "") and not fields.get("item")
        for key, applies in (("title_empty", no_branch and no_item), ("title_no_item", no_item),
                             ("title_no_branch", no_branch)):
            if applies and key in self.lines:
                return key
        return "title"

    def render(self, fields: dict[str, str]) -> str:
        raw = {key: (value or "").strip() for key, value in fields.items()}
        raw["priority"] = self.priority(raw)
        raw["category"] = self.category or self.missing
        raw["actions"] = self.lines.get("actions", "")
        raw["title"] = self.say(self._title_key(raw), **raw)
        raw["overview"] = raw.get("overview") or self.say("overview", **raw)
        raw["requester"] = self.say("requester", **raw)
        return self.say("ticket", **raw)

    def only_fillers(self, heard: str) -> bool:
        """คำเติมล้วน ("อึ๋ม", "เอ่อ ครับ") ไม่ใช่คำตอบ — ไม่ตัดตามความยาว คำสั้นจริงอย่าง "แว่น" ยังรับ"""
        # เก็บสระ/วรรณยุกต์ไทยไว้ (ไม่ใช่ isalnum) ไม่งั้น "อึ๋ม" เหลือ "อม" แล้วไม่ตรงคำเติม
        text = "".join(ch for ch in _compact(heard or "") if ch.isalnum() or "฀" <= ch <= "๿")
        for word in sorted(self.fillers, key=len, reverse=True):
            text = text.replace(_compact(word), "")
        return text == ""

    def affirms(self, heard: str) -> bool:
        """ตอบยืนยันคำถามทวน: คำยืนยันชัดเจน หรือเป็นคำเติมล้วน ("ครับ", "ค่ะ", "อืม") ข้อความอื่นที่ไม่ใช่คำยืนยัน
        (ถอดเพี้ยนเป็น "เบอร์โทรค่าบริการครับ") ไม่นับ"""
        compact = _compact(heard or "")
        return self.only_fillers(heard) or any(_compact(word) in compact for word in self.affirm_words)

    def rejects(self, heard: str) -> bool:
        text = _compact(heard or "")
        return any(_compact(word) in text for word in self.reject_words)

    def advance(
        self,
        heard: str,
        phase: str,
        slots: dict[str, str],
        known_branch: str,
        resolve_branch,
        branch_label,
        asks_human: bool,
    ) -> StepResult:
        """resolve_branch(heard) คืน (รหัสสาขา หรือ "", สาขาที่ต้องถามย้ำ)"""
        kept = dict(slots)
        branch_id = known_branch.strip()
        if asks_human and self._handoff_say:
            return self._result(self._handoff_say, phase or self.done_phase, branch_id, kept, True)
        if phase == self.done_phase:
            if self.rejects(heard):
                return self._result("", self.done_phase, branch_id, kept, False, outcome="reject")
            blank = not heard.strip()
            if blank and self.retry_line and RETRY_SLOT not in kept:
                # ยังไม่ได้ยินคำตอบ ถามซ้ำหนึ่งครั้ง ไม่วางสายใส่ผู้โทรที่ยังพูดไม่จบ
                kept[RETRY_SLOT] = "1"
                return self._result(self.say(self.retry_line), self.done_phase, branch_id, kept, False)
            unclear = not blank and self.affirm_words and not self.affirms(heard)
            if unclear and self.retry_line and RETRY_SLOT not in kept:
                # ไม่ใช่ทั้งยืนยันและปฏิเสธ ถามซ้ำหนึ่งครั้ง ไม่ถือว่ายืนยันแล้ววางสาย
                kept[RETRY_SLOT] = "1"
                return self._result(self.say(self.retry_line), self.done_phase, branch_id, kept, False)
            if not blank and not self.only_fillers(heard) and self.detail_slot:
                # พูดเพิ่มมา ไม่ใช่แค่ "ใช่" เก็บต่อท้ายรายละเอียดให้เจ้าหน้าที่เห็น
                kept[self.detail_slot] = " ".join(x for x in (kept.get(self.detail_slot, ""), heard.strip()) if x)
            kept.pop(RETRY_SLOT, None)
            return self._result(self.say(self.done_line), self.done_phase, branch_id, kept, False, outcome="end")
        before = {k: v for k, v in kept.items() if k != CHOICES_SLOT}
        choices: tuple[str, ...] = ()
        usable = bool(heard.strip()) and not self.only_fillers(heard)
        for rule in self.capture:
            if phase not in rule.get("phase", []):
                continue
            source = rule.get("from")
            slot = str(rule.get("slot") or "")
            if source == "heard" and usable:
                value = _strip_lead_in(heard, rule.get("strip"), self.fillers)
                # เศษสั้นๆ ที่เหลือหลังตัดคำเปิด ("อะ") ไม่ใช่ชื่อของ ยกเว้นคำสั้นที่รู้จัก (เช่น "ยา" ใน stt_hints)
                min_chars = int((rule.get("strip") or {}).get("min_chars") or 0)
                if value and len(value) < min_chars and value not in self.stt_hints:
                    value = ""
                if value:
                    kept[slot] = value
            elif source == "branch" and usable:
                found, alternatives = resolve_branch(heard)
                if found:
                    branch_id = found
                    kept[slot] = found
                    kept.pop(CHOICES_SLOT, None)
                elif alternatives:
                    choices = tuple(alternatives)
                    kept[CHOICES_SLOT] = ",".join(choices)
        for step in self.steps:
            if not str(kept.get(step["slot"]) or "").strip():
                after = {k: v for k, v in kept.items() if k != CHOICES_SLOT}
                miss = step["phase"] == phase and after == before and not choices
                return self._result(self.say(step["ask"]), step["phase"], branch_id, kept, False,
                                    miss=miss, choices=choices)
        spoken = dict(kept)
        if branch_id:
            spoken["branch"] = branch_label(branch_id) or branch_id
        return self._result(self.say(self.confirm_line, **spoken), self.done_phase, branch_id, kept, False)

    def _result(
        self, say: str, phase: str, branch_id: str, slots: dict[str, str], handoff: bool,
        miss: bool = False, choices: tuple[str, ...] = (), outcome: str = "",
    ) -> StepResult:
        return StepResult(say, self.id, phase, branch_id, tuple(slots.items()), handoff, miss, choices, outcome)


class Catalog:
    def __init__(self, topics: list[Topic], missing: str, fallback: str):
        self.fillers: tuple[str, ...] = ()
        self.stt_ghosts: tuple[str, ...] = ()
        self.stt_open_hints: tuple[str, ...] = ()
        self.missing = missing
        self.fallback = fallback
        self._topics = topics
        self._by_id = {topic.id: topic for topic in topics}

    def get(self, topic_id: str) -> Topic:
        topic = self._by_id.get(topic_id)
        if topic is None:
            raise ScriptError(f"ไม่รู้จักเรื่อง {topic_id!r}")
        return topic

    def fallback_topic(self) -> Topic:
        return self.get(self.fallback)

    def stt_hints(self, phase: str = "") -> list[str]:
        """คำที่คาดว่าจะพูดในขั้นนี้ ไม่ระบุขั้น = ทุกเรื่อง (ใช้เมื่อไม่รู้ขั้น)"""
        return [word for topic in self._topics if not phase or phase in topic.stt_phases for word in topic.stt_hints]

    def match(self, heard: str, phase: str) -> Topic | None:
        for topic in self._topics:
            if topic.matches(heard, phase):
                return topic
        return None


def _load_lines(path: Path) -> dict[str, str]:
    """อ่านประโยค/ข้อความของเรื่องเป็นพจนานุกรมแบน คีย์→ข้อความ · รองรับสองรูปแบบ
    แบบแบน: {"คีย์": "ข้อความ"} · แบบจัดกลุ่ม: {"speech": {...}, "ticket": {...}} (กลุ่มไม่ใช่ส่วนของชื่อคีย์ ใช้จัดอ่านง่าย)
    ค่าเป็นรายการ = ต่อกันด้วยบรรทัดใหม่ · คีย์ที่ขึ้นต้นด้วย _ เป็นหมายเหตุ ข้ามไป · คีย์ซ้ำข้ามกลุ่มถือว่าผิด"""
    data = _read_json(path)
    lines: dict[str, str] = {}

    def add(key: str, value: object) -> None:
        if isinstance(value, list) and value and all(isinstance(x, str) for x in value):
            value = "\n".join(value)
        if not isinstance(value, str) or not value.strip():
            raise ScriptError(f"{path} ประโยค {key!r} ต้องเป็นข้อความที่ไม่ว่าง")
        if key in lines:
            raise ScriptError(f"{path} คีย์ {key!r} ซ้ำ (อยู่ในมากกว่าหนึ่งกลุ่ม)")
        _placeholders(value)
        lines[key] = value

    for key, value in data.items():
        if key.startswith("_"):
            continue
        if isinstance(value, dict):
            for inner_key, inner in value.items():
                if not inner_key.startswith("_"):
                    add(inner_key, inner)
        else:
            add(key, value)
    return lines


def _check_topic(topic: Topic) -> None:
    for role in topic.roles:
        if role not in topic.lines:
            raise ScriptError(f"เรื่อง {topic.id} ขาดประโยค {role!r} ใน script.json")
    for step in topic.steps:
        ask = step.get("ask")
        if ask not in topic.lines:
            raise ScriptError(f"เรื่อง {topic.id} ขั้น {step.get('phase')!r} ชี้ประโยค {ask!r} ที่ไม่มีในสคริป")
    for key in (topic.confirm_line, topic.done_line, topic.retry_line):
        if key and key not in topic.lines:
            raise ScriptError(f"เรื่อง {topic.id} ขาดประโยค {key!r}")
    for key in ("title", "overview", "requester", "actions", "ticket"):
        if key not in topic.lines:
            raise ScriptError(f"เรื่อง {topic.id} ขาด {key!r} ใน script.json")
    if not topic.prompt.strip():
        raise ScriptError(f"เรื่อง {topic.id} พรอมต์ว่าง")


def load(root: Path = TOPICS_DIR) -> Catalog:
    index = _read_json(root / "index.json")
    missing = str(index.get("missing") or "").strip()
    if not missing:
        raise ScriptError("topics/index.json ต้องมี missing")
    specs = index.get("topics")
    if not isinstance(specs, list) or not specs:
        raise ScriptError("topics/index.json ต้องมี topics อย่างน้อยหนึ่งเรื่อง")
    topics: list[Topic] = []
    for spec in specs:
        if not isinstance(spec, dict) or not spec.get("id"):
            raise ScriptError("แต่ละเรื่องต้องมี id")
        folder = root / str(spec["id"])
        prompt_path = folder / "prompt.txt"
        if not prompt_path.is_file():
            raise ScriptError(f"เรื่อง {spec['id']} ไม่มี prompt.txt")
        topic = Topic(spec, _load_lines(folder / "script.json"), prompt_path.read_text(encoding="utf-8").strip(), missing)
        _check_topic(topic)
        topics.append(topic)
    fillers = tuple(str(word) for word in index.get("fillers") or [])
    for topic in topics:
        topic.fillers = fillers
    catalog = Catalog(topics, missing, str(index.get("fallback") or ""))
    catalog.fillers = fillers
    # วลีที่ตัวถอดเสียงแต่งขึ้นเองเมื่อเสียงไม่ชัด (คำต้อนรับ/ท้ายคลิป) ไม่ใช่คำพูดของผู้โทร
    catalog.stt_ghosts = tuple(str(word) for word in index.get("stt_ghosts") or [])
    catalog.stt_open_hints = tuple(str(word) for word in index.get("stt_open_hints") or [])
    catalog.fallback_topic()
    for topic in topics:
        ref = topic.handoff_ref
        if not ref:
            continue
        target = catalog.get(str(ref.get("topic") or ""))
        line = str(ref.get("line") or "")
        if line not in target.lines:
            raise ScriptError(f"เรื่อง {topic.id} ชี้ประโยคโอน {line!r} ของเรื่อง {target.id} ที่ไม่มีในสคริป")
        topic._handoff_say = target.say(line)
    return catalog


catalog = load()


def say(role: str, **values: str) -> str:
    """ประโยคของเรื่องหลัก (สมัครสมาชิก) ตามชื่อบทบาทใน script.json"""
    return catalog.fallback_topic().say(role, **values)


def match(heard: str, phase: str):
    return catalog.match(heard, phase)


def render(topic_id: str, fields: dict[str, str]) -> str:
    chosen = topic_id or catalog.fallback
    return catalog.get(chosen).render(fields)


def keeps_case(topic_id: str) -> bool:
    return bool(topic_id) and catalog.get(topic_id).case


def result_name(topic_id: str, handoff: bool) -> str:
    if handoff:
        return "handoff"
    if topic_id and catalog.get(topic_id).call_result:
        return catalog.get(topic_id).call_result
    return "completed"
