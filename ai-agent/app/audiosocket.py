"""โปรโตคอล AudioSocket ของ Asterisk: 1 ไบต์ชนิด + 2 ไบต์ความยาว big-endian + ข้อมูล
เสียงขาออกเป็น s16le 8 kHz เฟรมละ 20 ms = 320 ไบต์ ขาเข้าอาจเป็น ulaw/alaw ตามขาผู้โทร (ดู InboundDecoder)"""
import math
import struct
from collections import deque

try:
    import audioop
except ModuleNotFoundError:

    class _AudioopShim:
        @staticmethod
        def rms(fragment: bytes, width: int) -> int:
            n = len(fragment) // width
            if n == 0:
                return 0
            fmt = {1: f"{n}b", 2: f"<{n}h", 4: f"<{n}i"}[width]
            samples = struct.unpack(fmt, fragment[: n * width])
            return int(math.sqrt(sum(s * s for s in samples) / n))

    audioop = _AudioopShim()  # type: ignore[assignment,misc]

KIND_HANGUP = 0x00
KIND_UUID = 0x01
KIND_AUDIO = 0x10
KIND_ERROR = 0xFF
FRAME_BYTES = 320
FRAME_SEC = 0.02  # 320 ไบต์ที่ 8 kHz 16-bit


ULAW_FRAME_BYTES = 160
CODECS = ("auto", "ulaw", "alaw", "slin")


def _ulaw_sample(byte: int) -> int:
    byte = ~byte & 0xFF
    magnitude = (((byte & 0x0F) << 3) + 0x84) << ((byte & 0x70) >> 4)
    return (0x84 - magnitude) if byte & 0x80 else (magnitude - 0x84)


def _alaw_sample(byte: int) -> int:
    byte ^= 0x55
    value = (byte & 0x0F) << 4
    segment = (byte & 0x70) >> 4
    if segment == 0:
        value += 8
    else:
        value = (value + 0x108) << (segment - 1)
    return value if byte & 0x80 else -value


_ULAW_TO_SLIN = [struct.pack("<h", _ulaw_sample(b)) for b in range(256)]
_ALAW_TO_SLIN = [struct.pack("<h", _alaw_sample(b)) for b in range(256)]
_TABLES = {"ulaw": _ULAW_TO_SLIN, "alaw": _ALAW_TO_SLIN}


