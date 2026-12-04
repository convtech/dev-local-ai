"""ข้อมูลที่หน้าเจ้าหน้าที่ต้องเห็นก่อนรับสาย — ไม่เรนเดอร์ HTML ที่นี่"""
import inbound_store


def session_view(phone: str, name: str, lines: list[str], summary: str,
                 handoff: bool, visit: inbound_store.Visit | None) -> dict:
    return {
        "phone": phone,
        "name": name,
        "transcript": list(lines),
        "summary": summary,
        "handoff": handoff,
        "appointment": None if visit is None else {
            "branch_id": visit.branch_id,
            "date": visit.visit_date,
            "time": visit.visit_time,
        },
        "exerp_preview": None if visit is None else inbound_store.exerp_preview(name, visit),
    }


def _esc(value: str) -> str:
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def ticket_html(ticket: inbound_store.Ticket) -> str:
    lines = "".join(f"<li>{_esc(line)}</li>" for line in ticket.transcript.splitlines() if line)
    return f"""<!DOCTYPE html>
<html lang="th">
<head><meta charset="utf-8"><title>ตั๋ว #{ticket.id}</title></head>
<body>
<p><a href="/inbound/tickets">ตั๋วทั้งหมด</a></p>
<h1>ตั๋วโอนสาย #{ticket.id}</h1>
<p>ชื่อ: {_esc(ticket.name or "—")}</p>
<p>เบอร์: {_esc(ticket.phone or "—")}</p>
<p>สาขาที่สนใจ: {_esc(ticket.branch_label)}</p>
<p>แพ็กเกจที่สอบถาม: {_esc(ticket.package_label)}</p>
<p>ความต้องการ: {_esc(ticket.need)}</p>
<h2>สรุป</h2>
<p>{_esc(ticket.summary)}</p>
<h2>บทสนทนาทั้งหมด</h2>
<ul>{lines}</ul>
</body>
</html>"""


def tickets_html(tickets: list[inbound_store.Ticket]) -> str:
    if not tickets:
        body = "<p>ยังไม่มีตั๋ว</p>"
    else:
        items = "".join(
            f'<li><a href="/inbound/ticket?id={ticket.id}">ตั๋ว #{ticket.id}</a> '
            f'{_esc(ticket.phone)} {_esc(ticket.branch_label)} — {_esc(ticket.summary)}</li>'
            for ticket in tickets
        )
        body = f"<ul>{items}</ul>"
    return f"""<!DOCTYPE html>
<html lang="th">
<head><meta charset="utf-8"><title>ตั๋วโอนสาย</title></head>
<body>
<h1>ตั๋วโอนสาย</h1>
{body}
</body>
</html>"""