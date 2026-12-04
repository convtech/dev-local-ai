"""จับสาขาด้วยเสียง: เทียบสิ่งที่ลูกค้าพูดจริง (ถอดเสียงล้วน ไม่มีรายชื่อสาขามาชี้นำ) กับชื่อสาขาด้วย "โครงพยัญชนะ"

เหตุผล: AI ที่เห็นรายชื่อสาขาตอนฟังเสียงถูกชี้นำ — สายจริงลูกค้าพูด "พรอมานาด" แต่ได้ "พระราม 3/9" ทุกครั้ง (รายชื่อมีสาขา
พระราม 3 แห่ง) ทั้งที่ถอดเสียงล้วนได้ "พอมาน่า" "พรมานาถ" "พรหมนาถ" ซึ่งโครงพยัญชนะตรงกับชื่อสาขาจริง
โครงพยัญชนะ = ตัดสระ วรรณยุกต์ การันต์ และคำเติม แล้วรวมพยัญชนะที่ออกเสียงเหมือน/สลับกันบ่อยในเสียงสาย (ท/ธ/ถ/ด/ต, ร/ล, พ/ผ/ภ ฯลฯ)
ใช้แก้คำตอบของ AI เฉพาะเมื่อคำที่ได้ยินใกล้สาขาอื่นชัดเจนกว่าสาขาที่ AI เลือก — AI บอกไม่แน่ใจ (unclear) ไม่แตะ ปล่อยให้ถามซ้ำ"""
import re
from difflib import SequenceMatcher

import booking
import script_data

_GROUPS = {
    "p": "พผภปบ", "t": "ทธถฐฑฒดตฏฎ", "k": "กขคฆฅฃ", "s": "สศษซฉชฌ", "r": "รลฬ", "n": "นณ", "m": "ม", "w": "ว",
    "y": "ยญ", "g": "ง", "j": "จ", "f": "ฟฝ",
}  # อ ห ฮ ไม่อยู่ในตาราง = ตัดทิ้ง (อ เป็นที่วางสระ, ห เป็นอักษรนำที่ไม่ออกเสียง)
_CONSONANT = {c: key for key, chars in _GROUPS.items() for c in chars}
# คำเติมที่ลูกค้าพูดนำ/ท้ายชื่อสาขา — ไม่ใช่ส่วนของชื่อ
_FILLER = ("สาขา", "ครับ", "ค่ะ", "คะ", "ค่า", "ที่", "อ่า", "เอ่อ", "อืม", "คลับ", "เป็น", "ไป", "ก็", "นะ", "เดอะ", "ตรง", "ขอ", "อยาก", "จะ", "ลอง", "ไอ",
           "ตัว", "อ๋อ", "คือ", "แบบ", "โอเค", "ใช่", "อันนี้", "ประมาณ", "หน่อย")

# เกณฑ์จากการทดสอบกับผลถอดเสียงจริง + ชื่อสาขาทั้ง 36 แห่ง (ดู tests/test_phonetic.py)
MIN_SCORE = 0.75      # คำที่ได้ยินต้องใกล้ชื่อสาขาใหม่อย่างน้อยเท่านี้
MIN_MARGIN = 0.15     # และต้องนำสาขาอันดับสองอย่างน้อยเท่านี้ (ไม่งั้นกำกวม)
MIN_IMPROVEMENT = 0.25  # และต้องใกล้กว่าสาขาที่ AI เลือกอย่างน้อยเท่านี้