def to_slin(payload: bytes, codec: str = "auto") -> bytes:
    """Dial(AudioSocket/...) บน Asterisk 18 ส่งเสียงขาเข้าเป็น codec ของขาผู้โทร (ulaw 160 ไบต์ต่อ 20 ms)
    ส่วนขาออกยังรับ slin ได้ จึงแปลงเฉพาะขาเข้า · auto: ขนาดหาร 320 ลงตัวถือเป็น slin นอกนั้นเป็น ulaw"""
    if codec == "auto":
        codec = "slin" if len(payload) % FRAME_BYTES == 0 else "ulaw"
    if codec == "slin":
        return payload[: len(payload) // 2 * 2]
    table = _TABLES[codec]
    return b"".join(table[b] for b in payload)


class InboundDecoder:
    """แปลงเสียงขาเข้าของหนึ่งสายเป็น slin
    auto ตัดสินจากเฟรมเสียงแรกแล้วใช้ตลอดสาย: ขนาดหาร 320 ลงตัว = slin นอกนั้น = ulaw (ตู้จริงส่ง ulaw 160 ไบต์)
    alaw ยาวเท่า ulaw แยกจากขนาดไม่ได้ ต้องตั้ง AUDIOSOCKET_INBOUND_CODEC=alaw เอง"""

    def __init__(self, codec: str = "auto"):
        if codec not in CODECS:
            raise ValueError(f"AUDIOSOCKET_INBOUND_CODEC ต้องเป็น {'/'.join(CODECS)} (ได้ {codec!r})")
        self.codec = "" if codec == "auto" else codec

    @property
    def name(self) -> str:
        return self.codec or "auto"

    def decode(self, payload: bytes) -> bytes:
        if not self.codec and payload:
            self.codec = "slin" if len(payload) % FRAME_BYTES == 0 else "ulaw"
        return to_slin(payload, self.codec or "auto")


def _samples(pcm: bytes) -> tuple[int, ...]:
    n = len(pcm) // 2
    return struct.unpack(f"<{n}h", pcm[: n * 2])


def normalize(pcm: bytes, target_peak: int = 20000, max_gain: float = 8.0) -> bytes:
    """ขยายเสียงสายโทรศัพท์ที่เบา (สายจริงดังสุดราว 3400 จาก 32767) ให้พีคใกล้ target_peak
    จำกัดเกนไว้ไม่ให้ขยายเสียงรบกวนในช่วงที่แทบเงียบ"""
    samples = _samples(pcm)
    peak = max((abs(s) for s in samples), default=0)
    if peak == 0:
        return pcm[: len(samples) * 2]
    gain = min(max_gain, target_peak / peak)
    if gain <= 1.0:
        return pcm[: len(samples) * 2]
    return struct.pack(f"<{len(samples)}h", *(max(-32768, min(32767, int(s * gain))) for s in samples))


def upsample_2x(pcm: bytes) -> bytes:
    """8 kHz → 16 kHz แบบเส้นตรง (ไม่พึ่ง audioop.ratecv ซึ่งไม่มีใน Python 3.13)"""
    samples = _samples(pcm)
    if not samples:
        return b""
    out: list[int] = []
    for here, after in zip(samples, samples[1:] + samples[-1:]):
        out.append(here)
        out.append((here + after) // 2)
    return struct.pack(f"<{len(out)}h", *out)


def encode(kind: int, payload: bytes) -> bytes:
    return bytes([kind]) + len(payload).to_bytes(2, "big") + payload


def read_frame(data: bytes, offset: int) -> tuple[int, bytes, int] | None:
    if len(data) - offset < 3:
        return None
    kind = data[offset]
    size = int.from_bytes(data[offset + 1 : offset + 3], "big")
    end = offset + 3 + size
    if len(data) < end:
        return None
    return kind, data[offset + 3 : end], end


class Utterance:
    """ตัวจับคำพูดของผู้โทรหนึ่งสาย รับเฟรมขนาดใดก็ได้ แปลงเป็น slin แล้วตัดเป็นช่วง 20 ms เอง
    เก็บเสียงก่อนเริ่มพูด preroll_frames เฟรม พยางค์แรกที่เบาจะไม่ขาด และตัดความเงียบท้ายเหลือ tail_frames
    เสียงพูดรวมไม่ถึง min_speech_frames ถือเป็นเสียงรบกวน ทิ้งแล้วฟังต่อ (คืน "noise") ไม่ส่งไปถอดเสียง"""

    def __init__(
        self,
        barge_rms: int = 500,
        barge_frames: int = 3,
        silence_frames: int = 40,
        codec: str = "auto",
        speech_rms: int | None = None,
        preroll_frames: int = 15,
        tail_frames: int = 15,
        min_speech_frames: int = 1,
        max_frames: int = 0,
    ):
        self.barge_rms = barge_rms
        self.barge_frames = barge_frames
        self.silence_frames = silence_frames
        self.speech_rms = barge_rms if speech_rms is None else speech_rms
        self.tail_frames = tail_frames
        self.min_speech_frames = max(1, min_speech_frames)
        self.max_frames = max_frames
        self.decoder = InboundDecoder(codec)
        self.playing = False
        self.level = 0
        self._pending = b""
        self._before: deque[bytes] = deque(maxlen=max(0, preroll_frames) + barge_frames)
        self._reset()

    def _reset(self) -> None:
        self._loud_run = 0
        self._quiet_run = 0
        self._voiced = 0
        self._last_voiced = -1
        self._heard_speech = False
        self._chunks: list[bytes] = []
        self._before.clear()

    def start_playing(self) -> None:
        """เริ่มรอบพูดของบอท — ทิ้งเสียงของเทิร์นก่อน ไม่งั้นเทิร์นถัดไปจบทันทีด้วยเสียงเก่า"""
        self._reset()
        self._pending = b""
        self.playing = True

    @property
    def heard_speech(self) -> bool:
        return self._heard_speech

    @property
    def pcm(self) -> bytes:
        return b"".join(self._chunks[: self._last_voiced + 1 + self.tail_frames])

    def feed(self, payload: bytes) -> str:
        self._pending += self.decoder.decode(payload)
        result = "ignore"
        while len(self._pending) >= FRAME_BYTES:
            frame, self._pending = self._pending[:FRAME_BYTES], self._pending[FRAME_BYTES:]
            state = self._feed_frame(frame)
            if state == "endpoint":
                self._pending = b""
                return state
            if state != "ignore" and result != "collecting":
                result = state
        return result

    def _start(self, frame: bytes, voiced: int) -> str:
        self._heard_speech = True
        self._chunks = [*self._before, frame]
        self._before.clear()
        self._voiced = voiced
        self._last_voiced = len(self._chunks) - 1
        self._quiet_run = 0
        return "collecting"

    def _feed_frame(self, frame: bytes) -> str:
        self.level = audioop.rms(frame, 2)
        if self.playing:
            if self.level < self.barge_rms:
                self._loud_run = 0
                self._before.append(frame)
                return "ignore"
            self._loud_run += 1
            if self._loud_run < self.barge_frames:
                self._before.append(frame)
                return "ignore"
            self.playing = False
            return self._start(frame, self.barge_frames)
        voiced = self.level >= self.speech_rms
        if not self._heard_speech:
            if not voiced:
                self._before.append(frame)
                return "ignore"
            return self._start(frame, 1)
        self._chunks.append(frame)
        if voiced:
            self._voiced += 1
            self._last_voiced = len(self._chunks) - 1
            self._quiet_run = 0
        else:
            self._quiet_run += 1
        too_long = self.max_frames and len(self._chunks) >= self.max_frames
        if self._quiet_run < self.silence_frames and not too_long:
            return "collecting"
        if self._voiced < self.min_speech_frames:
            self._reset()
            return "noise"
        return "endpoint"