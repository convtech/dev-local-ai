"""ส่ง event ของแต่ละสายออกทาง HTTP แบบ realtime (Server-Sent Events) + health check"""
import asyncio
import json
import sqlite3
import time
from collections import deque

from aiohttp import web

import config
import inbound_desk
import inbound_live
import inbound_store
import leads

_subscribers: set[asyncio.Queue] = set()
_recent: deque = deque(maxlen=200)  # ให้ผู้ที่เพิ่งเชื่อมต่อเห็นสายที่กำลังคุยอยู่


def tts_name() -> str:
    if config.TTS_PROVIDER == "local" and config.LOCAL_AI_URL:
        host = config.LOCAL_AI_URL.split("://", 1)[-1]
        backup = f" สำรอง {config.EDGE_TTS_VOICE}" if config.LOCAL_TTS_FALLBACK == "edge" else " ไม่มีเสียงสำรอง"
        return f"local ({host}){backup}"
    if config.TTS_PROVIDER == "ara":
        return f"{config.ARA_TTS_VOICE} ({config.ARA_TTS_MODEL}) สำรอง {config.EDGE_TTS_VOICE}"
    return config.EDGE_TTS_VOICE


def publish(call_id: str, type_: str, **data) -> None:
    event = {"call": call_id, "type": type_, "ts": time.time(), **data}
    _recent.append(event)
    for q in list(_subscribers):
        q.put_nowait(event)


async def _events(request: web.Request) -> web.StreamResponse:
    resp = web.StreamResponse(headers={
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    })
    await resp.prepare(request)
    q: asyncio.Queue = asyncio.Queue()
    _subscribers.add(q)
    try:
        cutoff = time.time() - 600
        for ev in list(_recent):
            if ev["ts"] >= cutoff:
                await resp.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
        while True:
            try:
                ev = await asyncio.wait_for(q.get(), timeout=15)
                await resp.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
            except asyncio.TimeoutError:
                await resp.write(b": ping\n\n")
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        _subscribers.discard(q)
    return resp


async def _health(_: web.Request) -> web.Response:
    return web.json_response({
        "ok": True, "llm_key": bool(config.OPENROUTER_API_KEY), "model": config.LLM_MODEL,
        "tts": tts_name(), "branches": len(config.BRANCHES),
    })


async def _inbound_session(request: web.Request) -> web.Response:
    uuid = request.query.get("uuid", "").strip()
    call = inbound_live.CALLS.get(uuid)
    if call is None:
        raise web.HTTPNotFound()
    view = inbound_desk.session_view(
        call.phone, call.name, call.lines, call.summary or "",
        call.handoff, call.visit,
    )
    return web.json_response(view)


async def _inbound_desk(request: web.Request) -> web.Response:
    uuid = request.query.get("uuid", "")
    html = f"""<!DOCTYPE html>
<html lang="th">
<head>
<meta charset="utf-8">
<title>Inbound desk</title>
</head>
<body>
<h1>สายเข้า</h1>
<div id="root">กำลังโหลด…</div>
<script>
const uuid = {json.dumps(uuid)};
function esc(s) {{
  return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
}}
function render(v) {{
  const ap = v.appointment
    ? esc(v.appointment.date) + " " + esc(v.appointment.time)
    : "—";
  const ex = v.exerp_preview ? esc(JSON.stringify(v.exerp_preview, null, 2)) : "—";
  const lines = (v.transcript || []).map(l => "<li>" + esc(l) + "</li>").join("");
  document.getElementById("root").innerHTML =
    "<p>ชื่อ: " + esc(v.name || "—") + "</p>" +
    "<p>เบอร์: " + esc(v.phone) + "</p>" +
    "<p>สรุป: " + esc(v.summary || "—") + "</p>" +
    "<p>โอนสาย: " + (v.handoff ? "ใช่" : "ไม่") + "</p>" +
    "<p>นัด: " + ap + "</p>" +
    "<pre>" + ex + "</pre>" +
    "<ul>" + lines + "</ul>";
}}
async function poll() {{
  if (!uuid) {{
    document.getElementById("root").textContent = "ไม่มี uuid ใน URL";
    return;
  }}
  try {{
    const r = await fetch("/inbound/session?uuid=" + encodeURIComponent(uuid));
    if (r.ok) {{
      render(await r.json());
    }} else {{
      document.getElementById("root").textContent = r.status === 404 ? "ไม่พบสาย" : "ผิดพลาด " + r.status;
    }}
  }} catch (e) {{
    document.getElementById("root").textContent = String(e);
  }}
}}
poll();
setInterval(poll, 1000);
</script>
</body>
</html>"""
    return web.Response(text=html, content_type="text/html")


async def _inbound_tickets(_: web.Request) -> web.Response:
    try:
        with leads._tx() as conn:
            inbound_store.ensure_schema(conn)
            tickets = inbound_store.list_tickets(conn)
    except (sqlite3.Error, OSError):
        raise web.HTTPServiceUnavailable(text="เปิดรายการตั๋วไม่ได้")
    return web.Response(text=inbound_desk.tickets_html(tickets), content_type="text/html")


async def _inbound_ticket(request: web.Request) -> web.Response:
    raw = request.query.get("id", "").strip()
    if not raw.isdigit():
        raise web.HTTPBadRequest(text="ไม่มีเลขตั๋ว")
    try:
        with leads._tx() as conn:
            inbound_store.ensure_schema(conn)
            ticket = inbound_store.get_ticket(conn, int(raw))
    except (sqlite3.Error, OSError):
        raise web.HTTPServiceUnavailable(text="เปิดตั๋วไม่ได้")
    if ticket is None:
        raise web.HTTPNotFound(text="ไม่พบตั๋ว")
    return web.Response(text=inbound_desk.ticket_html(ticket), content_type="text/html")


@web.middleware
async def _auth(request: web.Request, handler):
    # event มีบทสนทนาของลูกค้า → ตั้ง MONITOR_TOKEN แล้วเปิดด้วย http://host:8095/events?token=...
    if config.MONITOR_TOKEN and request.query.get("token") != config.MONITOR_TOKEN:
        raise web.HTTPUnauthorized(text="ต้องใส่ ?token=... (MONITOR_TOKEN)")
    return await handler(request)


def make_app() -> web.Application:
    app = web.Application(middlewares=[_auth])
    app.router.add_get("/events", _events)
    app.router.add_get("/health", _health)
    app.router.add_get("/inbound/session", _inbound_session)
    app.router.add_get("/inbound/desk", _inbound_desk)
    app.router.add_get("/inbound/tickets", _inbound_tickets)
    app.router.add_get("/inbound/ticket", _inbound_ticket)
    return app
