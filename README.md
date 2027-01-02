# `raylab-agent-os`

**A pragmatic, multi-agent engineering operating system for Antigravity and local-first developer clusters.**

Instead of scattering loose prompts across chats, `raylab-agent-os` combines a disciplined rulebook, a `Swarm-First` orchestration playbook, PreToolUse shell noise filtering, a per-node SQLite WAL memory Tri-Store with SSH-RPC sync, and a stdlib-first engineering toolkit (**Catalyst**) — cleanly decoupled from personal hosts, paths, and secrets.

> **Language:** English (primary) | [ภาษาไทย (`README.th.md`)](README.th.md) | [Real-world Thai rulebook showcase (`AGENTS.raylab-th.md`)](blueprint/rules/examples/AGENTS.raylab-th.md)

---

## One-Prompt Setup for AI Agents (Start Here)

New to coding or arriving from YouTube? You do **not** need to read all 100+ files manually. Copy and paste this single prompt into **Antigravity**, **Cursor**, or **Claude Code** — your AI agent will inspect the repo, explain things in plain language, and help you adopt only what you need safely:

```text
Please inspect https://github.com/layterfay-droid/raylab-agent-os.git and help me adopt it safely.
I prefer plain, beginner-friendly explanations without overwhelming me with all the files at once.

Follow these safety rules:
1. Clone into a regular projects folder (NEVER inside ~/.gemini/).
2. Do NOT overwrite any of my existing rules, skills, or configs without showing me a quick diff and asking first (back up any existing files first).
3. Ask me which option I want before installing:
   (a) Rules + Notebook only — copy blueprint/rules/AGENTS.example.md and blueprint/rules/notebook.example.md (or show blueprint/rules/examples/AGENTS.raylab-th.md as a Thai reference) and help me fill in the <...> placeholders.
   (b) Swarm Playbook only — add blueprint/skills/raylab-swarm/SKILL.md (and optionally blueprint/templates/swarm-team.SKILL.md.tmpl) to my skills folder.
   (c) Full Core install — run ./install.sh --dry-run first, explain what it will create and symlink, wait for my approval, then run ./install.sh --core and guide me through config/cluster.example.json and secrets.env (never print or commit secrets).
4. Start by summarizing what each option gives me in 3–5 simple bullets, then ask which one I choose.
```

| Path | Best For | What You Adopt |
| :--- | :--- | :--- |
| **(a) Rules + Notebook only** | Anyone wanting calmer, smarter AI habits in 2 minutes | `blueprint/rules/AGENTS.example.md`, `blueprint/rules/notebook.example.md` |
| **(b) Swarm Playbook only** | Multi-agent teams using `/swarm` roles & lifecycles | `blueprint/skills/raylab-swarm/SKILL.md` (+ optional `swarm-team.SKILL.md.tmpl`) |
| **(c) Full Core install** | Power users & multi-node clusters (hooks, memory, Catalyst) | `./install.sh --dry-run` -> `./install.sh --core` + local `cluster.json` / `secrets.env` |

---

## Architecture

```mermaid
flowchart TD
    U["User / Operator"] --> L["Lead Agent (AGENTS.md + notebook.md)"]
    L --> H["PreToolUse Hook (command_filter_hook.py)"]
    L --> S["Swarm Playbook (raylab-swarm + swarm-team overlay)"]
    L --> M["Catalyst MCP Server / CLI"]
    S --> W["Workers: architect, scout, builder, verifier, monitor"]
    W --> M
    M --> C["cluster_config.py (config/cluster.json)"]
    M --> DB["Tri-Store SQLite WAL (memory_manual + memory_auto -> memory.db)"]
    DB <-->|"On-Demand SSH-RPC"| R["Cluster Nodes (node-primary / mobile / edge / standby)"]
    M -.->|"Optional Phase 2"| P["packs/: subagents, ops-sentinel, eda-kicad"]
```

---

