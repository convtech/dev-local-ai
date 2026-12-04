# Docker dev stack (ทดสอบบนเครื่องด้วย Docker Desktop)

โฟลเดอร์ `dev/` คือชุด Asterisk + ai-agent สำหรับทดสอบบนเครื่องนักพัฒนาเท่านั้น (ไม่ใช่ชุดติดตั้งบนตู้จริง — ดู [deploy/README.md](../deploy/README.md)) ภาพรวมโปรเจกต์ดู [README.md](../README.md)

## เริ่มใช้งาน (dev บน Docker Desktop)

รันคำสั่งทั้งหมดจาก**รากของ repo นี้** (โฟลเดอร์ที่มี `ai-agent/`, `dev/`, `.env.example`) — ไฟล์ compose อยู่ที่ `dev/docker-compose.yml` ส่วน `.env` อยู่ที่รากเหมือนเดิม

1. ต้องมี image `asterisk11-dtls12:local` (build จาก `C:\asterisk-softphone`: `docker compose build asterisk`)
2. `copy .env.example .env` แล้วใส่ `OPENROUTER_API_KEY` และ `AGENT_NAME=กวิณธิดา` (ชื่อ AI ที่ใช้แนะนำตัว "ดิฉัน กวิณธิดา จาก Fitness First")
3. สร้างค่าเฉพาะเครื่อง (IP ของเครื่อง + peer ทดสอบ 1001 รหัสผ่านสุ่ม):
   ```powershell
   .\dev\init-local.ps1
   ```
   รหัสผ่านอยู่ในไฟล์ `dev\asterisk\sip_local_peers.conf` (ไม่ถูก commit) — ย้ายเครือข่ายแล้ว IP เปลี่ยน ให้รันซ้ำแล้ว `docker compose -f dev/docker-compose.yml restart asterisk`
4. `docker compose -f dev/docker-compose.yml up -d --build`
5. นำเข้ารายชื่อทดสอบ: `docker exec fitness-ai-agent python leads_cli.py import /import/leads.sample.csv`
6. ตั้ง softphone (MicroSIP / Zoiper): user `1001` @ `<IP เครื่อง>:5064` UDP · รหัสผ่านจากข้อ 3
7. โทร **1500** (ลูกค้าชื่อเพลง) หรือ **1501** (ลูกค้าชื่อตัน) จาก softphone = จำลองว่า AI โทรหาลูกค้าเบอร์นั้น AI จะทักชื่อตามเบอร์ พูดตอบได้เลยหลัง AI ถามจบ (ไม่มีเสียงติ๊ด)
   หรือสั่งให้ระบบโทรออกหา softphone:
   ```bash
   docker exec fitness-asterisk asterisk -rx "channel originate SIP/1001 extension 1500@fitness-booking"
   docker logs -f fitness-ai-agent
   ```
8. ดูผล: `docker exec fitness-ai-agent python leads_cli.py callbacks` / `appointments`

### ทดสอบทั้งสายโดยไม่ต้องมีคนพูด

```bash
docker exec fitness-ai-agent python selftest_audio.py 1500
docker exec fitness-asterisk asterisk -rx "channel originate Local/1500@fitness-booking extension s@fitness-selftest"
docker logs -f fitness-ai-agent
```
ลูกค้าจำลองตอบครบทุกขั้นแล้วยืนยัน (พรุ่งนี้ช่วงเย็น สาขาแรกใน `branches.json`) — ใช้ตรวจว่า stack ทั้งชุดทำงานต่อกันได้

## Extensions (context `fitness`, เฉพาะ softphone ทดสอบ)

| Ext | ใคร/อะไร |
|---|---|
| 1001 | softphone ทดสอบ (รหัสผ่านสุ่ม ดูข้อ 3) |
| 1500 | จำลอง AI โทรหาลูกค้าเบอร์ 1500 (เพลง — จาก [data/leads.sample.csv](../data/leads.sample.csv)) |
| 1501 | จำลอง AI โทรหาลูกค้าเบอร์ 1501 (ตัน) |
| 1599 | echo test |

## พอร์ต (แยกจาก test-hospital / asterisk-softphone จึงรันพร้อมกันได้)

| พอร์ต | ใช้ทำ |
|---|---|
| 5064 udp/tcp | SIP |
| 14000–14100 udp | RTP |
| 127.0.0.1:8096 | `/health` และ `/events` (SSE) ของ ai-agent — เปิดเฉพาะเครื่องนี้ |

Firewall (ถ้าเข้าจากเครื่องอื่น, รัน Administrator):
```
netsh advfirewall firewall add rule name="FitnessFirst IVR TCP" dir=in action=allow protocol=TCP localport=5064
netsh advfirewall firewall add rule name="FitnessFirst IVR UDP" dir=in action=allow protocol=UDP localport=5064,14000-14100
```