# ถามย้ำ: เสียงที่ได้ยินไม่ตรงสาขาที่เลือกเต็มๆ (ต่ำกว่า CERTAIN) และมีสาขาอื่นที่ใกล้เคียงอยู่ในช่วง ALT_WINDOW → ให้ลูกค้าเลือก
# CERTAIN: ชื่อ/คำที่ลูกค้าพูดทุกคำของทุกสาขาได้คะแนน 1.0 กับสาขาตัวเอง (tests/test_phonetic.py) จึงไม่ถามเมื่อเสียงชัด
CERTAIN = 0.9
MIN_ALTERNATIVE = 0.6
MIN_ALIAS_LENGTH = 4  # คำที่ลูกค้าอาจพูดที่โครงสั้นกว่านี้ (เช่น พลาซ่า = prs) เทียบแบบเป๊ะเท่านั้น — เทียบคล้ายๆ แล้วคะแนนเฟ้อ ดึงคำอื่นมาติดสาขานี้
# เกณฑ์ของข้อความอังกฤษหละกว่าไทย: ชื่ออังกฤษมีคำนำร่วมกันหลายสาขา (the mall …) คะแนนทุกสาขาจึงสูงใกล้กัน — และเมื่อเสียงสองทางไม่ตรงกัน
# ระบบแค่ถามย้ำ ไม่เปลี่ยนเงียบๆ (ดู brain.classify) การหละกว่าจึงเสี่ยงน้อย
LATIN_MARGIN = 0.10
LATIN_IMPROVEMENT = 0.10
MIN_LATIN = 6  # ข้อความอังกฤษสั้นกว่านี้ (ตัวอักษร) ไม่พอตัดสิน — ลูกค้าพูดชื่ออังกฤษ ถอดเสียงล้วนเป็นตัวละติน เทียบกับชื่ออังกฤษของสาขา
MIN_LENGTH = 3  # โครงพยัญชนะสั้นกว่านี้ (เช่น "ทปะ" = tp) ไม่พอแยกสาขา คะแนนเฟ้อง่าย — ไม่ตัดสิน ไม่ถามย้ำ
MIN_BEST = 0.7  # ถ้าเสียงที่ได้ยินไม่ใกล้สาขาไหนเลย (ดีที่สุดต่ำกว่านี้) = ฟังไม่ออก ไม่ใช่กำกวม — ไม่ถามย้ำ ให้ขั้นเดิมจัดการ
ALT_WINDOW = 0.25
MAX_ALTERNATIVES = 2


def skeleton(text: str) -> str:
    text = re.sub(r"\d+", lambda m: booking.thai_number(int(m.group(0))) if len(m.group(0)) <= 2 else "", text or "")
    text = re.sub(r"[^ก-๎]", "", text)
    for word in sorted(_FILLER, key=len, reverse=True):
        text = text.replace(word, "")
    text = re.sub(".์", "", text)  # พยัญชนะที่มีการันต์ (์) ไม่ออกเสียง เช่น พันธ์
    return "".join(_CONSONANT[c] for c in text if c in _CONSONANT)


