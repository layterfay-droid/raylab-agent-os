# `raylab-agent-os` (คู่มือฉบับภาษาไทย)

**พิมพ์เขียวระบบปฏิบัติการสำหรับทีม AI Agent ที่ใช้งานจริงบนคลัสเตอร์หลายเครื่อง** — แยกโค้ดออกจากค่าตั้งค่าส่วนตัว โฮสต์ รหัสผ่าน และฐานข้อมูลจริงอย่างสะอาด พร้อมเปิดเป็นโอเพนซอร์สอย่างปลอดภัย

> **ภาษา:** [English (`README.md`)](README.md) | ภาษาไทย (ไฟล์นี้) | [ตัวอย่างกฎจริงภาษาไทยฉบับคัดกรอง (`AGENTS.raylab-th.md`)](blueprint/rules/examples/AGENTS.raylab-th.md)

---

## ติดตั้งง่ายใน 1 Prompt สำหรับ AI Agent (แนะนำสำหรับมือใหม่)

ไม่ได้เป็นสายเขียนโค้ดหรือเพิ่งตามมาจาก YouTube? **ไม่ต้องนั่งไล่อ่านเอง 100 กว่าไฟล์ครับ** — ก๊อปปี้ข้อความด้านล่างไปวางใน **Antigravity**, **Cursor** หรือ **Claude Code** ได้เลย ตัว AI จะช่วยเข้าไปสำรวจรีโป อธิบายเป็นภาษาคน และถามก่อนลงมือทุกขั้นตอนอย่างปลอดภัย:

```text
ช่วยเข้าไปสำรวจ https://github.com/layterfay-droid/raylab-agent-os.git แล้วช่วยฉันเลือกนำไปใช้งานอย่างปลอดภัยที
อธิบายเป็นภาษาไทยง่าย ๆ สำหรับคนไม่ใช่สายเขียนโค้ด ไม่ต้องยกชื่อไฟล์ทั้งหมดมาพร้อมกัน

ขอให้ยึดกติกาความปลอดภัยนี้ก่อน:
1. ให้ clone ไว้ในโฟลเดอร์โปรเจกต์ปกติเท่านั้น (ห้าม clone เข้าไปใน ~/.gemini/)
2. ห้ามเขียนทับกฎ สกิล หรือไฟล์ตั้งค่าเดิมของฉันก่อนถาม และให้สำรองไฟล์เดิมไว้ก่อนเสมอ
3. ก่อนติดตั้ง ให้ถามฉันก่อนว่าจะเลือกทางไหน:
   (a) Rules + Notebook อย่างเดียว — คัดลอก blueprint/rules/AGENTS.example.md และ blueprint/rules/notebook.example.md (ดูตัวอย่างภาษาไทยประกอบได้ที่ blueprint/rules/examples/AGENTS.raylab-th.md) แล้วช่วยกรอกช่อง <...> ให้เข้ากับงานของฉัน
   (b) Swarm Playbook อย่างเดียว — นำ blueprint/skills/raylab-swarm/SKILL.md (และตัวเลือกเสริม blueprint/templates/swarm-team.SKILL.md.tmpl) ไปติดตั้งในโฟลเดอร์ skills
   (c) Full Core install — รัน ./install.sh --dry-run ดูก่อน แล้วสรุปให้ฉันฟังว่าจะสร้างหรือเชื่อมไฟล์อะไรบ้าง รอฉันอนุมัติก่อนรัน ./install.sh --core จากนั้นช่วยแนะนำการตั้งค่า config/cluster.example.json และ secrets.env (ห้ามโชว์หรือ commit รหัสผ่าน/API key)
4. เริ่มจากสรุปสั้น ๆ ว่าแต่ละตัวเลือกเหมาะกับใคร (3–5 บรรทัด) แล้วถามฉันว่าจะเลือกข้อไหน
```

| ทางเลือก | เหมาะกับใคร | สิ่งที่จะได้ใช้งาน |
| :--- | :--- | :--- |
| **(a) Rules + Notebook อย่างเดียว** | อยากได้วินัย AI และสมุดจดหน้างานภายใน 2 นาที | `blueprint/rules/AGENTS.example.md`, `blueprint/rules/notebook.example.md` |
| **(b) Swarm Playbook อย่างเดียว** | อยากได้สูตรจัดทีมหลายเอเจนต์ (`/swarm`) | `blueprint/skills/raylab-swarm/SKILL.md` (+ แม่แบบ `swarm-team.SKILL.md.tmpl`) |
| **(c) Full Core install** | ใช้เต็มระบบหรือมีหลายเครื่อง (Hook, Memory, Catalyst) | `./install.sh --dry-run` -> `./install.sh --core` + `cluster.json` / `secrets.env` |

---

## มีอะไรอยู่ในระบบนี้

