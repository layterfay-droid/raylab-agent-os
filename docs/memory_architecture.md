# Dynamic Memory Architecture & Taxonomy

Tier-2 reference manual for `raylab-agent-os`'s per-node SQLite WAL memory store and on-demand SSH-RPC synchronization.

---

## 1. Per-Node Tri-Store (`$HOME/.gemini/scripts/catalyst/data/`)

Each cluster node maintains its own local SQLite WAL store to prevent distributed locking conflicts and network latency:

1. **`memory_manual.db`**: Authoritative entries explicitly written by the user or Lead Agent via `agent-memory set` / `remember()`. Protected from automatic overwrites.
2. **`memory_auto.db`**: Auto-distilled session context written by `auto_memory_gemma_sync.py` (configurable timer, e.g., every 30 min with a 45-min idle cooldown and a `<= 3` persistent keys/session anti-bloat cap).
3. **`memory.db` (Active Core Store)**: Primary merged store produced by `agent-memory merge-core` (`memory_manual.db` takes priority over `memory_auto.db`).

> [!CAUTION]
> **Never sync `*.db` files via Syncthing, Dropbox, or raw `rsync`.**
> Replicating open SQLite WAL binaries across machines risks database corruption and stale locks. Always synchronize via **On-Demand SSH-RPC** (`agent-memory pull` / `push`).

---

## 2. Mandatory Host Tagging

To keep multi-node facts unambiguous across a cluster:

1. **Episodic entries**: Prefix messages with `[Host: <node_id>]` and record `source_host` in metadata.
2. **Host-specific KV keys**: Prefix node-scoped keys with the canonical node ID from `config/cluster.json`:
   - `node_primary_*` (e.g., `node_primary_network`, `node_primary_hardware`)
   - `node_mobile_*`
   - `node_edge_*`
   - `node_standby_*`

### Example Hostname Mapping (`config/cluster.example.json`)

| Example Hostname | Canonical Node ID | Role |
| :--- | :--- | :--- |
| `primary-host` | `node-primary` | 24/7 compute & local AI host (16 GB+) |
| `mobile-host` | `node-mobile` | Portable field laptop/tablet (4 GB) |
| `edge-host` | `node-edge` | Edge telemetry / embedded host (8 GB) |
| `standby-host` | `node-standby` | Backup workstation (16 GB+) |

---

## 3. Retrieval Protocol

### 3.1 Via MCP Tool (recommended for Lead Agent)
```json
{
  "server": "catalyst",
  "tool": "catalyst_memory_get",
  "arguments": {"key": "<key_name>", "namespace": "<namespace>"}
}
```

### 3.2 Via CLI (works for Swarm workers and shell sessions)
```bash
# Direct command via PATH (~/.local/bin)
agent-memory get <key_name> -n <namespace>

# View protected milestone diary (immortal records)
agent-memory milestones -l 20

# Record a milestone
agent-memory milestone "<concise decision or milestone>" -s "<session_id>"

# Recall recent episodic entries
agent-memory recall -l 10

# Full-path invocation (Linux / macOS)
python3 "$HOME/.gemini/scripts/catalyst/agent_memory.py" get <key_name> -n <namespace>

# Full-path invocation (Windows)
python "%USERPROFILE%\.gemini\scripts\catalyst\agent_memory.py" get <key_name> -n <namespace>
```

### 3.3 Direct SQLite Fallback
```bash
python3 -c "import os, sqlite3; db=os.path.expanduser('~/.gemini/scripts/catalyst/data/memory.db'); c=sqlite3.connect(db); print(c.execute('SELECT value FROM memory_kv WHERE key=? AND namespace=?', ('<key>', '<ns>')).fetchone())"
```

---

## 4. Namespace & Key Taxonomy

| Namespace (`-n`) | Example Keys | Scope |
| :--- | :--- | :--- |
| **`network`** | `cluster_nodes`, `node_primary_network`, `node_mobile_network` | LAN/VPN IPs (e.g., RFC 5737 placeholders `192.0.2.10` / `198.51.100.10`), SSH & Ollama ports (`11434`). |
| **`hardware`** | `node_primary_hardware`, `node_mobile_hardware`, `mcu_registry` | CPU/RAM/GPU specs, MCU inventory, pin allocations, cloud GPU quotas. |
| **`system`** | `secrets_env_path`, `display_server_rules`, `backup_pipeline` | Secrets file path (`${XDG_CONFIG_HOME:-$HOME/.config}/raylab-agent-os/secrets.env`, `chmod 0600`), display stack, backup scripts. |
| **`project_status`** | `<project>_specs_paths`, `catalyst_suite_info` | Active project specs, stack status, tool indices. |
| **`milestones`** | Immortal session summaries | Protected high-signal decisions and architectural pivots (immune to `groom()` pruning). |
| **`user_preferences`** | `user_profile`, `notification_channel` | Collaboration preferences and notification endpoint (e.g., `ntfy.sh/<your-topic>`). |

---

## 5. On-Demand SSH-RPC Sync

```bash
# Pull changes from a peer node into local store
agent-memory pull <remote_host>

# Push local changes to a peer node
agent-memory push <remote_host>

# Export / import JSON snapshot for inspection
agent-memory export-json memory_dump.json
agent-memory import-json memory_dump.json
```

Sync resolves KV conflicts using **Last-Write-Wins** on `updated_at` and automatically deduplicates episodic records.