def _latin(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _heard(text: str) -> tuple[str, str]:
    """(โครงพยัญชนะไทย, ตัวอักษรอังกฤษ) ของข้อความที่ได้ยิน — ส่วนที่สั้นเกินไปให้เป็นค่าว่าง (ไม่พอตัดสิน)"""
    sk, lat = skeleton(text), _latin(text)
    return (sk if len(sk) >= MIN_LENGTH else "", lat if len(lat) >= MIN_LATIN else "")


def _score(heard: tuple[str, str], branch: dict) -> float:
    sk, lat = heard
    best = 0.0
    for name in (branch["name"], *branch["aliases"]):
        if sk:
            want = skeleton(name)
            if len(want) >= MIN_ALIAS_LENGTH:
                best = max(best, SequenceMatcher(None, sk, want, autojunk=False).ratio())
            elif want and want == sk:
                best = 1.0
        if lat and len(_latin(name)) >= MIN_LATIN:
            best = max(best, SequenceMatcher(None, lat, _latin(name), autojunk=False).ratio())
    return best


def alternatives(heard_text: str, answer: str, branches: list[dict]) -> list[str]:
    """สาขาอื่นที่เสียงที่ลูกค้าพูดใกล้เคียงพอๆ กับ `answer` (เรียงจากใกล้สุด) — ว่าง = เสียงชัดพอ ไม่ต้องถามย้ำ
    ใช้เมื่อเสียงไม่ตรงสาขาที่เลือกเต็มๆ เช่น ลูกค้าพูด "พรอมานาด" ได้ยินเป็น "พรมาส" (ใกล้พระราม 3 และ The Promenade พอๆ กัน)"""
    heard = _heard(heard_text)
    if not any(heard) or answer not in {b["id"] for b in branches}:
        return []
    scores = {b["id"]: _score(heard, b) for b in branches}
    if scores[answer] >= CERTAIN:
        return []
    near = [(s, bid) for bid, s in scores.items() if bid != answer and s >= MIN_ALTERNATIVE and scores[answer] - s <= ALT_WINDOW]
    if max([scores[answer], *(s for s, _ in near)]) < MIN_BEST:
        return []
    return [bid for _, bid in sorted(near, reverse=True)[:MAX_ALTERNATIVES]]


def confirms(heard_text: str, answer: str, candidates: list[str], branches: list[dict]) -> bool:
    """เสียงที่ถอดล้วนสนับสนุน `answer` ชัดเจนในหมู่ `candidates` ไหม — ใช้ตรวจคำตอบรอบถามย้ำ (AI ถูกบีบให้เลือกจากตัวเลือก
    แม้ลูกค้าพูดสาขาอื่น) · ต้องครบทุกข้อ: คะแนนถึง MIN_SCORE · ชนะ "ทุกสาขา" ใน branches เด็ดขาด (รวมสาขานอกตัวเลือก — ลูกค้าอาจพูดสาขาที่
    ไม่ได้ถูกเสนอ ตัวเลือกที่เสียงคล้ายต้องไม่ผ่านเพียงเพราะชนะตัวเลือกอื่น) · และนำตัวเลือกอื่นอย่างน้อย MIN_MARGIN หรือตรงชื่อ/คำเรียกเป๊ะ (CERTAIN —
    กลุ่มชื่อซ้ำ เช่น พระราม 2/3/9 พูดชื่อเต็มแล้วยังนำไม่ถึง MIN_MARGIN) · ข้อความสั้นเกินไป = False"""
    heard = _heard(heard_text)
    if not any(heard) or answer not in candidates:
        return False
    by_id = {b["id"]: b for b in branches}
    if any(c not in by_id for c in candidates):
        return False
    scores = {bid: _score(heard, b) for bid, b in by_id.items()}
    mine = scores[answer]
    if mine < MIN_SCORE or any(s >= mine for bid, s in scores.items() if bid != answer):
        return False
    rival = max((scores[c] for c in candidates if c != answer), default=0.0)
    return mine >= CERTAIN or mine - rival >= MIN_MARGIN


def supports(heard_text: str, branch_id: str, branches: list[dict]) -> bool:
    """เสียงที่ถอดล้วนมีอะไรรองรับสาขาที่ AI เลือกไหม (ใกล้ถึง MIN_ALTERNATIVE) — ไม่รองรับ = AI เห็นรายชื่อแล้วแต่งชื่อสาขาเอง
    ข้อความสั้นเกินไป/สาขาไม่รู้จัก = ไม่มีหลักฐานค้าน คืน True (ใช้คำตอบของ AI ตามเดิม)"""
    heard = _heard(heard_text)
    by_id = {b["id"]: b for b in branches}
    if not any(heard) or branch_id not in by_id:
        return True
    branch = by_id[branch_id]
    # ชื่อสั้น (โครงพยัญชนะสั้นกว่า MIN_ALIAS_LENGTH) เทียบคล้ายๆ ไม่ได้ — แต่ถ้าชื่อ/คำเรียกของสาขาอยู่ในประโยคเป๊ะ (มีคำอื่นพ่วง) ถือว่ารองรับ
    return _score(heard, branch) >= MIN_ALTERNATIVE or any(_contains(heard, name) for name in (branch["name"], *branch["aliases"]))


def clarify_text(branch_ids: list[str], by_id: dict[str, dict]) -> str:
    """ประโยคถามย้ำ: "ขออภัยค่ะ ลูกค้าหมายถึง A หรือ B คะ" (3 ตัวเลือก: A B หรือ C)"""
    # ทุกตัวเลือกคั่นด้วย "หรือ" (เว้นวรรคอย่างเดียวฟังเหมือนชื่อเดียว) และใช้ชื่อเต็มถ้ามี (clarify_name) — ประโยคยืนยันนัดยังใช้ name
    names = [by_id[b].get("clarify_name") or by_id[b]["name"] for b in branch_ids]
    listed = " หรือ ".join(names)
    return script_data.text("clarify_branch", choices=listed)


def _latin(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _contains(heard: tuple[str, str], phrase: str) -> bool:
    """วลี (ไทยเทียบด้วยโครงพยัญชนะ อังกฤษเทียบตัวอักษร) ปรากฏอยู่ในข้อความที่ได้ยินไหม — วลีสั้นเกินไปไม่นับ"""
    sk, lat = skeleton(phrase), _latin(phrase)
    return (len(sk) >= MIN_LENGTH and sk in heard[0]) or (len(lat) >= 4 and lat in heard[1])


def distinguishing_aliases(branch: dict, common_words: list[str]) -> list[str]:
    """ชื่อ/คำเรียกของสาขาที่ยาวกว่าคำร่วมทุกคำ (เช่น "เมกา บางนา" ยาวกว่า "บางนา") — พูดคำพวกนี้ = บอกชัดว่าหมายถึงสาขานี้"""
    thai = max((len(skeleton(w)) for w in common_words), default=0)
    latin = max((len(_latin(w)) for w in common_words), default=0)
    return [a for a in (branch["name"], *branch["aliases"]) if len(skeleton(a)) > thai or len(_latin(a)) > latin]


def ambiguous_alternatives(heard_text: str, answer: str, groups: list[dict], by_id: dict[str, dict]) -> list[str] | None:
    """ชื่อสั้นที่ใช้ร่วมกันหลายสาขา: ลูกค้าพูดแค่คำร่วม (เช่น "บางนา") ไม่พูดส่วนที่ต่าง ("เมกา"/"เซ็นทรัล") → สาขาอื่นในกลุ่มที่ต้องถามย้ำ
    heard_text = ถอดเสียงล้วน (ไม่มีรายชื่อสาขาชี้นำ) เท่านั้น — ที่ AI ถอดตอนเลือกคำตอบถูกรายชื่อชี้นำ (ได้ยิน "พรมาส" แต่เขียน "พระรามสาม")
    ใช้เป็นหลักฐานไม่ได้ · ถอดเสียงล้วนล้มเหลว (ว่าง) ให้ส่งข้อความของ AI มาแทน
    คืน None = ไม่เกี่ยวกับกลุ่มคำร่วมใดเลย (ให้ใช้เกณฑ์เทียบเสียงทั่วไป) · [] = เกี่ยวแต่ชัดเจนแล้ว · รายการ = ต้องถามย้ำ"""
    heard = (skeleton(heard_text), _latin(heard_text))
    for group in groups:
        if answer not in group["branches"] or not any(_contains(heard, w) for w in group["words"]):
            continue
        if any(_contains(heard, a) for a in distinguishing_aliases(by_id[answer], group["words"])):
            return []
        return [b for b in group["branches"] if b != answer][:MAX_ALTERNATIVES]
    return None


def unverified_group_alternatives(plain: str, answer: str, groups: list[dict], by_id: dict[str, dict]) -> list[str]:
    """สาขาที่เลือกอยู่ในกลุ่มชื่อซ้ำ แต่ถอดเสียงล้วน (ใช้ได้) ไม่มีชื่อที่แยกสาขาได้ (distinguishing_aliases) = ยังไม่รู้ว่าลูกค้าหมายถึงสาขาไหน
    → สาขาอื่นในกลุ่มที่ต้องถามย้ำ แม้ไม่ได้ยินคำร่วมของกลุ่มเลย (สายจริง: พูด "คริสตัล" ถอดล้วนเพี้ยนเป็น "ดักกิตตัน" — ambiguous_alternatives
    หาคำร่วมไม่เจอจึงปล่อยผ่าน) · ถอดเสียงล้วนว่าง/สั้นเกินไป หรือสาขาไม่อยู่ในกลุ่มใด = [] (ไม่มีหลักฐานให้ถาม)"""
    if not any(_heard(plain)):
        return []
    heard = (skeleton(plain), _latin(plain))
    for group in groups:
        if answer not in group["branches"]:
            continue
        branch = by_id[answer]
        # ชื่อที่ยาวกว่าคำร่วม (distinguishing_aliases) + ชื่อที่ไม่มีคำร่วมอยู่ในตัวเลย (เช่น "ราชพฤกษ์" สั้นกว่า "คริสตัล" แต่บอกสาขาชัด)
        shared = [(skeleton(w), _latin(w)) for w in group["words"]]
        own = [a for a in (branch["name"], *branch["aliases"]) if not any((s and s in skeleton(a)) or (lat and lat in _latin(a)) for s, lat in shared)]
        if any(_contains(heard, a) for a in (*distinguishing_aliases(branch, group["words"]), *own)):
            return []
        return [b for b in group["branches"] if b != answer][:MAX_ALTERNATIVES]
    return []


def _compact(text: str) -> str:
    return "".join((text or "").split()).casefold()


def _own_words(branch: dict, group_words: list[str]) -> list[str]:
    """ส่วนของชื่อ/คำเรียกที่เหลือเมื่อตัดคำร่วมของกลุ่มออก เช่น "เมกา บางนา" → "เมกา" ใช้ฟังคำตอบรอบถามย้ำ"""
    words = []
    for name in (branch["name"], *branch["aliases"]):
        rest = _compact(name)
        for shared in group_words:
            rest = rest.replace(_compact(shared), "")
        if len(rest) >= 2:
            words.append(rest)
    return words


def _pick_from_choices(heard_text: str, choices: list[str], by_id: dict[str, dict], groups: list[dict]) -> str:
    """คำตอบรอบถามย้ำ: เลือกได้เฉพาะสาขาที่เสนอ — พูดส่วนที่ต่าง ("เมกา"/"เซ็นทรัล") ได้แม้สั้นเกินเทียบเสียง"""
    shared = [w for g in groups if set(choices) & set(g["branches"]) for w in g["words"]]
    text = _compact(heard_text)
    hit = [bid for bid in choices if any(w in text for w in _own_words(by_id[bid], shared))]
    if len(hit) == 1:
        return hit[0]
    heard = _heard(heard_text)
    if not any(heard):
        return ""
    scores = sorted(((_score(heard, by_id[bid]), bid) for bid in choices), reverse=True)
    top, top_id = scores[0]
    second = scores[1][0] if len(scores) > 1 else 0.0
    return top_id if top >= MIN_ALTERNATIVE and top - second >= MIN_MARGIN else ""


FUZZY_MIN_SKELETON = 4  # โครงพยัญชนะสั้นกว่านี้ เทียบความใกล้เคียงไม่ได้ ("บัตร KPN" เคยถูกจับเป็นสาขา AIA) จับได้เมื่อชื่อปรากฏตรงๆ เท่านั้น
EMBEDDED_MIN_SKELETON = 4  # คำเรียกที่โครงพยัญชนะสั้นกว่านี้ (เช่น "เอชคิว") ซ้อนอยู่ในประโยคยาวที่ถอดเพี้ยนง่าย นับเมื่อพูดคำนั้นคำเดียวเท่านั้น


def _longest_contained(heard: tuple[str, str], branches: list[dict], min_embedded: int = 0) -> list[str]:
    """สาขาที่ชื่อ/คำเรียกปรากฏในประโยคเป๊ะ เลือกที่ชื่อยาวสุด ("ไอคอนสยาม" ชนะ "สยาม") — เสมอกันคืนทุกสาขาที่เสมอ"""
    best, ids = 0, []
    for branch in branches:
        length = max(
            (len(skeleton(n)) for n in (branch["name"], *branch["aliases"])
             if _contains(heard, n) and (len(skeleton(n)) >= min_embedded or heard[0] == skeleton(n))),
            default=0,
        )
        if length > best:
            best, ids = length, [branch["id"]]
        elif length and length == best:
            ids.append(branch["id"])
    return ids


LITERAL_MIN_CHARS = 3  # ชื่อเรียกสั้นกว่านี้ (ตัวอักษร) ปนอยู่ในคำอื่นง่ายเกินไป ไม่ใช้เทียบตรงๆ


def _literal_names(heard_text: str, branches: list[dict], extra: dict[str, list[str]] | None = None) -> list[str]:
    """สาขาที่ชื่อหรือคำเรียกปรากฏเป๊ะในประโยค (ตัดช่องว่าง) เลือกชื่อที่ยาวสุด เสมอกันคืนทุกสาขาที่เสมอ
    extra = คำเรียกเพิ่มเฉพาะสายเข้า (id สาขา -> คำ)"""
    text = "".join((heard_text or "").split()).casefold()
    best, ids = 0, []
    for branch in branches:
        names = (branch["name"], *branch["aliases"], *(extra or {}).get(branch["id"], ()))
        length = max(
            (len(w) for w in ("".join(str(n).split()).casefold() for n in names)
             if len(w) >= LITERAL_MIN_CHARS and w in text),
            default=0,
        )
        if length > best:
            best, ids = length, [branch["id"]]
        elif length and length == best:
            ids.append(branch["id"])
    return ids


def pick_any_branch(
    heard_text: str,
    branches: list[dict],
    groups: list[dict],
    strict: bool = False,
    choices: tuple[str, ...] | list[str] = (),
    extra_aliases: dict[str, list[str]] | None = None,
) -> tuple[str, list[str]]:
    """จับสาขาจากคำที่ได้ยินโดยไม่มีคำตอบตั้งต้น (ต่างจาก pick_branch ที่ต้องมีคำตอบของ AI) — คืน (สาขา, สาขาที่ต้องถามย้ำ)
    ไม่แน่ใจคืน ("", []) ให้ขั้นเดิมถามซ้ำ · strict = ประโยคที่ไม่ได้ตอบคำถามสาขาตรงๆ (เช่น บอกของที่หาย) รับเฉพาะชื่อที่อยู่ในประโยคเป๊ะ
    หรือคะแนนถึง CERTAIN กันคำอย่าง "บัตร" ถูกนับเป็นสาขา · ชื่อสั้นที่ใช้ร่วมกันหลายสาขา (กลุ่ม ambiguous) คืนตัวเลือกให้ถามย้ำ"""
    by_id = {b["id"]: b for b in branches}
    choices = [c for c in choices if c in by_id]
    if choices:
        picked = _pick_from_choices(heard_text, choices, by_id, groups)
        if picked:
            return picked, []
    # ชื่อเรียกสั้นๆ ("ไอคอน") โครงพยัญชนะสั้นกว่าที่เทียบเสียงได้ จึงดูจากตัวอักษรที่ปรากฏในประโยคก่อน
    literal = _literal_names(heard_text, branches, extra_aliases)
    heard = _heard(heard_text)
    if not any(heard) and not literal:
        return "", []
    scores = sorted(((_score(heard, b), b["id"]) for b in branches), reverse=True)
    (top, top_id), (second, second_id) = scores[0], scores[1]
    short_guess = False
    contained = literal or _longest_contained(heard, branches, EMBEDDED_MIN_SKELETON)
    if len(contained) == 1:
        candidate = contained[0]
    elif len(contained) > 1:
        return "", contained[:MAX_ALTERNATIVES]
    elif top >= CERTAIN and top > second:
        candidate = top_id
    elif not strict and top >= MIN_SCORE and top - second >= MIN_MARGIN:
        candidate = top_id
        short_guess = len(heard[0]) < FUZZY_MIN_SKELETON
    else:
        return "", []
    shared = ambiguous_alternatives(heard_text, candidate, groups, by_id)
    if shared:
        return "", [candidate, *shared][:MAX_ALTERNATIVES + 1]
    if short_guess:
        return "", []
    return candidate, []


def pick_branch(heard_text: str, llm_answer: str, branches: list[dict]) -> str:
    """คืนสาขาที่ควรใช้: คำตอบของ AI (llm_answer) ยกเว้นเมื่อคำที่ลูกค้าพูดจริง (heard_text) ใกล้สาขาอื่นชัดเจนกว่ามาก"""
    heard = _heard(heard_text)
    if not any(heard) or llm_answer not in {b["id"] for b in branches}:
        return llm_answer
    scores = sorted(((_score(heard, b), b["id"]) for b in branches), reverse=True)
    (top, top_id), (second, _) = scores[0], scores[1]
    chosen = dict((bid, s) for s, bid in scores)[llm_answer]
    latin_only = not heard[0]
    margin, improvement = (LATIN_MARGIN, LATIN_IMPROVEMENT) if latin_only else (MIN_MARGIN, MIN_IMPROVEMENT)
    if top_id != llm_answer and top >= MIN_SCORE and top - second >= margin and top - chosen >= improvement:
        return top_id
    return llm_answer
