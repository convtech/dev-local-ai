# Fitness First AI — ส่วน AI (ถาม-ตอบ IVR + flow)

โปรแกรม AI ที่โทรออกคุยกับลูกค้า (FastAGI พอร์ต 4573 + HTTP/SSE พอร์ต 8095) ใน repo นี้มีเฉพาะส่วน AI: ตัวคุย, flow, การจับชื่อสาขาด้วยเสียง, เสียงพูด (TTS) และเทสต์ ไม่มีสคริปต์ติดตั้งตู้, ไฟล์แผนงาน หรือข้อมูลลูกค้าจริง

## โครงสร้าง

| ที่อยู่ | คืออะไร |
|---|---|
| `ai-agent/app/main.py` | ตัวรับสาย FastAGI + ลำดับการคุย (flow) |
| `ai-agent/app/flows/fitness_first/script.json` | ข้อความที่ AI พูดทุกประโยค |
| `ai-agent/app/flows/fitness_first/stages.json` | ตัวเลือกคำตอบและคำใบ้ช่วยฟังของแต่ละขั้น (โหลดและตรวจโดย `script_data.py`) |
| `ai-agent/app/brain.py` | ส่งเสียงให้โมเดลฟัง/ตัดสินใจ (ผ่าน OpenRouter) |
| `ai-agent/app/phonetic.py`, `branches.json`, `branch_report.py` | จับชื่อสาขาจากเสียง (เทียบเสียงอ่าน) และรายงานการทดสอบ |
| `ai-agent/app/tts.py`, `verify.py`, `pronunciations.json` | สร้างเสียงพูด (Ara สำรอง edge-tts), ตรวจทานว่าเสียงอ่านตรงข้อความ, คำอ่านที่แก้เอง |
| `ai-agent/app/booking.py` | แปลงวัน/เวลานัด และประโยคยืนยัน |
| `ai-agent/app/leads.py` + SQLite | เก็บรายชื่อที่ต้องโทรและผลการโทร (ตัวอย่างข้อมูลปลอม: `data/leads.sample.csv`) |
| `ai-agent/tests/` | เทสต์ 386 ตัว |
| `deploy/extensions_fitness_ai.conf` | dialplan ของ Asterisk บนตู้จริงที่ส่งสายเข้า flow (เทสต์ `test_dialplan.py` อ่านไฟล์นี้) |
| `dev/` | ชุดทดสอบโทรบนเครื่อง: `docker-compose.yml` (Asterisk + ai-agent), `init-local.ps1`, ค่า Asterisk ใน `dev/asterisk/` (ไม่รวมไฟล์ SIP ที่สร้างเองซึ่งมีรหัสผ่าน) |
| `.env.example` | แม่แบบการตั้งค่า (คัดลอกเป็น `.env` แล้วใส่ `OPENROUTER_API_KEY`) |

ส่วนที่ **ไม่ได้อยู่ใน repo นี้**: ตัวรับสายเข้าแบบ AudioSocket (`inbound_live.py` ฯลฯ), สคริปต์ติดตั้งตู้ (`install.sh`), ตัวแปลง STT, เครื่องมือวัดเวลา และข้อมูลลูกค้าจริง

## รันเทสต์

```
cd ai-agent
python -m unittest discover -s tests -t .
```

ต้องใช้ Python 3.12+ และแพ็กเกจใน `ai-agent/requirements.txt` ผลที่คาดหวัง: `Ran 386 tests ... OK (skipped=1)`

## ทดสอบโทรบนเครื่อง (Docker + Asterisk + softphone)

ชุดทดสอบอยู่ใน `dev/` ดูขั้นตอนเต็มใน [dev/README.md](dev/README.md) ย่อๆ:

```
copy .env.example .env                       (แล้วใส่ OPENROUTER_API_KEY)
.\dev\init-local.ps1                         (สร้างค่า SIP เฉพาะเครื่อง ไม่ commit)
docker compose -f dev/docker-compose.yml up -d --build
docker exec fitness-ai-agent python leads_cli.py import /import/leads.sample.csv
```

แล้วตั้ง softphone (user `1001`, พอร์ต 5064, รหัสผ่านจาก `dev/asterisk/sip_local_peers.conf`) และโทร 1500 หรือ 1501

ข้อกำหนด: Docker Desktop และ image `asterisk11-dtls12:local` (Asterisk 11 สร้างไว้ต่างหาก ไม่ได้อยู่ใน repo นี้) ที่ทดสอบแล้วในชุดนี้: `init-local.ps1` สร้างไฟล์ได้, `docker compose config` ผ่าน, `docker build` ของ `ai-agent` ผ่าน ส่วนการเปิด stack และโทรจริงยังไม่ได้ทดสอบจากโฟลเดอร์นี้

ถ้ามี container ชื่อ `fitness-ai-agent` ค้างจากชุดเก่า ให้หยุดก่อน (`docker rm -f fitness-ai-agent`) ไม่งั้นชื่อชนกัน

## การตั้งค่าและความลับ

- ค่าทั้งหมดอยู่ใน `.env` (ดูรายการใน `.env.example`) ห้ามใส่คีย์ในโค้ดและห้ามขึ้น git (`.gitignore` ยกเว้น `.env` ไว้แล้ว)
- รายชื่อลูกค้าจริง (`data/*.csv` ยกเว้น `leads.sample.csv`) ห้ามขึ้น git
- เทสต์และตัวอย่างใช้ข้อมูลปลอมเท่านั้น

## แก้ข้อความที่ AI พูด

แก้ที่ `script.json` แล้วรันเทสต์ `tests/test_spoken_texts.py` จะแจ้งความต่างของประโยคที่เปลี่ยน การเปลี่ยนประโยคทำให้ต้องสร้างไฟล์เสียง TTS ใหม่ (ใช้เครดิต OpenRouter)
