---
name: raylab-swarm
description: >-
  Reusable /swarm team playbook: standard worker roster (architect, scout,
  builder, verifier, monitor), workspace isolation rules, team presets,
  pointer-brief templates, Studio Lights-Off lifecycle, and RAM guardrails.
  Supports Conditional Auto-Swarm in new chats or after /compact when task
  criteria and the 3 safety brakes are met.
---

# RayLab Swarm Playbook (`raylab-swarm`)

A reusable `/swarm` operating baseline so a Coordinator can spin up disciplined multi-agent teams without re-inventing structure every session. Projects can overlay domain-specific roles, presets, and hard gates via `.agents/skills/swarm-team/SKILL.md`.

---

## 1. Activation & Project Auto-Overlay

- **Conditional Auto-Swarm**: When authorized by global user rules, the Coordinator may read this skill and invoke the `swarm` tool automatically (both in fresh chats and after `/compact`, even when `0` workers are active) for qualifying large tasks — >4 files / parallel modules, high-risk architectural work, or wide codebase recon — under **3 mandatory safety brakes**:
  1. **No overkill**: casual Q&A or small `1–4`-file edits -> handle solo.
  2. **Read-only preset (`Preset C`: `scout`/`architect`)**: allowed immediately for wide recon or review, with a brief notice to the user.
  3. **Mutating presets (`Preset A/B`: `builder`)**: spawn only after the user approves the plan (`implementation_plan.md`) or explicitly authorizes execution.
- **Step 0 — Auto-Overlay Discovery (before calling `add`)**:
  1. Check `<skills>` for a project-level **`swarm-team`** skill (`.agents/skills/swarm-team/SKILL.md`).
  2. If present, read it and apply its domain roles, presets, and hard gates on top of this global baseline.
  3. If absent, use the Base Roster (Section 2) and Presets A/B/C (Section 3) below.
  4. **Two-Layer Merge Rule**:
     - **Global Wins (Safety Floor — projects cannot weaken):** Zero-Secret, Hardware Flashing Hard-Stop, model policy (`High`-tier workers by default), node RAM caps, `Land-Before-Kill`, and `Studio Lights-Off`.
     - **Project `swarm-team` Wins (Domain Ops):** domain roles, per-role model pins (within policy), project presets, `Owns / Do Not Touch` boundaries, node affinity, and defect gates.
- **Board Preparation**:
  1. Set a clear board title with `swarm(action="title", title="...")`.
  2. For long/multi-phase tasks, post a 6–8 line **Charter Post (`#1`)** recording `Preset`, `Active Skills`, `Target Files`, `Hard Gates`, and `Contract/Plan Path` so state survives `/compact`.
  3. **Model Policy**: Call `swarm(action="models")` to verify exact model IDs before pinning. Prefer your primary reasoning family (e.g., Gemini-First: flagship `high` for `architect`/`verifier`, fast `high` for `scout`/`builder`, `low`/`medium` for `monitor`). Reserve `xhigh` for rare deep architectural surgery and kill immediately afterward. Never switch model vendors without explicit user consent.
- **Worker Naming Rules**: lowercase `a-z`, `0-9`, `-`, `_`, starting with a letter or digit, max 24 characters (including `-<k>` suffixes). Never use `all`, `coordinator`, or `coordinator-*`.
- **Tool Limits & CLI Shortcut**: Swarm workers do **not** have `invoke_subagent` or MCP servers. Never instruct a worker to call MCP tools or subagents — direct them to workspace-relative paths and CLI binaries installed in `$PATH` (`~/.local/bin/`, Section 2.5).

---

## 2. Standard 5-Role Roster