## Core Pillars

1. **Compact Master Rulebook + Workbench Notebook** (`blueprint/rules/`)
   - Enforces **Think-First**, **3-Phase Execution** (*Explore -> Execute -> Verify & Clean Up*), **Radical Candor**, **Hardware Flashing Hard-Stop**, and **Zero-Secret** hygiene.
   - Pairs a lean global rulebook (`AGENTS.example.md`) with a self-maintained **80-line / 4 KB** field notebook (`notebook.example.md`) so durable lessons carry across sessions without bloating context.
2. **Swarm-First Orchestration (`raylab-swarm`)** (`blueprint/skills/raylab-swarm/SKILL.md`)
   - Ready-made 5-role roster (`architect`, `scout`, `builder`, `verifier`, `monitor`), **Presets A/B/C**, **Pointer Briefs** (`<= 25 lines`), **RAM guardrails** (`16 GB / 8 GB / 4 GB`), and **Studio Lights-Off** 3-tier worker lifecycle with rolling `.agents/swarm_handoff.md` snapshots.
   - Supports project-level `.agents/skills/swarm-team/SKILL.md` overlays (`blueprint/templates/swarm-team.SKILL.md.tmpl`).
3. **PreToolUse Context Protection** (`catalyst/command_filter_hook.py`, `smart_test_runner.py`, `noise_filter_wrapper.py`)
   - Rewrites noisy test/build commands to keep output compact while preserving failure details and exit codes. Prefix any command with `RAW=1 ` to bypass filtering.
4. **Per-Node Tri-Store SQLite Memory** (`catalyst/agent_memory.py`, `memory_rpc.py`)
   - `memory_manual.db` + `memory_auto.db` -> `memory.db` (WAL mode), synchronized on-demand over SSH-RPC (`agent-memory pull/push`) — **never** by syncing live `.db` binaries through Syncthing or rsync.
5. **Catalyst Engineering Suite (MCP + CLI)** (`catalyst/`)
   - AST outlining & surgical patching, blast-radius (`code-impact`), maintainability scoring (`code-health`), semantic diffs (`smart-diff`), test scaffolding, atomic checkpoint/rollback, local Ollama bridge, and multi-node SSH execution (`node-exec`).

---

## Core vs. Optional Packs

| Tier | Status | Components |
| :--- | :---: | :--- |
| **Phase 1 — Core** | Ready (`v1.0.0`) | `blueprint/`, `config/`, `docs/`, `catalyst/` core (hooks, Tri-Store memory, AST/diff/checkpoint/scaffold/cluster MCP & CLI), `install.sh`, `tools/pre_push_gate.py`. |
| **Phase 2 — `packs/subagents/`** | Optional | Generalized subagent personas with 900s inspect-first watchdog governance (`docs/subagent_lifecycle.md`). |
| **Phase 2 — `packs/ops-sentinel/`** | Optional | Host telemetry probes, quota sentinel, LAN guard, MCU serial pulse, vision-action actuator, and updater utilities. |
| **Phase 2 — `packs/eda-kicad/`** | Optional | Headless KiCad PCB inspection, rendering, collision-free staging, DRC auditing, and Freerouting autoroute pipeline. |

`catalyst_mcp_server.py` wraps optional pack imports in `try/except ImportError` guards so Core runs cleanly without any Phase 2 pack installed.

---

## Quickstart

```bash
# 1. Clone into a regular projects directory (NEVER inside ~/.gemini/)
git clone https://github.com/layterfay-droid/raylab-agent-os.git raylab-agent-os
cd raylab-agent-os

# 2. Preview what install.sh will render and symlink (safe dry-run)
./install.sh --dry-run

# 3. Install Core (renders __HOME__/__REPO_DIR__ config templates, copies notebook starter if missing & links CLI tools into ~/.local/bin)
./install.sh --core
# Optional pack flags: --with-subagents | --with-ops | --with-eda | --all

# 4. Copy example configs and customize locally (git-ignored)
cp config/cluster.example.json config/cluster.json
mkdir -p "${XDG_CONFIG_HOME:-$HOME/.config}/raylab-agent-os"
cp config/.env.example "${XDG_CONFIG_HOME:-$HOME/.config}/raylab-agent-os/secrets.env"
chmod 600 "${XDG_CONFIG_HOME:-$HOME/.config}/raylab-agent-os/secrets.env"
```

