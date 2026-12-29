# Catalyst Suite Reference Manual

Tier-2 reference manual for `raylab-agent-os`'s Catalyst engineering suite (MCP server + CLI binaries symlinked into `~/.local/bin/`).

- **Phase 1 Core** tools ship in `catalyst/` and load with zero optional dependencies.
- **Phase 2 Optional Packs** (`ops-sentinel`, `eda-kicad`) are conditionally registered in `catalyst_mcp_server.py` inside `try/except ImportError` guards.
- **CLI vs. MCP**: Lead Agents can invoke lazy MCP tools directly; Swarm workers (which do not have MCP access) call the equivalent CLI commands in `$PATH`.

---

## 1. Domain Matrix

| Domain | Tier | Primary Focus |
| :--- | :---: | :--- |
| **`code_surgery`** | Core | AST outlining/patching, blast-radius analysis, semantic diffs, smart tests, scaffolding, snapshots |
| **`cognition_memory`** | Core | SQLite WAL Tri-Store (`memory.db`), episodic memory, grooming, SSH-RPC, Ollama query |
| **`cluster_ops`** | Core | Multi-node SSH execution, health checks, and DAG pipelines via `cluster_config.py` |
| **`sentinel_telemetry`** | Core / Pack | Task DAG HUD, `service-pulse`, `agent-notify` (Core); `raylab-sentinel` (Pack: `ops-sentinel`) |
| **`hardware_mcu`** | Pack (`ops-sentinel`) | Serial port diagnostics, soft reset, and optional ESP32 HID injection |
| **`vision_automation`** | Pack (`ops-sentinel`) | Vision-Action closed-loop GUI automation and macro skill compilation |
| **`eda_pcb`** | Pack (`eda-kicad`) | Headless KiCad inspection, rendering, collision-free staging, and Freerouting |

---

## 2. Code Surgery & Quality (`code_surgery` — Core)

| CLI Binary | MCP Tool | Purpose |
| :--- | :--- | :--- |
| `ast-mapper <file>` | `catalyst_ast_outline` | Extract classes, functions, docstrings, and signatures without loading whole files. |
| `ast-patcher <file> <symbol> <new_code_file>` | `catalyst_ast_patch` | Surgical Python AST node replacement keeping untouched code intact. |
| `code-impact <file> --symbol <sym>` | `catalyst_code_impact` | Reverse call-graph and blast-radius estimate before editing. |
| `code-health check <path>` | `catalyst_code_health` | Cyclomatic complexity & maintainability scoring. |
| `smart-diff <old> <new>` | `catalyst_smart_diff` | AST-aware semantic diff ignoring whitespace and import reordering. |
| `smart-test <target>` | `catalyst_smart_test` | Runs only the relevant `pytest` tests for changed files/symbols. |
| `test-scaffold generate <file>` | `catalyst_test_scaffold` | Generates `pytest` test scaffolds with fixtures and parameterization. |
| `agent-checkpoint create/rollback` | `catalyst_checkpoint_create` / `rollback` | Atomic pre-edit snapshots and single-command rollback. |
| `agent-coder new/edit <file> -p "<prompt>"` | *(CLI engine)* | Optional batch scaffolding/refactoring backed by local/cloud Ollama. |

Example CLI usage:
```bash
ast-mapper catalyst/agent_memory.py
code-impact catalyst/agent_memory.py --symbol merge_core
smart-diff before.py after.py
smart-test catalyst/tests/test_agent_memory.py
agent-checkpoint create . --tag "pre-refactor" --require-clean
```

---

## 3. Cognition, Memory & Local AI (`cognition_memory` — Core)

