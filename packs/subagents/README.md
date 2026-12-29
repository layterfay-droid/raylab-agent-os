# Subagents Pack (`packs/subagents`)

Optional Phase 2 persona definitions and CAD reference patterns for delegating specialized tasks from your main orchestrator.

## Contents

| Path | Role |
| :--- | :--- |
| `raylab_architect/agent.md` | Senior architectural review & co-planning persona |
| `raylab_scout/agent.md` | Read-only codebase/web reconnaissance scout |
| `raylab_executor/agent.md` | Scoped implementation worker |
| `raylab_order_screener/agent.md` | Spec/order verification and triage screener |
| `raylab_hardware_architect/agent.md` | System-level hardware & power architecture advisor |
| `raylab_circuit_engineer/agent.md` | Schematic topology & component derating engineer |
| `raylab_pcb_designer/agent.md` | KiCad PCB staging, layout, and DRC specialist |
| `raylab_3d_designer/agent.md` | Parametric FreeCAD/OpenSCAD enclosure designer |
| `cad_reference_patterns.md` | Reusable parametric CAD patterns & checks |

## Installation

Copy the personas you want into your agent config directory:

```bash
mkdir -p "$HOME/.gemini/config/agents" "$HOME/.gemini/config/templates/cad"
cp -r packs/subagents/raylab_* "$HOME/.gemini/config/agents/"
cp packs/subagents/cad_reference_patterns.md "$HOME/.gemini/config/templates/cad/"
```

> **Note:** On environments that support native `/swarm` orchestration, see `blueprint/skills/raylab-swarm/SKILL.md` for when to prefer swarm workers vs standalone subagents.
