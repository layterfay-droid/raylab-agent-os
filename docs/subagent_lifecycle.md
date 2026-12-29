# Subagent Lifecycle, Resource Governance & Watchdog Protocol

Tier-2 reference manual for optional subagent pools (`packs/subagents/`), complementing the Swarm-First Core playbook (`blueprint/skills/raylab-swarm/SKILL.md`).

> When your harness provides native `/swarm`, prefer `raylab-swarm` for parallel coding and audits. Use this subagent lifecycle protocol for specialized single-purpose workers (e.g., browser or image-generation agents), or as a fallback when swarm tools are unavailable.

---

## 1. LRU Pool & Resource Guard (Cap = 5 per Session)

A capped Least-Recently-Used (LRU) pool prevents memory exhaustion on constrained edge/mobile hosts while still covering multi-stage hardware/software pipelines:

```
Hardware Architect -> Circuit Engineer -> PCB Designer -> 3D CAD Designer -> Reviewer / Executor
```

### 1.1 Pre-Invocation Eviction Rules
1. List active subagents before spawning a new one.
2. If `active_count >= 5`, evict the oldest `IDLE` / `WAITING_FOR_MESSAGE` subagent.
3. **Never evict a `RUNNING` subagent**: apply backpressure and wait for running work to finish instead.
4. **Ephemeral scouts**: terminate read-only recon scouts immediately after they report findings so they never displace domain specialists.

### 1.2 Node-Adaptive Concurrency Profiles

| Node Tier | Canonical ID | RAM | Recommended Cap | Strategy |
| :--- | :--- | :---: | :---: | :--- |
| **Mobile / Portable** | `node-mobile` | 4 GB | 2–4 agents | Strict LRU; immediate eviction of idle workers to avoid swap thrashing. |
| **Edge / In-Vehicle** | `node-edge` | 8 GB | 3–5 agents | Standard LRU pool; protect latency-sensitive edge services. |
| **Primary Host** | `node-primary` | 16 GB+ | 5 agents | Full pipeline; offload long batch jobs via `node-exec`. |
| **Workstation** | `node-standby` | 16 GB+ | 5–8 agents | Extended headroom for heavy CAD/simulation tasks. |

### 1.3 Explicit Model Pinning
Pin execution and recon specialists to fast/cost-effective tiers, and reserve deep-thinking tiers for architecture/review roles:

| Role Class | Default Tier | Purpose |
| :--- | :---: | :--- |
| Recon / Execution / Triage / Domain Builders | Fast tier (e.g., `flash`) | Search, codebase inspection, edits, test loops, CAD/PCB steps |
| Architecture / Lead QA Auditor | Reasoning tier (e.g., `pro`) | Design review, structural constraints, root-cause audits |

---

## 2. 3-Part Handover Reporting Protocol

Subagents report back strictly to the Lead Agent (never directly to the end user or user-facing artifacts) using this 3-part schema:

```markdown
### 1. Completed Tasks & Empirical Proof
- Mutations, created files, and patches with clickable paths.
- Verification commands executed, concise output, and explicit exit codes (`Exit Code 0`).

### 2. Known Limitations, Blockers & Gaps
- Anything omitted, partially implemented, skipped, or blocked.
- If none: "None observed".

### 3. Edge Cases, Risks & Future Watchouts
- Concurrency, race conditions, memory/thermal limits, or hardware pin contention risks.
```

The Lead Agent synthesizes verified reports into a concise user-facing walkthrough artifact and moves any temporary `.bak*`/`.tmp` artifacts into `backups/`.

---

## 3. 900s (15-Minute) Inspect-First Watchdog

Pair every long-running subagent call with an auto-cancelling 900s timer (`TimerCondition="<subagent_id>"`):

- **Not a polling loop**: the timer cancels automatically the instant the subagent replies.
- **Inspect-First Mandate**: if 900s elapses, **never** knee-jerk kill. Check live status, the tail of the subagent transcript, and active background task logs first:
  - **Healthy progress** (compiling, routing, scaffolding, downloading): re-arm the 900s timer and let it finish.
  - **Confirmed hang / deadlock / infinite loop**:
    1. Terminate the subagent and orphaned background tasks.
    2. Record an incident row in `watchdog_incidents` (SQLite `memory.db`) and notify via `agent-notify` (`ntfy.sh/<your-topic>`, priority `high`).
    3. Ask the user before rolling back to the pre-edit checkpoint (`agent-checkpoint rollback <id>`).
    4. Escalate root-cause inspection to the architect role.

### Incident Table Schema (`memory.db`)
```sql
CREATE TABLE IF NOT EXISTS watchdog_incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    subagent_id TEXT NOT NULL,
    subagent_type TEXT NOT NULL,
    task_prompt TEXT NOT NULL,
    failure_mode TEXT NOT NULL,
    rollback_checkpoint TEXT,
    resolved_by TEXT DEFAULT 'UNRESOLVED'
);
```

### Notification Payload Example
```json
{
  "title": "Watchdog Alert: Subagent Timeout",
  "message": "Subagent <type> stalled past 900s. Process terminated and logged. Awaiting approval to rollback checkpoint <checkpoint_id>.",
  "channel": "ntfy.sh/<your-topic>",
  "priority": "high"
}
```
