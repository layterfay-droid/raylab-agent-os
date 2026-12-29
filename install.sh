#!/usr/bin/env bash
# install.sh — Idempotent installer for RayLab Agent OS
#
# Renders __HOME__ and __REPO_DIR__ templates, prepares user config without
# overwriting existing secrets.env or cluster.json, and creates ~/.local/bin/
# symlinks for selected modules.
#
# Usage:
#   ./install.sh [--core] [--with-subagents] [--with-ops] [--with-eda] [--all] [--dry-run]

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_HOME="${HOME:?HOME must be set}"
CONFIG_BASE="${XDG_CONFIG_HOME:-${TARGET_HOME}/.config}/raylab-agent-os"
GEMINI_CFG="${TARGET_HOME}/.gemini/config"
BIN_DIR="${TARGET_HOME}/.local/bin"
BACKUP_DIR="${CONFIG_BASE}/backups"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"

INSTALL_CORE=1
WITH_SUBAGENTS=0
WITH_OPS=0
WITH_EDA=0
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: ./install.sh [OPTIONS]

Options:
  --core            Install core OS config, hooks, MCP config, blueprint, and Catalyst CLIs (default)
  --with-subagents  Also install optional subagent definitions from packs/subagents/
  --with-ops        Also symlink optional ops/sentinel CLIs from packs/ops-sentinel/
  --with-eda        Also symlink optional KiCad EDA CLIs from packs/eda-kicad/
  --all             Enable --core, --with-subagents, --with-ops, and --with-eda
  --dry-run         Print planned actions and validate rendered templates without writing files
  -h, --help        Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --core)
      INSTALL_CORE=1
      ;;
    --with-subagents)
      WITH_SUBAGENTS=1
      ;;
    --with-ops)
      WITH_OPS=1
      ;;
    --with-eda)
      WITH_EDA=1
      ;;
    --all)
      INSTALL_CORE=1
      WITH_SUBAGENTS=1
      WITH_OPS=1
      WITH_EDA=1
      ;;
    --dry-run)
      DRY_RUN=1
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "[error] Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
  shift
done

if ! command -v python3 >/dev/null 2>&1; then
  echo "[error] python3 is required but not found in PATH." >&2
  exit 1
fi

log() {
  printf '%s\n' "$*"
}

ensure_dir() {
  local dir="$1"
  if [[ -d "$dir" ]]; then
    return 0
  fi
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] mkdir -p $dir"
  else
    mkdir -p "$dir"
    log "[mkdir] $dir"
  fi
}

backup_file() {
  local path="$1"
  local name
  name="$(basename "$path")"
  local dest="${BACKUP_DIR}/${name}.bak_${TIMESTAMP}"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] backup $path -> $dest"
  else
    mkdir -p "$BACKUP_DIR"
    cp -p "$path" "$dest"
    log "[backup] $path -> $dest"
  fi
}

copy_if_missing() {
  local src="$1"
  local dest="$2"
  local mode="${3:-}"

  if [[ ! -f "$src" ]]; then
    log "[skip] missing source file: $src"
    return 0
  fi
  if [[ -e "$dest" ]]; then
    log "[keep] existing user file untouched: $dest"
    return 0
  fi

  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] copy $src -> $dest${mode:+ (chmod $mode)}"
  else
    mkdir -p "$(dirname "$dest")"
    cp "$src" "$dest"
    if [[ -n "$mode" ]]; then
      chmod "$mode" "$dest"
    fi
    log "[create] $dest${mode:+ (chmod $mode)}"
  fi
}