| ชั้นงาน | หน้าที่หลัก | ตำแหน่งไฟล์ |
| :--- | :--- | :--- |
| **1. กฎกลางและสมุดโน้ต** | วินัยคิดก่อนทำ 3 จังหวะ (สำรวจ -> ลงมือ -> ตรวจและเก็บกวาด), การกล้าท้วงตรง ๆ, ด่านหยุดก่อนแฟลชฮาร์ดแวร์, Zero-Secret และสมุดจดหน้างานคุมขนาดไม่เกิน 80 บรรทัด / 4 KB | `blueprint/rules/` |
| **2. คู่มือจัดทีม (`raylab-swarm`)** | บทบาทมาตรฐาน 5 ตำแหน่ง (`architect`, `scout`, `builder`, `verifier`, `monitor`), สูตรทีม Presets A/B/C, การเขียนบรีฟสั้นชี้ไฟล์, กฎคุมแรมตามเครื่อง (`16 GB / 8 GB / 4 GB`) และสูตร `Studio Lights-Off` | `blueprint/skills/raylab-swarm/SKILL.md`, `blueprint/templates/` |
| **3. Hook กรองข้อความยาว** | ดักจับคำสั่งที่พิมพ์ log ยาว (เช่น `pytest`) เพื่อลดโทเคนแต่ยังเก็บ error ครบ (นำหน้าด้วย `RAW=1 ` หากต้องการผลดิบ) | `catalyst/command_filter_hook.py`, `smart_test_runner.py`, `noise_filter_wrapper.py` |
| **4. ความจำกลาง SQLite Tri-Store** | แยก `memory_manual.db` + `memory_auto.db` รวมเป็น `memory.db` ในแต่ละเครื่อง ซิงค์ข้ามเครื่องผ่าน SSH-RPC (`agent-memory pull/push`) **ห้ามซิงค์ไฟล์ `.db` ผ่าน Syncthing** | `catalyst/agent_memory.py`, `memory_rpc.py` |
| **5. ชุดเครื่องมือ Catalyst (MCP + CLI)** | เครื่องมืออ่าน/แก้ AST, วิเคราะห์ผลกระทบ, diff เชิงโครงสร้าง, จุดเซฟและ rollback, สร้างเทสต์, เชื่อม Ollama และสั่งงานข้ามโหนด (`node-exec`) | `catalyst/` |

---

## โครงสร้าง Core vs. แพ็กเสริม

- **Phase 1 — Core (`v1.0.0`)**: พร้อมใช้งานผ่าน `./install.sh --core` ประกอบด้วย `blueprint/`, `config/`, `docs/`, เครื่องมือแกนกลาง `catalyst/`, และตัวตรวจความปลอดภัย `tools/pre_push_gate.py`
- **Phase 2 — แพ็กเสริม (`packs/`)** *(ทยอยแยกเสริมตามต้องการ)*:
  - `packs/subagents/` — บทบาทลูกทีมเฉพาะทางพร้อมกฎ Watchdog 900 วินาที
  - `packs/ops-sentinel/` — ตัวส่องสุขภาพเครื่อง, พอร์ต, MCU, และระบบควบคุม GUI
  - `packs/eda-kicad/` — ชุดจัดการ PCB/KiCad และ Freerouting แบบ headless

---

## เริ่มต้นใช้งานเร็ว (Quickstart)

```bash
# 1. Clone ไว้ในโฟลเดอร์โปรเจกต์ปกติ (ห้ามทำ git init ใน ~/.gemini/)
git clone https://github.com/layterfay-droid/raylab-agent-os.git raylab-agent-os
cd raylab-agent-os

# 2. ทดลองดูรายการไฟล์ที่จะสร้างและเชื่อม symlink ก่อนลงมือจริง
./install.sh --dry-run

# 3. ติดตั้งชุด Core (รองรับแพ็กเสริมด้วย --with-subagents, --with-ops, --with-eda, --all)
./install.sh --core

# 4. คัดลอกไฟล์ตัวอย่างเพื่อตั้งค่าเครื่องและรหัสผ่านของคุณเอง (ไม่ถูก track ใน git)
cp config/cluster.example.json config/cluster.json
mkdir -p "${XDG_CONFIG_HOME:-$HOME/.config}/raylab-agent-os"
cp config/.env.example "${XDG_CONFIG_HOME:-$HOME/.config}/raylab-agent-os/secrets.env"
chmod 600 "${XDG_CONFIG_HOME:-$HOME/.config}/raylab-agent-os/secrets.env"
```

---

## ความปลอดภัยและความเป็นส่วนตัว

- **แยกออกจากโฟลเดอร์ใช้งานจริง**: โค้ดรีโปนี้อยู่แยกต่างหากเพื่อไม่ให้กระทบ `~/.gemini/` หรือฐานข้อมูลที่กำลังทำงาน
- **ไม่ฝังค่าส่วนตัวในโค้ด**: IP, ชื่อเครื่อง, ช่องทางแจ้งเตือน และคีย์ลับทั้งหมดถูกดึงจาก `config/cluster.json` และ `secrets.env` (โหมด `0600`)
- **ตรวจจับก่อน push อัตโนมัติ**: รัน `python3 tools/pre_push_gate.py` เพื่อสแกนกัน IP ส่วนตัว, ชื่อเครื่องจริง, พาทส่วนตัว, หัวข้อแจ้งเตือน, และคีย์ลับ พร้อมทดสอบรันบน `$HOME` จำลอง

---

## โปรเจกต์ที่เกี่ยวข้อง (Related Projects)

- **[Antigravity Voice Reader](https://github.com/layterfay-droid/antigravity-voice-reader)** — ระบบอ่านออกเสียงคำตอบจากแชท Antigravity อัตโนมัติแบบหลายเครื่อง ออกแบบมาให้ฟังสบายทั้งที่บ้านและตอนขับรถ รองรับไทย/อังกฤษ, Gemini 3.8 Flash-Lite SSE streaming, ตัวคุมโควตา Google Cloud TTS, Edge-TTS สำรองอัตโนมัติ, ลำโพง Satellite (PipeWire) และสตรีม MP3 ต่อเนื่องแบบล็อกจอผ่านหน้าเว็บ PWA

---

ดูรายละเอียดเชิงเทคนิคฉบับเต็มได้ที่โฟลเดอร์ [`docs/`](docs/architecture.md) — เผยแพร่ภายใต้สัญญาอนุญาต [MIT License](LICENSE)
