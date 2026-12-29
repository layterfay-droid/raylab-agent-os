# Architecture Overview

`raylab-agent-os` packages an opinionated, battle-tested **multi-agent engineering operating system** into a modular monorepo: **Core Blueprint + Catalyst Tooling** (Phase 1) plus **Optional Packs** (Phase 2).

---

## 1. Layered Design

```mermaid
flowchart TD
    U[User / Operator] --> L[Lead Agent<br/>AGENTS.md + notebook.md]
    L --> H[PreToolUse Hook<br/>command_filter_hook.py]
    L --> S[Swarm Playbook<br/>raylab-swarm + swarm-team overlay]
    L --> M[Catalyst MCP Server / CLI<br/>~/.local/bin/*]
    S --> W[Workers: architect, scout, builder, verifier, monitor]
    W --> M
    M --> C[cluster_config.py<br/>config/cluster.json]
    M --> DB[Tri-Store SQLite WAL<br/>memory_manual + memory_auto -> memory.db]
    DB <-->|On-Demand SSH-RPC| R[Peer Nodes<br/>node-primary / node-mobile / node-edge / node-standby]
    M -.->|Optional Phase 2| P[packs/: subagents, ops-sentinel, eda-kicad]
```

| Layer | Responsibility | Key Files |
| :--- | :--- | :--- |
| **1. Rules & Persona** | Engineering discipline, Radical Candor, 3-phase execution, safety gates, and compact workbench memory (`<= 80 lines / 4 KB`). | `blueprint/rules/AGENTS.example.md`, `notebook.example.md`, `examples/AGENTS.raylab-th.md` |
| **2. Orchestration** | `Conditional Auto-Swarm` with 3 safety brakes, Pointer Briefs, `Studio Lights-Off` 3-tier lifecycle, and project-level `swarm-team` overlays. | `blueprint/skills/raylab-swarm/SKILL.md`, `blueprint/templates/swarm-team.SKILL.md.tmpl` |
| **3. Hook Guardrails** | Intercepts noisy shell commands (`pytest`, builds, logs) to compact context without hiding failures (`RAW=1` bypasses). | `catalyst/command_filter_hook.py`, `noise_filter_wrapper.py`, `smart_test_runner.py`, `config/hooks.json.tmpl` |
| **4. Tri-Store Memory** | Per-node SQLite WAL databases (`memory_manual.db` + `memory_auto.db` -> `memory.db`) synced via SSH-RPC, never Syncthing `.db` replication. | `catalyst/agent_memory.py`, `memory_rpc.py`, `auto_memory_gemma_sync.py` |
| **5. Catalyst Suite** | Stdlib-first AST surgery, impact analysis, diffs, checkpoints, test scaffolding, local Ollama bridge, and cluster SSH execution. | `catalyst/catalyst_mcp_server.py`, `catalyst/*.py` |
| **6. Config & Secrets** | Single source of truth for nodes/hostnames/URLs plus `chmod 0600` secrets outside git. | `catalyst/cluster_config.py`, `config/cluster.example.json`, `config/.env.example` |

---

## 2. Core vs. Optional Packs

### Phase 1 — Core (`v1.0.0`, installed by `./install.sh`)
- Blueprint rules, notebook starter, authentic Thai showcase, Swarm Playbook, and templates.
- PreToolUse output filter hook & smart test runner.
- Per-node Tri-Store SQLite memory + SSH-RPC sync + optional incremental session distiller.
- Core Catalyst dev/AST/diff/checkpoint/scaffold/cluster MCP server & CLI symlinks.
- `tools/pre_push_gate.py` privacy, secret, and isolated `HOME` smoke gate.

### Phase 2 — Optional Packs (`packs/`, incremental releases)
- **`packs/subagents/`**: Specialized subagent personas (`architect`, `scout`, `executor`, hardware/CAD roles) with 900s inspect-first watchdog governance (see `docs/subagent_lifecycle.md`).
- **`packs/ops-sentinel/`**: Host telemetry probes, quota sentinel, LAN guard, MCU serial pulse, vision-action actuator, and updater utilities.
- **`packs/eda-kicad/`**: Headless KiCad PCB inspection, rendering, collision-free staging, DRC auditing, and Freerouting autoroute pipeline.

> `catalyst_mcp_server.py` wraps optional pack imports in `try/except ImportError` so Core boots cleanly with zero missing-module errors.

---

## 3. Multi-Node Topology & Privacy Boundaries

- **Decoupled Config**: No IPs, hostnames, home paths, or notification topics live in source code. `catalyst/cluster_config.py` reads `CATALYST_CLUSTER_CONFIG` (or `config/cluster.json`), falling back cleanly to defaults.
- **Database Safety**: Live SQLite files (`*.db*`) stay strictly local to each node and are git-ignored. Peer sync runs on-demand via `agent-memory pull/push` over SSH-RPC.
- **Secrets Isolation**: Runtime secrets live exclusively in `${XDG_CONFIG_HOME:-$HOME/.config}/raylab-agent-os/secrets.env` (`chmod 0600`).
- **Live-State Decoupling**: This repository is designed to be cloned and installed into `$HOME/.gemini/` (or a custom harness dir) via `./install.sh` — never `git init` directly inside a live synced config directory.