render_template() {
  local tmpl="$1"
  local dest="$2"

  if [[ ! -f "$tmpl" ]]; then
    log "[skip] missing template: $tmpl"
    return 0
  fi

  local rendered
  rendered="$(python3 - "$tmpl" "$TARGET_HOME" "$REPO_DIR" <<'PY'
import json
import sys
from pathlib import Path

tmpl_path, home_val, repo_val = sys.argv[1], sys.argv[2], sys.argv[3]
text = Path(tmpl_path).read_text(encoding="utf-8")
rendered = text.replace("__HOME__", home_val).replace("__REPO_DIR__", repo_val)

if "__HOME__" in rendered or "__REPO_DIR__" in rendered:
    raise SystemExit(f"Unreplaced placeholder left in {tmpl_path}")

if tmpl_path.endswith(".json.tmpl"):
    json.loads(rendered)

sys.stdout.write(rendered)
PY
)"

  if [[ -f "$dest" ]]; then
    local current
    current="$(cat "$dest")"
    if [[ "$current" == "$rendered" ]]; then
      log "[ok] template already up to date: $dest"
      return 0
    fi
    backup_file "$dest"
  fi

  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] render $tmpl -> $dest (JSON validated)"
  else
    mkdir -p "$(dirname "$dest")"
    printf '%s\n' "$rendered" > "$dest"
    log "[render] $dest"
  fi
}

link_item() {
  local src="$1"
  local dest="$2"

  if [[ ! -e "$src" ]]; then
    log "[skip] missing target for symlink: $src"
    return 0
  fi

  if [[ -L "$dest" ]]; then
    local current_target
    current_target="$(readlink "$dest")"
    if [[ "$current_target" == "$src" ]]; then
      log "[ok] symlink exists: $dest -> $src"
      return 0
    fi
  elif [[ -e "$dest" ]]; then
    backup_file "$dest"
  fi

  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] ln -sfn $src $dest"
  else
    mkdir -p "$(dirname "$dest")"
    ln -sfn "$src" "$dest"
    log "[link] $dest -> $src"
  fi
}

log "=== RayLab Agent OS Installer ==="
log "REPO_DIR   : $REPO_DIR"
log "HOME       : $TARGET_HOME"
log "CONFIG_BASE: $CONFIG_BASE"
log "GEMINI_CFG : $GEMINI_CFG"
log "BIN_DIR    : $BIN_DIR"
log "MODE       : core=$INSTALL_CORE subagents=$WITH_SUBAGENTS ops=$WITH_OPS eda=$WITH_EDA dry_run=$DRY_RUN"

ensure_dir "$CONFIG_BASE"
ensure_dir "$GEMINI_CFG"
ensure_dir "$BIN_DIR"

if [[ "$INSTALL_CORE" -eq 1 ]]; then
  log ""
  log "--- Core Configuration ---"
  copy_if_missing "${REPO_DIR}/config/cluster.example.json" "${CONFIG_BASE}/cluster.json" "0644"
  copy_if_missing "${REPO_DIR}/config/.env.example" "${CONFIG_BASE}/secrets.env" "0600"

  render_template "${REPO_DIR}/config/hooks.json.tmpl" "${GEMINI_CFG}/hooks.json"
  render_template "${REPO_DIR}/config/mcp_config.json.tmpl" "${GEMINI_CFG}/mcp_config.json"

  log ""
  log "--- Blueprint Starters (never overwrite existing) ---"
  copy_if_missing "${REPO_DIR}/blueprint/rules/AGENTS.example.md" "${GEMINI_CFG}/AGENTS.md" "0644"
  copy_if_missing "${REPO_DIR}/blueprint/rules/notebook.example.md" "${GEMINI_CFG}/notebook.md" "0644"
  link_item "${REPO_DIR}/blueprint/skills/raylab-swarm/SKILL.md" "${GEMINI_CFG}/skills/raylab-swarm/SKILL.md"

  log ""
  log "--- Core Catalyst CLI Symlinks ---"
  CORE_LINKS=(
    "agent-checkpoint:catalyst/auto_checkpoint.py"
    "agent-memory:catalyst/agent_memory.py"
    "agent-notify:catalyst/agent_notify.py"
    "ast-mapper:catalyst/ast_mapper.py"
    "ast-patcher:catalyst/surgical_ast_patcher.py"
    "auto-memory-sync:catalyst/auto_memory_gemma_sync.py"
    "cluster-pipeline:catalyst/cluster_pipeline.py"
    "code-health:catalyst/code_health.py"
    "code-impact:catalyst/code_impact.py"
    "node-exec:catalyst/node_exec.py"
    "noise-filter:catalyst/noise_filter_wrapper.py"
    "ollama-pipe:catalyst/ollama_pipe.py"
    "service-pulse:catalyst/service_pulse.py"
    "skill-forge:catalyst/skill_forge.py"
    "smart-diff:catalyst/smart_diff.py"
    "smart-test:catalyst/smart_test_runner.py"
    "task-graph:catalyst/task_graph.py"
    "test-scaffold:catalyst/test_scaffold.py"
  )
  for entry in "${CORE_LINKS[@]}"; do
    name="${entry%%:*}"
    rel="${entry#*:}"
    link_item "${REPO_DIR}/${rel}" "${BIN_DIR}/${name}"
  done