After installation, copy `blueprint/rules/AGENTS.example.md` and `blueprint/rules/notebook.example.md` into your harness configuration directory and tailor the `<...>` placeholders to your workflow.

---

## Repository Layout

```text
raylab-agent-os/
├── blueprint/
│   ├── rules/
│   │   ├── AGENTS.example.md            # Neutral English Master Rulebook template
│   │   ├── notebook.example.md          # Blank 80-line / 4 KB workbench notebook
│   │   └── examples/AGENTS.raylab-th.md # Sanitized Thai real-world showcase
│   ├── skills/raylab-swarm/SKILL.md     # Generalized Swarm Playbook
│   └── templates/                       # swarm-team.SKILL.md.tmpl, CLAUDE.md.tmpl
├── catalyst/                            # Core Python package (hooks, memory, AST/cluster tools, tests)
├── config/                              # Example cluster/env JSON & __HOME__ templates
├── docs/                                # Tier-2 reference manuals
├── packs/                               # Phase 2 optional packs (subagents, ops-sentinel, eda-kicad)
├── tools/pre_push_gate.py               # Automated privacy, secret & isolated-HOME smoke gate
├── install.sh                           # Idempotent Core installer (--core, --dry-run)
├── README.md                            # English overview (this file)
└── README.th.md                         # Thai companion overview
```

### Reference Documentation
- [Architecture Overview](docs/architecture.md)
- [Memory Architecture & SSH-RPC Sync](docs/memory_architecture.md)
- [Catalyst Suite Reference](docs/catalyst_suite.md)
- [Hardware Flashing SOP & KiCad Safety](docs/hardware_flashing_sop.md)
- [Subagent Lifecycle & 900s Watchdog](docs/subagent_lifecycle.md)
- [Detached Workers & Sandbox Protocol](docs/detached_workers.md)

---

## Security & Privacy Model

- **Decoupled from live configs**: Clone and develop outside `~/.gemini/`; live synced directories must never be turned into a public Git repo.
- **Zero hardcoded infrastructure**: Hosts, LAN/VPN addresses, SSH users, Ollama URLs, and notification topics resolve from `config/cluster.json` and `secrets.env` (both git-ignored).
- **Secrets & DB hygiene**: Secrets live exclusively in `${XDG_CONFIG_HOME:-$HOME/.config}/raylab-agent-os/secrets.env` (`chmod 0600`). Live SQLite databases (`*.db*`) are git-ignored and auto-initialized locally.
- **Automated Pre-Push Gate**: Run before every push (or wire into `.git/hooks/pre-push` and CI):
  ```bash
  python3 tools/pre_push_gate.py
  ```
  Blocks repositories rooted inside `~/.gemini`, forbidden runtime/secret files, oversized files, RFC1918 private LAN IPs, Tailscale CGNAT IPs, personal home paths/hostnames, personal notification topics, and secret literals — and executes isolated smoke tests under a temporary `$HOME`.

---

## Related Projects

- **[Antigravity Voice Reader](https://github.com/layterfay-droid/antigravity-voice-reader)** — A multi-node, driving-friendly auto-voice reader and PWA web controller for Antigravity chat transcripts (Thai & English). Features Gemini 3.8 Flash-Lite single-request SSE streaming, Google Cloud TTS quota guard, automatic Edge-TTS fallback, remote PipeWire satellites, and a continuous lock-screen MP3 stream.

---

## License

Released under the [MIT License](LICENSE).
