"""ราคาและระดับคลับที่พูดได้ — โมเดลห้ามแต่งตัวเลข ทุกประโยคมาจากไฟล์"""
import json
from dataclasses import dataclass
from pathlib import Path

KNOWN_BRANCH = "club_icon"


@dataclass(frozen=True)
class Package:
    id: str
    spoken: str


@dataclass(frozen=True)
class ClubOffer:
    branch_id: str
    spoken_name: str
    tier_spoken: str
    packages: tuple[Package, ...]


def load_offers(path: Path) -> dict[str, ClubOffer]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    offers = {}
    for branch_id, item in raw.items():
        packages = tuple(Package(p["id"], p["spoken"]) for p in item["packages"])
        if not packages or any(not p.spoken.strip() for p in packages):
            raise ValueError(f"{branch_id}: ต้องมีแพ็กเกจที่พูดได้")
        offers[branch_id] = ClubOffer(branch_id, item["spoken_name"].strip(), item["tier_spoken"].strip(), packages)
    return offers


def quote(offers: dict[str, ClubOffer], branch_id: str) -> str:
    offer = offers.get(branch_id)
    if offer is None:
        return "ขออภัยค่ะ ยังไม่มีข้อมูลราคาของสาขานี้ค่ะ"
    listed = " และ ".join(p.spoken for p in offer.packages)
    return f"สาขา{offer.spoken_name}อยู่ในกลุ่ม{offer.tier_spoken}ค่ะ {listed}ค่ะ"