fi

if [[ "$WITH_SUBAGENTS" -eq 1 ]]; then
  log ""
  log "--- Optional Pack: subagents ---"
  subagent_dir="${REPO_DIR}/packs/subagents"
  if [[ -d "$subagent_dir" ]]; then
    shopt -s nullglob
    found=0
    for item in "$subagent_dir"/*; do
      base="$(basename "$item")"
      if [[ "$base" == "README.md" || "$base" == "cad_reference_patterns.md" ]]; then
        continue
      fi
      if [[ -d "$item" || "$base" == *.md ]]; then
        link_item "$item" "${GEMINI_CFG}/agents/${base}"
        found=1
      fi
    done
    shopt -u nullglob
    if [[ "$found" -eq 0 ]]; then
      log "[skip] no subagent definitions found under $subagent_dir"
    fi
  else
    log "[skip] pack directory missing: $subagent_dir"
  fi
fi

if [[ "$WITH_OPS" -eq 1 ]]; then
  log ""
  log "--- Optional Pack: ops-sentinel ---"
  OPS_LINKS=(
    "lan-guard:packs/ops-sentinel/lan_guard.py"
    "mcu-pulse:packs/ops-sentinel/mcu_pulse.py"
    "raylab-sentinel:packs/ops-sentinel/raylab_sentinel.py"
    "vision-actuator:packs/ops-sentinel/vision_actuator.py"
  )
  for entry in "${OPS_LINKS[@]}"; do
    name="${entry%%:*}"
    rel="${entry#*:}"
    link_item "${REPO_DIR}/${rel}" "${BIN_DIR}/${name}"
  done
fi

if [[ "$WITH_EDA" -eq 1 ]]; then
  log ""
  log "--- Optional Pack: eda-kicad ---"
  EDA_LINKS=(
    "kicad-autoroute-pipeline:packs/eda-kicad/kicad_autoroute_pipeline.py"
    "kicad-board-stager:packs/eda-kicad/kicad_board_stager.py"
    "kicad-component-hub:packs/eda-kicad/kicad_component_hub.py"
    "kicad-drc-auditor:packs/eda-kicad/kicad_drc_auditor.py"
    "kicad-fabrication-exporter:packs/eda-kicad/kicad_fabrication_exporter.py"
    "kicad-math-oracle:packs/eda-kicad/kicad_math_oracle.py"
  )
  for entry in "${EDA_LINKS[@]}"; do
    name="${entry%%:*}"
    rel="${entry#*:}"
    link_item "${REPO_DIR}/${rel}" "${BIN_DIR}/${name}"
  done
fi

log ""
if [[ "$DRY_RUN" -eq 1 ]]; then
  log "[done] Dry-run completed with 0 filesystem changes."
else
  log "[done] Installation completed."
  log "Next steps:"
  log "  1. Edit ${CONFIG_BASE}/cluster.json with your real node IPs/hostnames."
  log "  2. Edit ${CONFIG_BASE}/secrets.env (chmod 600) for optional tokens/topics."
  log "  3. Ensure ${BIN_DIR} is in your PATH."
fi