| Board Name (`name`) | Responsibility | Workspace | Default Model Tier |
| :--- | :--- | :---: | :--- |
| **`architect`** | System design, architecture decisions, high-level QA review | `inherit` *(Read-Only)* | Flagship `high` *(e.g., `gemini-4-neon-high`; `xhigh` only for major redesigns)* |
| **`scout`** | Wide codebase recon, docs/web lookup, evidence gathering | `inherit` *(Read-Only)* | Fast `high` *(e.g., `gemini-helium-high`)* |
| **`builder`** | Code/file implementation (shard as `builder-1..k` via `tasks=[...]` or `n=k`) | `share` *(`inherit` only for a single writer; `branch` for full clone)* | Fast `high` *(e.g., `gemini-helium-high`)* |
| **`verifier`** | Runs tests, checks empirical proof, hunts bugs | `inherit` *(`share` if builds emit temp files in parallel with `builder`)* | Flagship `high` *(e.g., `gemini-4-neon-high`)* |
| **`monitor`** | Stall watcher for long runs with 3+ workers; nudges the unblocker | `inherit` | Fast `low` or `medium` *(e.g., `gemini-helium-low`)* |

> **Keep `architect` and `verifier` separate**: `architect` guards design and structural quality; `verifier` executes tests and collects empirical proof. For small tasks they may be combined.
> **Monitor brief requirement**: Explicitly state *"You are the monitor for this swarm"* and instruct it to load the system `swarm_monitor` skill before watching the board.

### 2.5 Worker CLI Toolbox (Available in `$PATH`)

Workers can invoke Catalyst CLI tools directly via Bash instead of MCP (full reference in `docs/catalyst_suite.md`):

| Category | CLI Commands (`~/.local/bin/`) | Typical Roles |
| :--- | :--- | :--- |
| **Memory** | `agent-memory get <key> -n <ns>`, `agent-memory recall -l 10`, `agent-memory milestones -l 10` | All *(read-only unless brief authorizes `set`/`delete`)* |
| **AST & Analysis** | `ast-mapper <file>`, `code-impact <file> --symbol <sym>`, `code-health check <path>`, `smart-diff <old> <new>` | `scout`, `architect`, `verifier`, `builder` |
| **Surgery, Tests & Snapshots** | `agent-checkpoint create/rollback`, `ast-patcher`, `test-scaffold generate <file>`, `smart-test <path>` | `builder` *(`verifier` uses `smart-test`)* |
| **Cluster & Local AI** | `service-pulse`, `node-exec`, `cluster-pipeline`, `ollama-pipe` | `scout`/`verifier` *(read-only)*, `builder` *(when authorized)* |
| **Optional Packs** | `mcu-pulse` *(scan only)*, `raylab-sentinel`, `kicad-*` *(when installed)* | Per pack scope |

> **Tool Safety Guardrails**:
> - **NEVER** let workers run firmware flashing commands (`pio run -t upload`, `esptool`, `stcgal`, `stcflash`).
> - **NEVER** let workers invoke paid escalation CLIs (`agent-architect`) on their own — Coordinator decides.
> - Browser/MCP-only tasks always bounce back to the Coordinator.

---

## 3. Team Presets

- **Preset A — Small / Scoped Task (2–3 workers)**
  - Team: optional `scout` + `builder` (`inherit` for single writer) + `verifier`
  - Pacing (**Staged**): let `builder` finish editing and self-testing *before* adding `verifier` so the verifier arrives fresh and never reads half-written files.
  - Best for: bug fixes, focused features, small multi-file updates.
- **Preset B — Parallel Multi-File / Multi-Module (3–5 workers)**
  - Team: `architect` (design & review) + `builder` (`tasks=[...]`, `workspace="share"`) + `verifier` + optional `monitor` (long runs only)
  - Best for: multi-module refactors, independent file slices, parallel docs + code + tooling work.
- **Preset C — Advisory / Audit Only (1–2 workers)**
  - Team: `architect` + optional `scout`
  - Workspace: `inherit`, **strictly Read-Only**.
  - Best for: architecture reviews, root-cause hunts, pre-release security audits.

---

## 4. Pointer Brief Standard (<= 20–25 lines)

Fresh workers start with zero chat history (use `fork:"coordinator"` only when inheriting prior context is genuinely required), but they *can* read repository files and skills directly. Never paste multi-page specs into the board — point to files instead:

