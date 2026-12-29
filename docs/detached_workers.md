# Detached Workers & Fire-and-Forget Protocol

Tier-2 reference manual for running long, asynchronous background jobs across a multi-node cluster without tying up your mobile/interactive host.

---

## 1. Primary Compute Host Pattern

Designate one always-on host (`node-primary` in `config/cluster.json`) for builds, batch processing, and local LLM workloads:

### Example Node Profile (`config/cluster.example.json`)
- **LAN IP (placeholder)**: `192.0.2.10` (replace with your host's real address in `config/cluster.json`)
- **VPN / Tailscale IP (placeholder)**: `198.51.100.10`
- **SSH**: Port `22`, key-based auth (`ControlMaster` recommended)
- **Specs**: e.g., 4-core CPU, 16 GB RAM, optional CUDA GPU
- **Local AI Daemon**: Ollama on port `11434` (e.g., `qwen2.5-coder:7b`) for zero-quota helper tasks

When a task exceeds ~5 minutes, launch it detached on `node-primary` so laptops/tablets can sleep, switch networks, or disconnect cleanly.

---

## 2. Launching & Supervising Detached Jobs

### 2.1 Shell Wrapper
```bash
nohup <command> > "$HOME/logs/job_$(date +%Y%m%d_%H%M%S).log" 2>&1 &
echo $! > "$HOME/run/<job_name>.pid"
```

### 2.2 Via Catalyst `node-exec`
```bash
node-exec --node node-primary --cmd \
  "nohup python3 \$HOME/scripts/heavy_job.py > \$HOME/logs/heavy.log 2>&1 & echo \$! > \$HOME/run/heavy.pid"
```

### 2.3 Supervision Commands
- **Check PID**: `ps -p "$(cat "$HOME/run/<job_name>.pid")" -o pid,stat,%cpu,%mem,etime`
- **Tail logs**: `tail -n 50 "$HOME/logs/job_*.log"`
- **Stop cleanly**: `kill "$(cat "$HOME/run/<job_name>.pid")"`

---

## 3. State, Sync & Notification Pipeline

```text
[ Detached Worker on node-primary ]
   |-- 1. Status telemetry  -> local memory.db (project_status namespace)
   |-- 2. Code / artifacts  -> Syncthing or Git (NEVER sync *.db files!)
   '-- 3. Completion / fail -> agent-notify (NTFY_SERVER / NTFY_TOPIC)
```

1. **Memory status key**: `job_<job_name>_status` under namespace `project_status`, e.g.:
   `{"status": "RUNNING", "pid": 12345, "progress": 0.45}`
2. **File sync**: Sync scripts/configs via Git or Syncthing while keeping `*.db*`, `*.lock`, and `secrets.env` ignored via `.stignore` / `.gitignore`.
3. **Out-of-band push**: Configure `NTFY_SERVER` and `NTFY_TOPIC` (e.g., `ntfy.sh/<your-topic>`) in `secrets.env`:
   ```bash
   agent-notify send "Job heavy_pipeline finished (Exit Code 0)" --title "Detached Worker" --priority default
   ```

---

## 4. Secondary Batch Coding (`agent-coder` & Headless CLI Sandboxes)

For overnight boilerplate, test fixtures, or large mechanical refactors:

- **Always run inside a Git repo** with a pre-flight snapshot:
  `agent-checkpoint create . --tag "pre-batch" --require-clean`
- **Copy `blueprint/templates/CLAUDE.md.tmpl`** to `./CLAUDE.md` when delegating to a headless coding CLI so strict software-only boundaries are enforced.
- **Explicit timeout & sandbox**:
  ```bash
  timeout 300s env ANTHROPIC_BASE_URL=http://127.0.0.1:11434 ANTHROPIC_AUTH_TOKEN=ollama \
    claude --model <local-or-cloud-model> -p "<prompt>"
  ```
- **Hard-Stop Perimeter**: Pure software files only — never grant headless batch workers access to `esptool`, `/dev/tty*`, `.kicad_pcb`, or `.kicad_sch`.
- **Post-run Audit**: Inspect `smart-diff` and run `smart-test`. If the job fails/stalls/hits quota errors, run `agent-checkpoint rollback <id>` immediately.

---

## 5. Optional Cloud GPU Offload (Colab / Batch VMs)

For occasional heavy GPU jobs (lightweight vision model training, LoRA fine-tuning, Whisper transcription, headless 3D renders):

- Always disconnect runtimes automatically inside a `finally:` block so compute units never drain when idle (e.g., `from google.colab import runtime; runtime.unassign()`).
- Use strictly for bounded batch jobs synced via object storage / Drive — never as a persistent 24/7 host.