| CLI Binary / Script | MCP Tool | Purpose |
| :--- | :--- | :--- |
| `agent-memory` | `catalyst_memory_get` / `set` / `search` | Tri-Store KV + episodic queries, milestones, `merge-core`, `pull`/`push` SSH-RPC. |
| *(via MCP)* | `catalyst_memory_groom` | Deduplicates entries, trims stale transient records, runs SQLite `VACUUM`. |
| `ollama-pipe query --model <m> --prompt "..."` | `catalyst_ollama_query` | Connects to `OLLAMA_HOST` (default `http://127.0.0.1:11434` or configured `node-primary` e.g. `192.0.2.10:11434`). |
| `auto_memory_gemma_sync.py` | *(timer/CLI)* | Incremental session distiller into `memory_auto.db` (reads `GEMINI_API_KEY` from `${XDG_CONFIG_HOME:-$HOME/.config}/raylab-agent-os/secrets.env`). |
| `memory_rpc.py` | *(SSH stdio bridge)* | Single-writer JSON-over-SSH RPC endpoint for peer nodes. |
| `agent-architect` *(optional CLI)* | *(MCP paused)* | High-cost external reasoning CLI reserved strictly for deadlocked architectural problems. |

---

## 4. Cluster Operations (`cluster_ops` — Core)

All cluster tools resolve node names, LAN/VPN IPs, and SSH users from `config/cluster.json` (override path with `CATALYST_CLUSTER_CONFIG`).

| CLI Binary | MCP Tool | Purpose |
| :--- | :--- | :--- |
| `node-exec --node <id> --cmd "<cmd>"` | `catalyst_node_exec` | Executes remote commands over SSH with automatic LAN -> VPN IP failover. |
| *(via MCP / script)* | `catalyst_cluster_pulse` | Probes configured nodes for reachability, latency, SSH, and Ollama health. |
| `cluster-pipeline run --pipeline <file>` | `catalyst_cluster_pipeline` | Runs multi-node DAG workflows across configured hosts. |

---

## 5. Telemetry & Notifications (`sentinel_telemetry` — Core + Pack)

| CLI Binary | MCP Tool | Tier | Purpose |
| :--- | :--- | :---: | :--- |
| `task-graph` | `catalyst_task_graph` | Core | Manages DAG task states and renders HUD summaries. |
| `service-pulse status` / `--free-port <p>` | `catalyst_service_pulse` | Core | Audits services/ports and safely terminates stale listeners (no hardcoded passwords). |
| `agent-notify send "<msg>" --priority high` | `catalyst_notify` | Core | Sends out-of-band notifications using `NTFY_SERVER` + `NTFY_TOPIC` (e.g., `ntfy.sh/<your-topic>`). |
| `raylab-sentinel` | `catalyst_sentinel` | `ops-sentinel` | On-demand RAM/disk/thermal health snapshot. |

---

## 6. Optional Hardware, Vision & EDA Packs (Phase 2)

These modules ship separately under `packs/` and auto-enable when installed:

- **`packs/ops-sentinel/`**:
  - `mcu-pulse` (`catalyst_mcu_pulse`): Scans `/dev/tty*` ports, queries VID/PID metadata, and supports DTR/RTS soft-reset *(never flashes automatically)*.
  - `catalyst_esp32_hid`: Sends USB/BLE HID actions via a configured endpoint (e.g., `http://192.0.2.38/api/hid` or local serial).
  - `vision-actuator` (`catalyst_vision_actuator`): Closed-loop screenshot -> action GUI automation.
  - `skill-forge` (`catalyst_skill_forge`): Compiles successful action traces into reusable skill templates.
- **`packs/eda-kicad/`**:
  - `catalyst_pcb_inspect`: Headless KiCad board layers, footprints, unrouted nets, and DRC checks.
  - `catalyst_pcb_render`: Renders PCB layouts to ASCII or PNG for visual inspection.
  - `catalyst_pcb_stage`: Collision-free geometric footprint placement.
  - `catalyst_pcb_route`: Specctra DSN export -> headless Freerouting -> SES import back into `.kicad_pcb`.

---

## 7. PreToolUse Hook Integration (`config/hooks.json.tmpl`)

`command_filter_hook.py` runs before shell tool execution and rewrites noisy commands (`pytest`, long builds, unbounded logs) through `smart-test` or `noise-filter` to save context tokens:
- Bounded commands (e.g., piped to `head`/`tail`/`wc`, or `git log -n 5`) pass through untouched.
- Prefix any command with `RAW=1 ` to bypass filtering and inspect full unfiltered output.
- All hook paths resolve dynamically via `Path.home()` / `shutil.which()` — zero hardcoded user directories.
