"""FastAGI (agi://host:4573/<script>) แบบ asyncio — มีเฉพาะคำสั่งที่ใช้ใน demo"""
import asyncio
import logging
import re

log = logging.getLogger("agi")

_RESULT = re.compile(r"^(\d{3}) result=(-?\d+)(?: \((.*?)\))?(.*)$")


class Hangup(Exception):
    """ผู้โทรวางสายแล้ว / Asterisk ปิด connection"""


class AGI:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer
        self.env: dict[str, str] = {}
        self.hungup = False

    async def read_env(self) -> None:
        while True:
            line = await self._readline()
            if not line:
                break
            key, _, value = line.partition(":")
            self.env[key.strip()] = value.strip()

    @property
    def script(self) -> str:
        # agi_network_script = "receptionist" จาก agi://ai-agent:4573/receptionist
        return self.env.get("agi_network_script", "").strip("/")

    async def _readline(self) -> str:
        raw = await self.reader.readline()
        if not raw:
            raise Hangup("connection closed")
        return raw.decode("utf-8", "replace").rstrip("\r\n")

    async def command(self, cmd: str) -> tuple[int, str, str]:
        """ส่งคำสั่ง AGI คืน (result, ข้อความในวงเล็บ, ส่วนที่เหลือ เช่น endpos=...)"""
        if self.hungup:
            raise Hangup("channel hung up")
        log.debug(">> %s", cmd)
        self.writer.write((cmd + "\n").encode("utf-8"))
        await self.writer.drain()
        while True:
            line = await self._readline()
            log.debug("<< %s", line)
            if line.startswith("HANGUP"):
                # Asterisk แจ้งว่าสายหลุด (AGISIGHUP) — ยังต้องอ่าน response ของคำสั่งต่อ
                self.hungup = True
                continue
            if line.startswith("520-"):
                while not (await self._readline()).startswith("520 "):
                    pass
                raise RuntimeError(f"AGI invalid syntax: {cmd}")
            m = _RESULT.match(line)
            if not m:
                if line.startswith("511"):
                    raise Hangup("dead channel")
                raise RuntimeError(f"AGI unexpected reply {line!r} to {cmd!r}")
            result = int(m.group(2))
            if result == -1:
                self.hungup = True
                raise Hangup(f"{cmd} -> -1")
            return result, m.group(3) or "", m.group(4).strip()

    @staticmethod
    def quote(value: str) -> str:
        return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'

    async def answer(self) -> None:
        await self.command("ANSWER")

    async def stream_file(self, path_no_ext: str) -> None:
        await self.command(f"STREAM FILE {self.quote(path_no_ext)} \"\"")

    async def record_file(self, path_no_ext: str, max_sec: int, silence_sec: int) -> str:
        """อัดเสียงเป็น <path>.wav (8kHz) หยุดเมื่อเงียบ silence_sec วินาที หรือกด #
        คืนเหตุที่หยุด เช่น "timeout" (เงียบ/ครบเวลา), "dtmf", "hangup" พร้อม endpos"""
        result, why, rest = await self.command(
            f"RECORD FILE {self.quote(path_no_ext)} wav \"#\" {max_sec * 1000} s={silence_sec}"
        )
        return f"result={result} ({why}) {rest}".strip()

    async def exec_app(self, app: str, args: str = "") -> int:
        """EXEC <แอป dialplan> — คืน result (0 = สำเร็จ, -2 = ไม่มีแอปนี้)"""
        result, _, _ = await self.command(f"EXEC {app} {args}".strip())
        return result

    async def set_music(self, on: bool) -> None:
        """เพลงรอสาย (musiconhold class default) เล่นต่อระหว่างที่ AGI ทำงานอื่น"""
        await self.command(f"SET MUSIC {'on' if on else 'off'}")

    async def set_variable(self, name: str, value: str) -> None:
        await self.command(f"SET VARIABLE {name} {self.quote(value)}")

    async def get_variable(self, name: str) -> str:
        result, value, _ = await self.command(f"GET VARIABLE {name}")
        return value if result == 1 else ""

    async def verbose(self, msg: str) -> None:
        try:
            await self.command(f"VERBOSE {self.quote(msg)} 1")
        except Hangup:
            pass

    async def close(self) -> None:
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:
            pass