```text
0. Read First:
   - blueprint/skills/raylab-swarm/SKILL.md (or installed raylab-swarm skill), .agents/skills/swarm-team/SKILL.md (if present, Role: <role>), .agents/swarm_handoff.md (if present — cross-check `git log -n 3`), and <relevant docs>
1. Owns (EXCLUSIVELY — workspace-relative paths):
   - <exact files or directories this worker owns>
2. Do Not Touch:
   - <files/services/dirs outside scope, including sibling workers' paths>
3. Done Criteria & Proof:
   - <exact verification commands and expected Exit Code 0 criteria>
4. Handoff / Report (cite #seq; do not copy other workers' reports):
   - Post @<next-peer or coordinator> [done] (or [blocked]) with 3 parts:
     (a) Completed work & empirical proof (b) Limitations/blockers (c) Risks/watchouts
```

---

## 5. Safety, Node RAM Caps & Lifecycle Governance

1. **Land Before Kill**: **Never** kill a worker using `workspace="share"` or `"branch"` before landing its changes into the main working tree and verifying them — `kill` permanently deletes isolated workspaces.
2. **Switch Model, Don't Discard Work**: On quota exhaustion or model errors, use `swarm(action="model", name="...", model="...")` to preserve conversation history (stay within your approved model family unless the user instructs otherwise). Never `kill` and `add` as a workaround.
3. **Node RAM Guardrails** (generic tiers):
   - **16 GB+ host** (e.g., `node-primary`, `node-standby`): 3–5 workers recommended.
   - **8 GB host** (e.g., `node-edge`): 2–3 workers recommended.
   - **4 GB host** (e.g., `node-mobile`): max 2 workers; avoid multiple concurrent `share`/`branch` workspaces.
4. **Hardware & Hygiene**: Never flash MCUs automatically; never leave `.bak*` or `.tmp` files outside `backups/`.
5. **Studio Lights-Off — 3-Tier Lifecycle & Quota Guard**:
   - **Tier 1 — Executors & Watchers (`builder`, `scout`, `monitor`):** Land work, then **`kill` immediately** when the job ends so future runs start fresh without bloated context.
   - **Tier 2 — `verifier`:** Keep alive only across fix/re-test loops within the *same* job (warm context); **`kill` immediately** once the job passes so the next job gets fresh eyes.
   - **Tier 3 — `architect` (`high` tier):** May stay parked across sub-jobs within the *same* phase (sleeping costs zero tokens). **`kill`** when closing the phase/project or when context starts drifting — update `.agents/swarm_handoff.md` first. *(Kill any `xhigh` specialist immediately after its surgical review.)*
   - **Rolling Handoff Ledger (`.agents/swarm_handoff.md`):** Overwrite (never append as a diary) with a **<= 60-line snapshot** containing: (1) Latest status + commit/tag, (2) Completed work, (3) `Do Not Revisit`, (4) Pending next steps.
   - **No accidental `@` wakeups:** Refer to roles without `@` (e.g., `scout`, `builder`) inside prose or reports so sleeping workers are not woken unnecessarily.

---

## 6. Anti-Drift Re-Hydration After `/compact` or Restart

What **survives 100%** across `/compact` and restarts: user rules, `<skills>`, the message board (`read_board`), `swarm(action="status")`, and files on disk. Do not rely on compressed memory — execute these 3 steps immediately:

1. **Check live state:** `swarm(action="status")` + `read_board(seqs=[1])` (Charter) + `read_board(since=<last_seen>)`.
2. **Reload rules:** Re-read `.agents/skills/swarm-team/SKILL.md` (and any project workflow skill).
3. **Reconnect to disk:** Read `.agents/swarm_handoff.md` alongside `git status -sb && git log -n 3 --oneline`. Spawn fresh workers with Pointer Briefs for new jobs, or wake any `stopped` mid-job worker with `@<name>`.

> **Bootstrap a project overlay in 2 minutes:** Copy `blueprint/templates/swarm-team.SKILL.md.tmpl` to `<project>/.agents/skills/swarm-team/SKILL.md`, fill in the `<...>` placeholders, and keep `name: swarm-team` unchanged for automatic Step 0 discovery.
