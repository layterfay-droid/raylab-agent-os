#!/usr/bin/env python3
"""
catalyst_mcp_server.py - Native Model Context Protocol (MCP) JSON-RPC 2.0 Server.
Part of Project Catalyst (Phase 3).

Exposes all Project Catalyst superpower tools (AST Outline, Surgical AST Patcher,
Smart Test Runner, Agent Memory, Auto Checkpoint, Smart Diff, Ollama Pipe) as standard
MCP tools over stdio.
"""

import argparse
import concurrent.futures
import io
import json
import os
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Union

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

# Ensure catalyst parent directory and current directory are in sys.path
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
PARENT_DIR = os.path.dirname(CURRENT_DIR)
for path in (PARENT_DIR, CURRENT_DIR, os.path.expanduser("~/.gemini/scripts")):
    if path not in sys.path:
        sys.path.insert(0, path)

# Import Catalyst tools with fallback
try:
    from catalyst.agent_memory import AgentMemory, resolve_local_node_id
    from catalyst.cluster_config import (
        get_cluster_nodes,
        get_esp32_hid_ip,
        get_primary_node_id,
    )
    from catalyst.ast_mapper import filter_symbols, format_outline, parse_source_file
    from catalyst.auto_checkpoint import AutoCheckpoint
    from catalyst.code_health import CodeHealthChecker, format_health_report
    from catalyst.code_impact import (
        CodeImpactAnalyzer,
        format_callers_markdown,
        format_impact_markdown,
    )
    from catalyst.ollama_pipe import OllamaPipe, query_ollama
    from catalyst.smart_diff import SmartDiff, format_markdown_thai
    from catalyst.smart_test_runner import format_compact_markdown, run_tests
    from catalyst.surgical_ast_patcher import (
        ASTSymbolFinder,
        cmd_delete,
        cmd_extract,
        cmd_insert,
        cmd_replace,
        cmd_rollback,
    )
    from catalyst.task_graph import TaskGraph
    from catalyst.test_scaffold import TestScaffoldGenerator
    from catalyst.node_exec import (
        NodeExecutor,
        format_execution_markdown,
        format_list_nodes_markdown,
        format_multi_execution_markdown,
    )
    from catalyst.service_pulse import (
        ServicePulse,
        format_scan_markdown as format_service_markdown,
        format_free_port_markdown,
    )
    from catalyst.agent_notify import AgentNotifier
    from catalyst.skill_forge import (
        SkillForge,
        SkillSpec,
        format_skills_list_markdown,
        format_validation_markdown,
    )
    from catalyst.cluster_pipeline import ClusterPipeline, format_pipeline_markdown
except ImportError:
    from agent_memory import AgentMemory, resolve_local_node_id
    from cluster_config import (
        get_cluster_nodes,
        get_esp32_hid_ip,
        get_primary_node_id,
    )
    from ast_mapper import filter_symbols, format_outline, parse_source_file
    from auto_checkpoint import AutoCheckpoint
    from code_health import CodeHealthChecker, format_health_report
    from code_impact import (
        CodeImpactAnalyzer,
        format_callers_markdown,
        format_impact_markdown,
    )
    from ollama_pipe import OllamaPipe, query_ollama
    from smart_diff import SmartDiff, format_markdown_thai
    from smart_test_runner import format_compact_markdown, run_tests
    from surgical_ast_patcher import (
        ASTSymbolFinder,
        cmd_delete,
        cmd_extract,
        cmd_insert,
        cmd_replace,
        cmd_rollback,
    )
    from task_graph import TaskGraph
    from test_scaffold import TestScaffoldGenerator
    from node_exec import (
        NodeExecutor,
        format_execution_markdown,
        format_list_nodes_markdown,
        format_multi_execution_markdown,
    )
    from service_pulse import (
        ServicePulse,
        format_scan_markdown as format_service_markdown,
        format_free_port_markdown,
    )
    from agent_notify import AgentNotifier
    from skill_forge import (
        SkillForge,
        SkillSpec,
        format_skills_list_markdown,
        format_validation_markdown,
    )
    from cluster_pipeline import ClusterPipeline, format_pipeline_markdown

# Optional Phase 2 pack: ops-sentinel (mcu_pulse, raylab_sentinel, vision_actuator)
try:
    from catalyst.mcu_pulse import (
        MCUPulse,
        format_scan_markdown as format_mcu_markdown,
    )
except ImportError:
    try:
        from packs.ops_sentinel.mcu_pulse import (
            MCUPulse,
            format_scan_markdown as format_mcu_markdown,
        )
    except ImportError:
        try:
            from mcu_pulse import (
                MCUPulse,
                format_scan_markdown as format_mcu_markdown,
            )
        except ImportError:
            MCUPulse = None
            format_mcu_markdown = None

try:
    from catalyst.raylab_sentinel import (
        RayLabSentinel,
        install_systemd_service,
        uninstall_systemd_service,
    )
except ImportError:
    try:
        from packs.ops_sentinel.raylab_sentinel import (
            RayLabSentinel,
            install_systemd_service,
            uninstall_systemd_service,
        )
    except ImportError:
        try:
            from raylab_sentinel import (
                RayLabSentinel,
                install_systemd_service,
                uninstall_systemd_service,
            )
        except ImportError:
            RayLabSentinel = None
            install_systemd_service = None
            uninstall_systemd_service = None

try:
    from catalyst.vision_actuator import VisionActuator, format_actuation_markdown
except ImportError:
    try:
        from packs.ops_sentinel.vision_actuator import VisionActuator, format_actuation_markdown
    except ImportError:
        try:
            from vision_actuator import VisionActuator, format_actuation_markdown
        except ImportError:
            VisionActuator = None
            format_actuation_markdown = None

# Optional Phase 2 pack: eda-kicad
try:
    from catalyst.eda.kicad_grid_renderer import render_pcb_with_grid
    from catalyst.eda.kicad_inspector import inspect_pcb
    from catalyst.eda.kicad_stager_batch import batch_stage_pcb
    from catalyst.eda.kicad_autoroute_pipeline import autoroute_pcb
except ImportError:
    try:
        from packs.eda_kicad.kicad_grid_renderer import render_pcb_with_grid
        from packs.eda_kicad.kicad_inspector import inspect_pcb
        from packs.eda_kicad.kicad_stager_batch import batch_stage_pcb
        from packs.eda_kicad.kicad_autoroute_pipeline import autoroute_pcb
    except ImportError:
        try:
            from eda.kicad_grid_renderer import render_pcb_with_grid
            from eda.kicad_inspector import inspect_pcb
            from eda.kicad_stager_batch import batch_stage_pcb
            from eda.kicad_autoroute_pipeline import autoroute_pcb
        except ImportError:
            render_pcb_with_grid = None
            inspect_pcb = None
            batch_stage_pcb = None
            autoroute_pcb = None

MCP_CONFIG_PATH = os.path.expanduser("~/.gemini/config/mcp_config.json")
SERVER_NAME = "catalyst-mcp-server"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2024-11-05"


# Tool Domain Categorization (6 Domains, 29 Tools)
TOOL_DOMAINS: Dict[str, str] = {
    # 1. code_surgery (7 tools)
    "catalyst_ast_outline": "code_surgery",
    "catalyst_ast_patch": "code_surgery",
    "catalyst_smart_test": "code_surgery",
    "catalyst_smart_diff": "code_surgery",
    "catalyst_code_impact": "code_surgery",
    "catalyst_test_scaffold": "code_surgery",
    "catalyst_code_health": "code_surgery",
    # 2. cognition_memory (9 tools)
    "catalyst_memory_get": "cognition_memory",
    "catalyst_memory_set": "cognition_memory",
    "catalyst_memory_search": "cognition_memory",
    "catalyst_memory_groom": "cognition_memory",
    "catalyst_checkpoint_create": "cognition_memory",
    "catalyst_checkpoint_rollback": "cognition_memory",
    "catalyst_ollama_query": "cognition_memory",
    "catalyst_task_graph": "cognition_memory",
    "catalyst_skill_forge": "cognition_memory",
    # 3. cluster_ops (4 tools)
    "catalyst_cluster_pulse": "cluster_ops",
    "catalyst_node_exec": "cluster_ops",
    "catalyst_service_pulse": "cluster_ops",
    "catalyst_cluster_pipeline": "cluster_ops",
    # 4. hardware_mcu & EDA (6 tools)
    "catalyst_esp32_hid": "hardware_mcu",
    "catalyst_mcu_pulse": "hardware_mcu",
    "catalyst_pcb_render": "hardware_mcu",
    "catalyst_pcb_inspect": "hardware_mcu",
    "catalyst_pcb_stage": "hardware_mcu",
    "catalyst_pcb_route": "hardware_mcu",
    # 5. vision_automation (1 tool)
    "catalyst_vision_actuator": "vision_automation",
    # 6. sentinel_telemetry (2 tools)
    "catalyst_notify": "sentinel_telemetry",
    "catalyst_sentinel": "sentinel_telemetry",
}

DOMAINS: Dict[str, List[str]] = {
    "code_surgery": [
        "catalyst_ast_outline",
        "catalyst_ast_patch",
        "catalyst_smart_test",
        "catalyst_smart_diff",
        "catalyst_code_impact",
        "catalyst_test_scaffold",
        "catalyst_code_health",
    ],
    "cognition_memory": [
        "catalyst_memory_get",
        "catalyst_memory_set",
        "catalyst_memory_search",
        "catalyst_memory_groom",
        "catalyst_checkpoint_create",
        "catalyst_checkpoint_rollback",
        "catalyst_ollama_query",
        "catalyst_task_graph",
        "catalyst_skill_forge",
    ],
    "cluster_ops": [
        "catalyst_cluster_pulse",
        "catalyst_node_exec",
        "catalyst_service_pulse",
        "catalyst_cluster_pipeline",
    ],
    "hardware_mcu": [
        "catalyst_esp32_hid",
        "catalyst_mcu_pulse",
        "catalyst_pcb_render",
        "catalyst_pcb_inspect",
        "catalyst_pcb_stage",
        "catalyst_pcb_route",
    ],
    "vision_automation": [
        "catalyst_vision_actuator",
    ],
    "sentinel_telemetry": [
        "catalyst_notify",
        "catalyst_sentinel",
    ],
}

# Profile Definitions (Filtering per Subagent Role)
PROFILES: Dict[str, List[str]] = {
    "all": [  # 29 tools
        "catalyst_ast_outline",
        "catalyst_ast_patch",
        "catalyst_smart_test",
        "catalyst_memory_get",
        "catalyst_memory_set",
        "catalyst_memory_search",
        "catalyst_checkpoint_create",
        "catalyst_checkpoint_rollback",
        "catalyst_smart_diff",
        "catalyst_ollama_query",
        "catalyst_esp32_hid",
        "catalyst_cluster_pulse",
        "catalyst_code_impact",
        "catalyst_test_scaffold",
        "catalyst_code_health",
        "catalyst_task_graph",
        "catalyst_node_exec",
        "catalyst_mcu_pulse",
        "catalyst_service_pulse",
        "catalyst_notify",
        "catalyst_sentinel",
        "catalyst_memory_groom",
        "catalyst_vision_actuator",
        "catalyst_skill_forge",
        "catalyst_cluster_pipeline",
        "catalyst_pcb_render",
        "catalyst_pcb_inspect",
        "catalyst_pcb_stage",
        "catalyst_pcb_route",
    ],
    "architect": [  # 18 tools
        "catalyst_ast_outline",
        "catalyst_smart_test",
        "catalyst_smart_diff",
        "catalyst_code_impact",
        "catalyst_code_health",
        "catalyst_memory_get",
        "catalyst_memory_search",
        "catalyst_task_graph",
        "catalyst_skill_forge",
        "catalyst_node_exec",
        "catalyst_service_pulse",
        "catalyst_cluster_pipeline",
        "catalyst_mcu_pulse",
        "catalyst_notify",
        "catalyst_sentinel",
        "catalyst_pcb_render",
        "catalyst_pcb_inspect",
        "catalyst_pcb_route",
    ],
    "executor": [  # 22 tools
        "catalyst_ast_outline",
        "catalyst_ast_patch",
        "catalyst_smart_test",
        "catalyst_smart_diff",
        "catalyst_code_impact",
        "catalyst_test_scaffold",
        "catalyst_code_health",
        "catalyst_checkpoint_create",
        "catalyst_checkpoint_rollback",
        "catalyst_memory_get",
        "catalyst_memory_set",
        "catalyst_ollama_query",
        "catalyst_esp32_hid",
        "catalyst_node_exec",
        "catalyst_mcu_pulse",
        "catalyst_service_pulse",
        "catalyst_vision_actuator",
        "catalyst_pcb_render",
        "catalyst_pcb_inspect",
        "catalyst_pcb_stage",
        "catalyst_pcb_route",
    ],
    "worker": [  # 7 tools
        "catalyst_ast_outline",
        "catalyst_code_impact",
        "catalyst_smart_test",
        "catalyst_smart_diff",
        "catalyst_code_health",
        "catalyst_mcu_pulse",
        "catalyst_service_pulse",
    ],
    "minimal": [  # 4 tools
        "catalyst_ast_outline",
        "catalyst_ast_patch",
        "catalyst_smart_test",
        "catalyst_smart_diff",
    ],
}


class CatalystMCPServer:
    """Standard Model Context Protocol (MCP) stdio server for Catalyst tools with Dynamic Profile & Domain filtering."""

    def __init__(self, profile: Optional[str] = None):
        self.profile = profile or os.environ.get("CATALYST_PROFILE", "all")
        if self.profile not in PROFILES:
            sys.stderr.write(f"[MCP WARNING] Unknown profile '{self.profile}', defaulting to 'all'.\n")
            self.profile = "all"
        self.all_tools: Dict[str, Dict[str, Any]] = {}
        self.tools: Dict[str, Dict[str, Any]] = {}
        self._register_tools()
        self._apply_profile(self.profile)

    def _apply_profile(self, profile: str) -> None:
        """Filter self.tools based on selected profile."""
        self.profile = profile if profile in PROFILES else "all"
        allowed = set(PROFILES.get(self.profile, PROFILES["all"]))
        self.tools = {name: tool for name, tool in self.all_tools.items() if name in allowed}

    def set_profile(self, profile: str) -> None:
        """Dynamically switch server profile."""
        self._apply_profile(profile)

    def _register_tools(self) -> None:
        """Register all Catalyst tool schemas and handlers."""

        # 1. catalyst_ast_outline
        self.tools["catalyst_ast_outline"] = {
            "name": "catalyst_ast_outline",
            "description": "Inspect AST code structure, classes, functions, and symbols in a file without loading entire file contents.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "Absolute path to the source file"},
                    "show_doc": {"type": "boolean", "description": "Include docstrings in outline (default: false)"},
                    "query": {"type": "string", "description": "Filter symbols by name/keyword"},
                },
                "required": ["file_path"],
            },
            "handler": self._handle_ast_outline,
        }

        # 2. catalyst_ast_patch
        self.tools["catalyst_ast_patch"] = {
            "name": "catalyst_ast_patch",
            "description": "Surgically extract, replace, insert, or delete AST code symbols with automated syntax validation and rollback.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["extract", "replace", "insert", "delete", "rollback"],
                        "description": "Action to perform on target symbol",
                    },
                    "file_path": {"type": "string", "description": "Absolute path to the source file"},
                    "symbol": {"type": "string", "description": "Symbol name (e.g. ClassName.method_name or func_name)"},
                    "code": {"type": "string", "description": "New code for replace or insert action"},
                    "target_symbol": {"type": "string", "description": "Anchor symbol for insert action (insert after target)"},
                    "backup_id": {"type": "string", "description": "Backup ID for rollback action"},
                },
                "required": ["action", "file_path"],
            },
            "handler": self._handle_ast_patch,
        }

        # 3. catalyst_smart_test
        self.tools["catalyst_smart_test"] = {
            "name": "catalyst_smart_test",
            "description": "Execute test suite with intelligent runner detection, error filtering, and compact summary report.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Target test file or directory path"},
                    "command": {"type": "string", "description": "Custom test execution command"},
                    "runner": {"type": "string", "enum": ["unittest", "pytest", "jest", "npm", "generic", "auto"], "description": "Test runner type"},
                    "timeout": {"type": "integer", "description": "Timeout in seconds (default: 60)"},
                },
            },
            "handler": self._handle_smart_test,
        }

        # 4. catalyst_memory_get
        self.tools["catalyst_memory_get"] = {
            "name": "catalyst_memory_get",
            "description": "Retrieve a stored value from persistent SQLite Agent Memory.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "Key name to retrieve"},
                    "namespace": {"type": "string", "description": "Namespace (default: 'default')"},
                },
                "required": ["key"],
            },
            "handler": self._handle_memory_get,
        }

        # 5. catalyst_memory_set
        self.tools["catalyst_memory_set"] = {
            "name": "catalyst_memory_set",
            "description": "Store a key-value pair in persistent SQLite Agent Memory across turns and agents.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "Key name"},
                    "value": {"description": "Value to store (string, dict, list, int, etc.)"},
                    "namespace": {"type": "string", "description": "Namespace (default: 'default')"},
                },
                "required": ["key", "value"],
            },
            "handler": self._handle_memory_set,
        }

        # 6. catalyst_memory_search
        self.tools["catalyst_memory_search"] = {
            "name": "catalyst_memory_search",
            "description": "Search stored memory keys, values, and episodic logs by query string.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query string"},
                    "namespace": {"type": "string", "description": "Filter by namespace (optional)"},
                },
                "required": ["query"],
            },
            "handler": self._handle_memory_search,
        }

        # 7. catalyst_checkpoint_create
        self.tools["catalyst_checkpoint_create"] = {
            "name": "catalyst_checkpoint_create",
            "description": "Create a lightweight atomic filesystem snapshot/checkpoint before risky operations.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target_path": {"type": "string", "description": "Target file or directory path"},
                    "tag": {"type": "string", "description": "Human-readable tag or description"},
                    "require_clean": {"type": "boolean", "description": "If true, aborts checkpoint creation if Git has uncommitted changes."},
                },
                "required": ["target_path"],
            },
            "handler": self._handle_checkpoint_create,
        }

        # 8. catalyst_checkpoint_rollback
        self.tools["catalyst_checkpoint_rollback"] = {
            "name": "catalyst_checkpoint_rollback",
            "description": "Rollback a file or directory to a previous checkpoint snapshot.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target_path": {"type": "string", "description": "Target file or directory path"},
                    "checkpoint_id": {"type": "string", "description": "Checkpoint ID (or latest if omitted)"},
                },
                "required": ["target_path"],
            },
            "handler": self._handle_checkpoint_rollback,
        }

        # 9. catalyst_smart_diff
        self.tools["catalyst_smart_diff"] = {
            "name": "catalyst_smart_diff",
            "description": "Generate AST and syntax-aware diff summary in Thai with bullet points explaining changes.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Target file or repository path"},
                    "compare_to": {"type": "string", "description": "Second file path to compare against"},
                    "staged": {"type": "boolean", "description": "Analyze git staged changes (default: false)"},
                    "commit": {"type": "string", "description": "Git commit ref (e.g. HEAD~1)"},
                },
            },
            "handler": self._handle_smart_diff,
        }

        # 10. catalyst_ollama_query
        self.tools["catalyst_ollama_query"] = {
            "name": "catalyst_ollama_query",
            "description": "Query local/LAN Ollama LLM on Windows host for zero-quota code generation and refactoring.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "Query prompt text"},
                    "model": {"type": "string", "description": "Model name (default: 'qwen2.5-coder:7b')"},
                    "input_file": {"type": "string", "description": "Path to input file for context"},
                    "system": {"type": "string", "description": "System instruction prompt"},
                    "timeout": {"type": "integer", "description": "Request timeout in seconds (default: 60)"},
                },
                "required": ["prompt"],
            },
            "handler": self._handle_ollama_query,
        }

        # 11. catalyst_esp32_hid
        self.tools["catalyst_esp32_hid"] = {
            "name": "catalyst_esp32_hid",
            "description": "Send USB HID keystroke, mouse movement, or click commands to ESP32-S3 HID web server to control target PC GUI.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["type", "press", "move", "click", "move_abs", "click_abs"],
                        "description": "HID Action to perform",
                    },
                    "text": {"type": "string", "description": "Text to type (when action is 'type')"},
                    "key": {"type": "string", "description": "Key name to press (e.g. ENTER, ESC, TAB, BACKSPACE, CTRL, SHIFT, ALT, WIN)"},
                    "dx": {"type": "integer", "description": "Relative mouse X movement"},
                    "dy": {"type": "integer", "description": "Relative mouse Y movement"},
                    "x": {"type": "integer", "description": "Absolute mouse X coordinate"},
                    "y": {"type": "integer", "description": "Absolute mouse Y coordinate"},
                    "button": {
                        "type": "string",
                        "enum": ["left", "right", "middle"],
                        "description": "Mouse button (default: 'left')",
                    },
                    "endpoint": {
                        "type": "string",
                        "description": "Target ESP32-S3 URL (default: http://<ESP32_HID_IP>/api/hid)",
                    },
                },
                "required": ["action"],
            },
            "handler": self._handle_esp32_hid,
        }

        # 13. catalyst_cluster_pulse
        self.tools["catalyst_cluster_pulse"] = {
            "name": "catalyst_cluster_pulse",
            "description": "Perform 1-click status check & network pulse across all configured cluster nodes and optional ESP32-S3 HID endpoint.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "timeout": {"type": "integer", "description": "Ping timeout per node in seconds (default: 2)"},
                },
            },
            "handler": self._handle_cluster_pulse,
        }

        # 14. catalyst_code_impact
        self.tools["catalyst_code_impact"] = {
            "name": "catalyst_code_impact",
            "description": "Scan reverse call graph, callers, and blast radius of Python functions, classes, or files.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "enum": ["find-callers", "impact"],
                        "description": "Action: 'find-callers' for symbol callers or 'impact' for file blast radius",
                    },
                    "symbol": {"type": "string", "description": "Target symbol name for find-callers"},
                    "file_path": {"type": "string", "description": "Target Python file path for impact analysis"},
                    "root_dir": {"type": "string", "description": "Root directory to scan (default: '.')"},
                    "json_output": {"type": "boolean", "description": "Return raw JSON format (default: false)"},
                },
                "required": ["command"],
            },
            "handler": self._handle_code_impact,
        }

        # 15. catalyst_test_scaffold
        self.tools["catalyst_test_scaffold"] = {
            "name": "catalyst_test_scaffold",
            "description": "Generate runnable test suites (unittest or pytest) with edge cases, None checks, and assertions.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "Absolute path to target Python file"},
                    "symbol": {"type": "string", "description": "Filter for specific function or class symbol"},
                    "framework": {
                        "type": "string",
                        "enum": ["unittest", "pytest"],
                        "description": "Target test framework (default: 'unittest')",
                    },
                    "output_path": {"type": "string", "description": "Optional file path to save test code"},
                },
                "required": ["file_path"],
            },
            "handler": self._handle_test_scaffold,
        }

        # 16. catalyst_code_health
        self.tools["catalyst_code_health"] = {
            "name": "catalyst_code_health",
            "description": "Analyze AST cyclomatic complexity, nesting depth, line lengths, docstrings, and refactor recommendations.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "File or directory path to analyze"},
                    "max_complexity": {"type": "integer", "description": "Complexity threshold (default: 10)"},
                    "summary_only": {"type": "boolean", "description": "Output summary overview only (default: false)"},
                    "json_output": {"type": "boolean", "description": "Return raw JSON format (default: false)"},
                },
                "required": ["target"],
            },
            "handler": self._handle_code_health,
        }

        # 17. catalyst_task_graph
        self.tools["catalyst_task_graph"] = {
            "name": "catalyst_task_graph",
            "description": "Manage DAG task state machine, validate dependencies, detect cycles, and render Mission HUD visual progress.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create_project", "add_task", "update_task", "get_status", "get_hud", "list_projects", "delete_task"],
                        "description": "TaskGraph action to perform",
                    },
                    "project": {"type": "string", "description": "Project name (default: 'default')"},
                    "task_id": {"type": "string", "description": "Task ID"},
                    "title": {"type": "string", "description": "Task title"},
                    "description": {"type": "string", "description": "Task description"},
                    "status": {
                        "type": "string",
                        "enum": ["pending", "in_progress", "done", "blocked", "failed", "cancelled"],
                        "description": "Task status",
                    },
                    "depends_on": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of dependency task IDs",
                    },
                    "force": {"type": "boolean", "description": "Force update ignoring dependencies (default: false)"},
                },
                "required": ["action"],
            },
            "handler": self._handle_task_graph,
        }

        # 18. catalyst_node_exec
        self.tools["catalyst_node_exec"] = {
            "name": "catalyst_node_exec",
            "description": "Fast multi-node SSH remote command runner for configured cluster nodes (or all nodes) with auto primary/fallback IP failover.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Command string to execute on target node(s)"},
                    "node": {
                        "type": "string",
                        "description": "Target node ID from cluster config, or 'all' (default: primary node)",
                    },
                    "timeout": {"type": "integer", "description": "Command timeout in seconds (default: 15)"},
                    "list_nodes": {"type": "boolean", "description": "If true, probes and lists all cluster nodes reachability/latency without running command"},
                    "json": {"type": "boolean", "description": "If true, returns structured JSON output"},
                },
            },
            "handler": self._handle_node_exec,
        }

        # 19. catalyst_mcu_pulse
        self.tools["catalyst_mcu_pulse"] = {
            "name": "catalyst_mcu_pulse",
            "description": "Hardware Serial & Microcontroller (MCU) diagnostic suite (scans /dev/ttyUSB*, /dev/ttyACM*, /dev/ttyS*, identifies CH340, CP210x, STM32, ESP32, FTDI, checks lock states, STC8H soft reset, ESP32-S3 HID status).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["scan", "stc_trigger", "esp_status"],
                        "description": "Diagnostic action to perform (default: 'scan')",
                    },
                    "port": {"type": "string", "description": "Target serial device path for stc_trigger (e.g. '/dev/ttyS0')"},
                    "baud": {"type": "integer", "description": "Baud rate for serial operations (default: 115200)"},
                    "trigger_byte": {"type": "string", "description": "Byte or string for STC reset trigger (default: '0xFE')"},
                    "esp_ip": {"type": "string", "description": "Target IP for ESP32-S3 HID check (default: cluster_config ESP32_HID_IP)"},
                    "include_all_ttys": {"type": "boolean", "description": "Include all raw motherboard serial ports (ttyS1-31) in scan"},
                    "json": {"type": "boolean", "description": "If true, returns structured JSON output"},
                },
            },
            "handler": self._handle_mcu_pulse,
        }

        # 20. catalyst_service_pulse
        self.tools["catalyst_service_pulse"] = {
            "name": "catalyst_service_pulse",
            "description": "Linux systemd service & TCP listening port health dashboard for RayLab cluster, with safe port-freeing capability.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["scan", "services", "ports", "free_port"],
                        "description": "Action to perform (default: 'scan')",
                    },
                    "port": {"type": "integer", "description": "Port number to free (when action is 'free_port')"},
                    "force": {"type": "boolean", "description": "Force kill with SIGKILL if SIGTERM does not terminate process (default: true)"},
                    "json": {"type": "boolean", "description": "If true, returns structured JSON output"},
                },
            },
            "handler": self._handle_service_pulse,
        }

        # 21. catalyst_notify
        self.tools["catalyst_notify"] = {
            "name": "catalyst_notify",
            "description": "Send multi-channel push notifications (ntfy.sh, Telegram, Desktop notify-send) for mobile telemetry, task completion alerts, or cluster warnings.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Notification message body"},
                    "title": {"type": "string", "description": "Notification title"},
                    "priority": {
                        "type": "string",
                        "description": "Notification priority: min, low, default, high, urgent",
                    },
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of emoji/tag names (e.g. ['rocket', 'warning'])",
                    },
                    "click": {"type": "string", "description": "URL to open on click"},
                    "topic": {"type": "string", "description": "Target ntfy.sh topic"},
                    "dry_run": {"type": "boolean", "description": "If true, simulates without sending"},
                    "json": {"type": "boolean", "description": "If true, returns structured JSON"},
                },
                "required": ["message"],
            },
            "handler": self._handle_notify,
        }

        # 22. catalyst_sentinel
        self.tools["catalyst_sentinel"] = {
            "name": "catalyst_sentinel",
            "description": "Autonomous background cluster heartbeat watcher and telemetry monitor for configured cluster nodes.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["status", "run_once", "install_service", "uninstall_service"],
                        "description": "Sentinel action to perform (default: 'status')",
                    },
                    "notify": {"type": "boolean", "description": "Force send notification on run_once"},
                    "dry_run": {"type": "boolean", "description": "If true, simulates notification dispatch"},
                    "json": {"type": "boolean", "description": "If true, returns structured JSON"},
                },
            },
            "handler": self._handle_sentinel,
        }

        # 23. catalyst_memory_groom
        self.tools["catalyst_memory_groom"] = {
            "name": "catalyst_memory_groom",
            "description": "Groom and optimize SQLite agent memory database (purges empty/null values, consolidates canonical aliases, deduplicates episodic logs, and executes VACUUM/PRAGMA optimize).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "namespace": {"type": "string", "description": "Namespace to groom (default: all)"},
                    "dry_run": {"type": "boolean", "description": "If true, reports what would be groomed without making changes"},
                    "json": {"type": "boolean", "description": "If true, returns structured JSON"},
                },
            },
            "handler": self._handle_memory_groom,
        }

        # 24. catalyst_vision_actuator
        self.tools["catalyst_vision_actuator"] = {
            "name": "catalyst_vision_actuator",
            "description": "Multi-node Vision-Action Autonomy Engine for RayLab cluster (captures screen, detects UI element via Gemma Vision, and dispatches ESP32-S3 HID or OS input with verification loop).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["click", "click_abs", "move_abs", "type", "press", "capture", "detect"],
                        "description": "Action to perform (default: 'click_abs')",
                    },
                    "goal": {"type": "string", "description": "Goal or UI element description (e.g. 'Click Submit button')"},
                    "node": {
                        "type": "string",
                        "description": "Target cluster node ID (default: first non-standby node)",
                    },
                    "text": {"type": "string", "description": "Text to type for 'type' action"},
                    "key": {"type": "string", "description": "Key name for 'press' action"},
                    "x": {"type": "integer", "description": "X coordinate in pixels"},
                    "y": {"type": "integer", "description": "Y coordinate in pixels"},
                    "verify": {"type": "boolean", "description": "Perform post-action visual verification loop"},
                    "dry_run": {"type": "boolean", "description": "Simulate without sending input events"},
                    "json": {"type": "boolean", "description": "Return structured JSON output"},
                },
            },
            "handler": self._handle_vision_actuator,
        }

        # 25. catalyst_skill_forge
        self.tools["catalyst_skill_forge"] = {
            "name": "catalyst_skill_forge",
            "description": "Autonomous Dynamic Skill Evolution & Compiler (forges, lints, validates, lists, and exports standard Antigravity skill packages into ~/.gemini/config/skills/ with AgentMemory cataloging).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["forge", "validate", "list", "export"],
                        "description": "Action to perform (default: 'forge')",
                    },
                    "name": {"type": "string", "description": "Skill name in kebab-case"},
                    "description": {"type": "string", "description": "Skill description for AI routing"},
                    "title": {"type": "string", "description": "Skill display title"},
                    "overview": {"type": "string", "description": "Overview markdown section"},
                    "commands": {"type": "string", "description": "Quick reference commands markdown section"},
                    "workflow": {"type": "string", "description": "Workflow markdown section"},
                    "troubleshooting": {"type": "string", "description": "Troubleshooting markdown section"},
                    "overwrite": {"type": "boolean", "description": "Overwrite existing skill package"},
                    "dry_run": {"type": "boolean", "description": "Simulate skill forging without writing files"},
                    "json": {"type": "boolean", "description": "Return structured JSON output"},
                },
            },
            "handler": self._handle_skill_forge,
        }

        # 26. catalyst_cluster_pipeline
        self.tools["catalyst_cluster_pipeline"] = {
            "name": "catalyst_cluster_pipeline",
            "description": "Cross-Cluster Multi-Stage Workflow Orchestrator (executes multi-stage pipelines across configured cluster nodes and optional ESP32-S3 HID with variable interpolation, conditional branching, and push notifications).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["run", "validate"],
                        "description": "Action to perform (default: 'run')",
                    },
                    "pipeline_file": {"type": "string", "description": "Path to pipeline JSON/YAML file"},
                    "pipeline_json": {"type": "string", "description": "Inline pipeline JSON string definition"},
                    "vars": {"type": "object", "description": "Variables dictionary for ${vars.KEY} interpolation"},
                    "notify": {"type": "boolean", "description": "Send mobile push notification on completion"},
                    "dry_run": {"type": "boolean", "description": "Simulate pipeline execution without performing actual actions"},
                    "timeout": {"type": "number", "description": "Overall pipeline timeout in seconds"},
                    "json": {"type": "boolean", "description": "Return structured JSON output"},
                },
            },
            "handler": self._handle_cluster_pipeline,
        }

        # 27. catalyst_pcb_render
        self.tools["catalyst_pcb_render"] = {
            "name": "catalyst_pcb_render",
            "description": "Headless KiCad PCB rendering with metric/imperial grid overlay (1.0mm/5.0mm for SMD, 2.54mm for THT), coordinate ruler axes, and metadata.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "pcb_path": {"type": "string", "description": "Absolute or relative path to .kicad_pcb file"},
                    "output_path": {"type": "string", "description": "Destination PNG path (default: <pcb_name>_<side>_grid.png)"},
                    "side": {"type": "string", "enum": ["top", "bottom"], "description": "Side to render ('top' or 'bottom', default: 'top')"},
                    "preset": {"type": "string", "enum": ["smd", "tht", "mixed"], "description": "Grid preset: 'smd' (1.0mm/5.0mm) or 'tht' (2.54mm/12.7mm)"},
                    "grid_minor": {"type": "number", "description": "Override minor grid spacing in mm"},
                    "grid_major": {"type": "number", "description": "Override major grid spacing in mm"},
                    "origin_mode": {"type": "string", "enum": ["relative", "absolute"], "description": "Ruler coordinate origin ('relative' from top-left, or 'absolute' KiCad origin)"},
                    "quality": {"type": "string", "enum": ["basic", "high"], "description": "Render quality ('basic' or 'high', default: 'basic')"},
                    "width": {"type": "integer", "description": "Render viewport width in pixels (default: 1600)"},
                    "height": {"type": "integer", "description": "Render viewport height in pixels (default: 1200)"},
                    "do_crop": {"type": "boolean", "description": "Crop viewport around board outline (default: true)"},
                    "crop_padding": {"type": "integer", "description": "Padding in pixels around cropped board (default: 40)"},
                    "show_ratsnest": {"type": "boolean", "description": "Overlay Ratsnest / Airwires connecting pads of each net via Euclidean MST (default: true)"},
                },
                "required": ["pcb_path"],
            },
            "handler": self._handle_pcb_render,
        }

        # 28. catalyst_pcb_inspect
        self.tools["catalyst_pcb_inspect"] = {
            "name": "catalyst_pcb_inspect",
            "description": "Headless board analyzer returning structured JSON of board bounding box, all footprint positions/rotations/bounding boxes, pad nets, and DRC violation count.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "pcb_path": {"type": "string", "description": "Absolute or relative path to .kicad_pcb file"},
                    "include_drc": {"type": "boolean", "description": "Run DRC check via kicad-cli and return violation count (default: true)"},
                },
                "required": ["pcb_path"],
            },
            "handler": self._handle_pcb_inspect,
        }

        # 29. catalyst_pcb_stage
        self.tools["catalyst_pcb_stage"] = {
            "name": "catalyst_pcb_stage",
            "description": "Batch component mover and transformer accepting a JSON array of {reference, x, y, rotation} and optional {edge_cuts}, applying them via pcbnew Python API with grid snapping, and running instant pairwise clearance collision checks.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "pcb_path": {"type": "string", "description": "Absolute or relative path to .kicad_pcb file"},
                    "placements": {
                        "description": "Array of placement objects [{reference, x, y, rotation}] or ref-to-coords dictionary",
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "reference": {"type": "string", "description": "Component reference designator (e.g. 'R1', 'U1')"},
                                "x": {"type": "number", "description": "Target X position in mm"},
                                "y": {"type": "number", "description": "Target Y position in mm"},
                                "rotation": {"type": "number", "description": "Component rotation in degrees (optional)"},
                            },
                            "required": ["reference", "x", "y"],
                        },
                    },
                    "edge_cuts": {
                        "type": "object",
                        "description": "Optional board outline rectangle {x, y, width, height} or {min_x, min_y, max_x, max_y}",
                        "properties": {
                            "x": {"type": "number"},
                            "y": {"type": "number"},
                            "width": {"type": "number"},
                            "height": {"type": "number"},
                            "origin_x": {"type": "number"},
                            "origin_y": {"type": "number"},
                            "min_x": {"type": "number"},
                            "min_y": {"type": "number"},
                            "max_x": {"type": "number"},
                            "max_y": {"type": "number"},
                        },
                    },
                    "snap_grid": {"type": "number", "description": "Grid snapping step in mm (default: 1.0, 0 to disable)"},
                    "output_path": {"type": "string", "description": "Optional output PCB path (default: in-place overwrite)"},
                    "min_clearance": {"type": "number", "description": "Threshold for reporting near-miss clearances in mm (default: 1.0)"},
                },
                "required": ["pcb_path", "placements"],
            },
            "handler": self._handle_pcb_stage,
        }

        # 30. catalyst_pcb_route
        self.tools["catalyst_pcb_route"] = {
            "name": "catalyst_pcb_route",
            "description": "Headless automated PCB autorouting pipeline via Freerouting engine with DSN net-class injection (Mode A: Commercial 2-Layer, Mode B: DIY 1-Layer zero-via, Mode B+J: Fab-1L+J DIY 1-Layer B.Cu + insulated F.Cu wire jumpers), SES import, copper zone refilling, and fail-closed DRC verification audit.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "pcb_path": {"type": "string", "description": "Absolute or relative path to .kicad_pcb file"},
                    "output_path": {"type": "string", "description": "Destination .kicad_pcb path (default: <pcb_name>_routed.kicad_pcb)"},
                    "fab_mode": {"type": "string", "enum": ["A", "B", "B+J"], "description": "Fabrication mode: 'A' (Commercial 2-Layer with vias), 'B' (DIY 1-Layer on B.Cu without vias, >=1.0mm traces/clearance), or 'B+J' (Fab-1L+J DIY 1-Layer B.Cu + insulated F.Cu wire jumpers with accessible drill vias)"},
                    "passes": {"type": "integer", "description": "Maximum routing passes for ripup and retry (default: 50)"},
                    "threads": {"type": "integer", "description": "Freerouting optimization threads (default: 1 for clearance determinism)"},
                    "fill_zones": {"type": "boolean", "description": "Refill copper zones after SES merge (default: true)"},
                    "render_result": {"type": "boolean", "description": "Render routed board overlay to PNG (default: false)"},
                    "render_output_path": {"type": "string", "description": "Destination PNG path for visual verification"},
                },
                "required": ["pcb_path"],
            },
            "handler": self._handle_pcb_route,
        }

        # Populate all_tools with domains and apply profile
        self.all_tools = dict(self.tools)
        for name, tool in self.all_tools.items():
            tool["domain"] = TOOL_DOMAINS.get(name, "general")
        self._apply_profile(self.profile)

    # Tool Handlers
    def _handle_ast_outline(self, args: Dict[str, Any]) -> str:
        file_path = args["file_path"]
        show_doc = args.get("show_doc", False)
        query = args.get("query")

        try:
            symbols = parse_source_file(file_path)
            if query:
                symbols = filter_symbols(symbols, query)
            return format_outline(file_path, symbols, show_doc=show_doc)
        except Exception as e:
            return f"❌ Error parsing AST outline for {file_path}: {e}"

    def _handle_ast_patch(self, args: Dict[str, Any]) -> str:
        action = args["action"]
        file_path = args["file_path"]
        symbol = args.get("symbol", "")
        code = args.get("code", "")
        target_symbol = args.get("target_symbol", "")
        backup_id = args.get("backup_id", "")

        try:
            if action == "extract":
                target, lines = ASTSymbolFinder.locate_symbol(file_path, symbol)
                code_snippet = "".join(lines[target.start_line - 1 : target.end_line])
                return f"# Symbol: {target.qualified_name} ({target.kind}) [L{target.start_line}-L{target.end_line}] in {file_path}\n{code_snippet}"
            elif action == "replace":
                if not code:
                    return "❌ Error: 'code' parameter is required for replace action"
                success = cmd_replace(file_path, symbol, code)
                return f"✅ Replaced symbol '{symbol}' in {file_path}" if success else "❌ Replace failed (see errors)"
            elif action == "insert":
                if not code:
                    return "❌ Error: 'code' parameter is required for insert action"
                success = cmd_insert(file_path, target_symbol or symbol, code)
                return f"✅ Inserted code relative to '{target_symbol or symbol}' in {file_path}" if success else "❌ Insert failed"
            elif action == "delete":
                success = cmd_delete(file_path, symbol)
                return f"✅ Deleted symbol '{symbol}' from {file_path}" if success else "❌ Delete failed"
            elif action == "rollback":
                success = cmd_rollback(file_path, backup_id)
                return f"✅ Rollback completed for {file_path}" if success else "❌ Rollback failed"
            else:
                return f"❌ Unknown action: {action}"
        except Exception as e:
            return f"❌ AST Patch error: {e}"

    def _handle_smart_test(self, args: Dict[str, Any]) -> str:
        target = args.get("target")
        command = args.get("command")
        runner = args.get("runner", "auto")
        timeout = args.get("timeout", 60)

        summary = run_tests(target=target, command=command, runner_hint=runner if runner != "auto" else None, timeout=timeout)
        return format_compact_markdown(summary)

    def _handle_memory_get(self, args: Dict[str, Any]) -> str:
        key = args["key"]
        namespace = args.get("namespace", "default")
        mem = AgentMemory()
        entry = mem.get_meta(key, namespace=namespace)
        if entry is None:
            return f"Key '{key}' not found in namespace '{namespace}'"
        return json.dumps(entry, indent=2, ensure_ascii=False)

    def _handle_memory_set(self, args: Dict[str, Any]) -> str:
        key = args["key"]
        value = args["value"]
        namespace = args.get("namespace", "default")
        mem = AgentMemory()
        mem.set(key, value, namespace=namespace)
        meta = mem.get_meta(key, namespace=namespace)
        val_type = meta["value_type"] if meta else "unknown"
        return f"✅ Stored memory key '{key}' in namespace '{namespace}' (type: {val_type})"

    def _handle_memory_search(self, args: Dict[str, Any]) -> str:
        query = args["query"].lower()
        namespace = args.get("namespace")
        mem = AgentMemory()
        entries = mem.list_entries(namespace=namespace)
        kv_matches = [
            e for e in entries
            if query in e["key"].lower() or query in str(e["value"]).lower()
        ]
        episodes = mem.recall(namespace=namespace, limit=100)
        ep_matches = [
            ep for ep in episodes
            if query in ep["event"].lower() or query in str(ep.get("details", "")).lower()
        ]
        # Prioritize milestone matches first
        ep_matches.sort(key=lambda x: 0 if x.get("namespace") == "milestones" else 1)
        return json.dumps({"kv_matches": kv_matches, "episode_matches": ep_matches}, indent=2, ensure_ascii=False)

    def _handle_checkpoint_create(self, args: Dict[str, Any]) -> str:
        target_path = args["target_path"]
        tag = args.get("tag", "MCP Checkpoint")
        require_clean = args.get("require_clean", False)
        chk = AutoCheckpoint()
        meta = chk.create(target_path, tag=tag, require_clean=require_clean)
        git_info = ""
        if meta.get("git_state", {}).get("is_git"):
            g = meta["git_state"]
            git_stat = "DIRTY ⚠️" if g["is_dirty"] else "CLEAN ✅"
            git_info = f"\n- Git: `{g['branch']}@{g['commit'][:7]}` [{git_stat}]"
        return (
            f"✅ Checkpoint created successfully!\n"
            f"- ID: `{meta['id']}`\n"
            f"- Target: `{meta['target_path']}`\n"
            f"- Tag: {meta['tag']}\n"
            f"- Files: {meta['file_count']} ({meta['total_bytes']} bytes)"
            f"{git_info}"
        )

    def _handle_checkpoint_rollback(self, args: Dict[str, Any]) -> str:
        target_path = args.get("target_path")
        identifier = args.get("checkpoint_id") or args.get("tag") or target_path
        chk = AutoCheckpoint()
        if not identifier:
            return "❌ Error: 'target_path' or 'checkpoint_id' is required for rollback"

        meta = chk.get_checkpoint(identifier)
        if not meta and target_path:
            abs_target = os.path.abspath(target_path)
            for c in chk.list_checkpoints():
                if c.get("target_path") == abs_target or c.get("target_path") == target_path:
                    meta = c
                    identifier = c["id"]
                    break

        if not meta:
            return f"❌ Error: Checkpoint not found for identifier: {identifier}"

        chk.rollback(meta["id"])
        return (
            f"✅ Rollback successful!\n"
            f"- Restored Checkpoint ID: `{meta['id']}`\n"
            f"- Target: `{meta['target_path']}`\n"
            f"- Tag: {meta.get('tag', 'N/A')}"
        )

    def _handle_smart_diff(self, args: Dict[str, Any]) -> str:
        target = args.get("target")
        compare_to = args.get("compare_to")
        staged = args.get("staged", False)
        commit = args.get("commit")

        if target and compare_to:
            summary = SmartDiff.diff_files(target, compare_to)
        elif target and os.path.isfile(target):
            summary = SmartDiff.diff_git(repo_dir=os.path.dirname(target) or ".", paths=[target], staged=staged, commit=commit)
        else:
            repo_dir = target if (target and os.path.isdir(target)) else "."
            summary = SmartDiff.diff_git(repo_dir=repo_dir, staged=staged, commit=commit)

        return format_markdown_thai(summary)

    def _handle_ollama_query(self, args: Dict[str, Any]) -> str:
        prompt = args["prompt"]
        model = args.get("model", "qwen2.5-coder:7b")
        input_file = args.get("input_file")
        system = args.get("system")
        timeout = args.get("timeout", 60)

        if input_file and os.path.isfile(input_file):
            with open(input_file, "r", encoding="utf-8") as f:
                prompt = f"Context from {input_file}:\n```\n{f.read()}\n```\n\n{prompt}"

        pipe = OllamaPipe(default_model=model, timeout=timeout)
        return pipe.query(prompt=prompt, model=model, system=system)

    def _handle_esp32_hid(self, args: Dict[str, Any]) -> str:
        action = args.get("action")
        if not action:
            return "❌ Error: 'action' parameter is required for catalyst_esp32_hid"

        endpoint = args.get("endpoint") or f"http://{get_esp32_hid_ip()}/api/hid"
        payload: Dict[str, Any] = {"action": action}

        if action == "type":
            text = args.get("text")
            if text is None:
                return "❌ Error: 'text' parameter is required for 'type' action"
            payload["text"] = str(text)
        elif action == "press":
            key = args.get("key")
            if not key:
                return "❌ Error: 'key' parameter is required for 'press' action"
            payload["key"] = str(key)
        elif action == "move":
            payload["dx"] = int(args.get("dx", 0))
            payload["dy"] = int(args.get("dy", 0))
        elif action == "click":
            payload["button"] = args.get("button", "left")
        elif action == "move_abs":
            payload["x"] = int(args.get("x", 0))
            payload["y"] = int(args.get("y", 0))
            if "width" in args:
                payload["width"] = int(args["width"])
            if "height" in args:
                payload["height"] = int(args["height"])
        elif action == "click_abs":
            payload["x"] = int(args.get("x", 0))
            payload["y"] = int(args.get("y", 0))
            payload["button"] = args.get("button", "left")
            if "width" in args:
                payload["width"] = int(args["width"])
            if "height" in args:
                payload["height"] = int(args["height"])
        else:
            return f"❌ Error: Unsupported action '{action}'. Valid actions: type, press, move, click, move_abs, click_abs"

        req_data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=req_data,
            headers={"Content-Type": "application/json", "User-Agent": "CatalystMCP/1.0"}
        )
        try:
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                status_code = resp.getcode()
                body = resp.read().decode("utf-8", errors="ignore")
                return f"✅ ESP32-S3 HID [{action}] sent successfully (HTTP {status_code}). Response: {body}"
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore") if hasattr(e, "read") else str(e)
            return f"⚠️ ESP32-S3 HID HTTP error {e.code}: {err_body}"
        except Exception as e:
            return f"❌ ESP32-S3 HID connection failed to {endpoint}: {e}"

    @staticmethod
    def _pulse_ping(ip: str, timeout: int = 2) -> Dict[str, Any]:
        """Ping target IP and return ping status and latency."""
        try:
            cmd = ["ping", "-c", "1", "-W", str(max(1, int(timeout))), ip]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 2)
            if proc.returncode == 0:
                latency = "N/A"
                for line in proc.stdout.splitlines():
                    if "rtt " in line or "round-trip" in line:
                        parts = line.split("=")[-1].strip().split("/")
                        if len(parts) >= 2:
                            latency = f"{parts[1]} ms"
                            break
                return {"online": True, "latency": latency}
            return {"online": False, "error": "Unreachable"}
        except Exception as e:
            return {"online": False, "error": str(e)}

    @staticmethod
    def _pulse_http(url: str, timeout: int = 2) -> Dict[str, Any]:
        """Check HTTP endpoint status."""
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "CatalystClusterPulse/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return {"active": True, "status": resp.getcode()}
        except urllib.error.HTTPError as e:
            return {"active": True, "status": e.code}
        except Exception as e:
            return {"active": False, "error": str(e)}

    def _handle_cluster_pulse(self, args: Dict[str, Any]) -> str:
        timeout = int(args.get("timeout", 2))
        cluster_nodes = get_cluster_nodes()
        esp_ip = get_esp32_hid_ip()

        def check_node(node_cfg: Dict[str, Any]) -> Dict[str, Any]:
            name = node_cfg.get("display_name", node_cfg["name"])
            role = node_cfg.get("role", "Cluster Node")
            is_standby = bool(node_cfg.get("standby", False))
            if node_cfg.get("is_local"):
                ollama_res = self._pulse_http("http://127.0.0.1:11434/api/tags", timeout=1)
                service_str = "✅ Local Compute & Ollama Active" if ollama_res.get("active") else "✅ Local Host Active"
                return {
                    "name": f"💻 {name}",
                    "role": role,
                    "ip": "127.0.0.1 (Localhost)",
                    "ping": "🟢 Online (0.0 ms)",
                    "service": service_str,
                    "healthy": True,
                    "is_standby": is_standby,
                }

            primary_ip = node_cfg.get("primary_ip") or ""
            fallback_ip = node_cfg.get("fallback_ip") or ""
            ip_str = primary_ip or fallback_ip or "unconfigured"
            online = False
            ping_str = "💤 Standby / Offline" if is_standby else "🔴 Offline"

            if primary_ip:
                p1 = self._pulse_ping(primary_ip, timeout=timeout)
                if p1["online"]:
                    online = True
                    ip_str = primary_ip
                    ping_str = f"🟢 Online ({p1['latency']})"
            if not online and fallback_ip:
                p2 = self._pulse_ping(fallback_ip, timeout=timeout)
                if p2["online"]:
                    online = True
                    ip_str = fallback_ip
                    ping_str = f"🟡 Online via fallback ({p2['latency']})"

            if online:
                ollama_url = node_cfg.get("ollama_url") or (f"http://{ip_str}:11434" if ip_str else "")
                http_res = self._pulse_http(f"{ollama_url.rstrip('/')}/api/tags", timeout=timeout) if ollama_url else {}
                if http_res.get("active"):
                    service_str = "✅ Ollama Active & SSH Ready"
                else:
                    service_str = "✅ Node Reachable"
            else:
                service_str = "⏸️ Standby Node (Inactive)" if is_standby else "❌ Host Unreachable"

            return {
                "name": name,
                "role": role,
                "ip": ip_str,
                "ping": ping_str,
                "service": service_str,
                "healthy": True if is_standby else online,
                "is_standby": is_standby,
                "online": online,
            }

        def check_esp32() -> Dict[str, Any]:
            p = self._pulse_ping(esp_ip, timeout=timeout)
            http_res = self._pulse_http(f"http://{esp_ip}/api/hid", timeout=timeout)
            if p["online"]:
                ping_str = f"🟢 Online ({p['latency']})"
                healthy = True
            else:
                ping_str = "🔴 Offline"
                healthy = False

            if http_res.get("active"):
                service_str = "✅ HID Web API Active (/api/hid)"
                healthy = True
            elif healthy:
                service_str = "⚠️ Wi-Fi UP / Web API Inactive"
            else:
                service_str = "❌ Device Offline"

            return {
                "name": "⚡ ESP32-S3 Controller",
                "role": "USB/BLE HID Remote Controller",
                "ip": esp_ip,
                "ping": ping_str,
                "service": service_str,
                "healthy": healthy,
                "is_standby": True,
            }

        node_cfgs = list(cluster_nodes.values())
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(node_cfgs) + 1)) as executor:
            futures = [executor.submit(check_node, cfg) for cfg in node_cfgs]
            futures.append(executor.submit(check_esp32))
            nodes = [fut.result() for fut in futures]

        total_count = len(nodes)
        online_count = sum(1 for n in nodes if n["healthy"])
        lines = [
            "### 🌐 Cluster Pulse Report",
            f"**Node Health**: `{online_count}/{total_count} Healthy` | **Timeout**: `{timeout}s`\n",
            "| Node / Device | Role | IP / Endpoint | Network Ping | Service Status |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
        for n in nodes:
            lines.append(f"| **{n['name']}** | {n['role']} | `{n['ip']}` | {n['ping']} | {n['service']} |")

        if online_count >= 1:
            lines.append("\n✅ **Cluster Status**: Core configured nodes checked.")
        else:
            lines.append("\n⚠️ **Cluster Status**: No configured nodes responded.")

        return "\n".join(lines)

    def _handle_code_impact(self, args: Dict[str, Any]) -> str:
        cmd = args.get("command", "find-callers")
        symbol = args.get("symbol", "")
        file_path = args.get("file_path", "")
        root_dir = args.get("root_dir", ".")
        json_output = args.get("json_output", False)

        analyzer = CodeImpactAnalyzer(root_dir=root_dir)

        if cmd == "find-callers":
            if not symbol:
                return "❌ Error: 'symbol' is required for find-callers"
            res = analyzer.find_callers(symbol, target_dir=root_dir)
            return json.dumps(res, indent=2, ensure_ascii=False) if json_output else format_callers_markdown(res)
        elif cmd == "impact":
            if not file_path:
                return "❌ Error: 'file_path' is required for impact analysis"
            res = analyzer.analyze_file_impact(file_path, target_dir=root_dir)
            return json.dumps(res, indent=2, ensure_ascii=False) if json_output else format_impact_markdown(res)
        else:
            return f"❌ Error: Unknown command '{cmd}'. Use 'find-callers' or 'impact'."

    def _handle_test_scaffold(self, args: Dict[str, Any]) -> str:
        file_path = args.get("file_path", "")
        symbol = args.get("symbol")
        framework = args.get("framework", "unittest")
        output_path = args.get("output_path")

        if not file_path or not os.path.isfile(file_path):
            return f"❌ Error: Target file not found: {file_path}"

        try:
            gen = TestScaffoldGenerator(file_path)
            code = gen.generate(framework=framework, symbol=symbol)
            if output_path:
                gen.write_to_file(output_path, framework=framework, symbol=symbol)
                return f"✅ Generated {framework} test scaffold saved to `{output_path}`\n\n```python\n{code[:500]}...\n```"
            return code
        except Exception as e:
            return f"❌ Test scaffold generation error: {e}"

    def _handle_code_health(self, args: Dict[str, Any]) -> str:
        target = args.get("target", "")
        max_complexity = args.get("max_complexity", 10)
        summary_only = args.get("summary_only", False)
        json_output = args.get("json_output", False)

        if not target:
            return "❌ Error: 'target' file or directory path is required"

        checker = CodeHealthChecker(max_complexity=max_complexity)
        if os.path.isdir(target):
            res = checker.check_directory(target, max_complexity=max_complexity)
        elif os.path.isfile(target):
            report = checker.check_file(target, max_complexity=max_complexity)
            res = report.to_dict()
        else:
            return f"❌ Error: Target path not found: {target}"

        if json_output:
            return json.dumps(res, indent=2, ensure_ascii=False)
        return format_health_report(res, summary_only=summary_only)

    def _handle_task_graph(self, args: Dict[str, Any]) -> str:
        action = args.get("action", "")
        project = args.get("project", "default")
        task_id = args.get("task_id", "")
        title = args.get("title", "")
        desc = args.get("description", "")
        status = args.get("status")
        depends_on = args.get("depends_on")
        force = args.get("force", False)

        tg = TaskGraph()

        try:
            if action == "create_project":
                tg.create_project(project, description=desc)
                return f"✅ Created project: '{project}'"
            elif action == "add_task":
                if not task_id or not title:
                    return "❌ Error: 'task_id' and 'title' are required to add a task"
                t = tg.add_task(
                    task_id=task_id,
                    title=title,
                    description=desc,
                    depends_on=depends_on,
                    project=project,
                    status=status or "pending",
                )
                return f"✅ Added task '{task_id}' to project '{project}' [{t['status']}]"
            elif action == "update_task":
                if not task_id:
                    return "❌ Error: 'task_id' is required to update a task"
                t = tg.update_task(
                    task_id=task_id,
                    status=status,
                    title=title if title else None,
                    description=desc if desc else None,
                    depends_on=depends_on,
                    project=project,
                    force=force,
                )
                return f"✅ Updated task '{task_id}' -> [{t['status']}]"
            elif action == "get_status":
                return json.dumps(tg.get_status(project=project), indent=2, ensure_ascii=False)
            elif action == "get_hud":
                return tg.get_hud(project=project)
            elif action == "list_projects":
                return json.dumps(tg.list_projects(), indent=2, ensure_ascii=False)
            elif action == "delete_task":
                if not task_id:
                    return "❌ Error: 'task_id' is required to delete a task"
                ok = tg.delete_task(task_id, project=project)
                return f"✅ Deleted task '{task_id}' from project '{project}'" if ok else f"❌ Task '{task_id}' not found"
            else:
                return f"❌ Unknown action: '{action}'"
        except Exception as e:
            return f"❌ TaskGraph error: {e}"

    def _handle_node_exec(self, args: Dict[str, Any]) -> str:
        list_nodes = args.get("list_nodes", False)
        json_out = args.get("json", False)
        timeout = int(args.get("timeout", 15))
        node_target = args.get("node") or get_primary_node_id()
        command = args.get("command", "")

        executor = NodeExecutor()
        if list_nodes or not command:
            statuses = executor.list_nodes_status()
            if json_out:
                return json.dumps(statuses, indent=2, ensure_ascii=False)
            return format_list_nodes_markdown(statuses)

        if node_target.lower() == "all":
            multi_res = executor.execute_all(command, timeout=timeout)
            if json_out:
                return json.dumps(multi_res, indent=2, ensure_ascii=False)
            return format_multi_execution_markdown(multi_res)

        res = executor.execute_on_node(node_target, command, timeout=timeout)
        if json_out:
            return json.dumps(res, indent=2, ensure_ascii=False)
        return format_execution_markdown(res)

    def _handle_mcu_pulse(self, args: Dict[str, Any]) -> str:
        if MCUPulse is None:
            return "❌ Optional pack 'ops-sentinel' (mcu_pulse) is not installed."
        action = args.get("action", "scan")
        json_out = args.get("json", False)
        port = args.get("port")
        baud = int(args.get("baud", 115200))
        trigger_byte = args.get("trigger_byte", "0xFE")
        esp_ip = args.get("esp_ip") or get_esp32_hid_ip()
        include_all = args.get("include_all_ttys", False)

        mcu = MCUPulse()
        if action == "stc_trigger":
            if not port:
                return "❌ Error: 'port' parameter is required for stc_trigger action (e.g. '/dev/ttyS0')"
            res = mcu.trigger_stc_reset(port, baud=baud, trigger_byte=trigger_byte)
            if json_out:
                return json.dumps(res, indent=2, ensure_ascii=False)
            return f"✅ {res['message']}" if res.get("success") else f"❌ STC Trigger Failed: {res.get('error')}"

        if action == "esp_status":
            res = mcu.check_esp32_hid_status(ip=esp_ip)
            if json_out:
                return json.dumps(res, indent=2, ensure_ascii=False)
            return format_mcu_markdown([], esp_status=res)

        # Default: scan
        devices = mcu.scan_ports(include_all_ttys=include_all)
        esp_res = mcu.check_esp32_hid_status(ip=esp_ip)
        if json_out:
            return json.dumps({
                "devices": devices,
                "esp32_hid": esp_res,
                "user_permissions": mcu.dialout_info,
            }, indent=2, ensure_ascii=False)
        return format_mcu_markdown(devices, esp_status=esp_res)

    def _handle_service_pulse(self, args: Dict[str, Any]) -> str:
        action = args.get("action", "scan")
        json_out = args.get("json", False)
        port = args.get("port")
        force = args.get("force", True)

        sp = ServicePulse()
        if action == "free_port":
            if port is None:
                return "❌ Error: 'port' parameter is required for free_port action (e.g. 8080)"
            res = sp.free_port(int(port), force=force)
            if json_out:
                return json.dumps(res, indent=2, ensure_ascii=False)
            return format_free_port_markdown(res)

        if action == "services":
            services = sp.check_all_services()
            if json_out:
                return json.dumps(services, indent=2, ensure_ascii=False)
            return format_service_markdown({"services": services, "ports": []})

        if action == "ports":
            ports = sp.scan_ports()
            if json_out:
                return json.dumps(ports, indent=2, ensure_ascii=False)
            return format_service_markdown({"services": [], "ports": ports})

        # Default: full scan
        full = sp.full_scan()
        if json_out:
            return json.dumps(full, indent=2, ensure_ascii=False)
        return format_service_markdown(full)

    def _handle_notify(self, args: Dict[str, Any]) -> str:
        """Handler for catalyst_notify MCP tool."""
        message = args["message"]
        title = args.get("title")
        priority = args.get("priority", "default")
        tags = args.get("tags")
        click = args.get("click")
        topic = args.get("topic")
        dry_run = args.get("dry_run", False)
        json_out = args.get("json", False)

        notifier = AgentNotifier(topic=topic)
        res = notifier.send(
            message=message,
            title=title,
            priority=priority,
            tags=tags,
            click=click,
            topic=topic,
            dry_run=dry_run,
        )
        if json_out:
            return json.dumps(res, indent=2, ensure_ascii=False)

        if res.get("success"):
            prov = res.get("provider", "unknown")
            mode = " [DRY-RUN]" if res.get("dry_run") else ""
            return f"✅ Notification dispatched successfully via {prov}{mode}."
        return f"❌ Failed to dispatch notification: {res.get('error')}"

    @staticmethod
    def _format_sentinel_table(state: Dict[str, Any]) -> str:
        """Formats cluster sentinel state into a markdown table."""
        t_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(state.get("timestamp", time.time())))
        lines = [f"### 🛰️ RayLab Cluster Sentinel Status (`{t_str}`)", ""]
        lines.append("| Node | Status | Route | Latency | IP / Target |")
        lines.append("| :--- | :--- | :--- | :--- | :--- |")
        for name, info in state.get("nodes", {}).items():
            st = info.get("status", "UNKNOWN")
            icon = "🟢 ONLINE" if st == "ONLINE" else "🔴 OFFLINE"
            ch = info.get("channel") or "-"
            lat = f"{info.get('latency_ms', 0):.1f} ms" if info.get("latency_ms") is not None else "-"
            ip = info.get("active_ip") or "-"
            lines.append(f"| **{info.get('display_name', name)}** | `{icon}` | {ch} | {lat} | `{ip}` |")
        return "\n".join(lines)

    def _handle_sentinel(self, args: Dict[str, Any]) -> str:
        """Handler for catalyst_sentinel MCP tool."""
        if RayLabSentinel is None:
            return "❌ Optional pack 'ops-sentinel' (raylab_sentinel) is not installed."
        action = args.get("action", "status")
        notify = args.get("notify", False)
        dry_run = args.get("dry_run", False)
        json_out = args.get("json", False)

        sentinel = RayLabSentinel()
        if action == "install_service":
            res = install_systemd_service()
            if json_out:
                return json.dumps(res, indent=2)
            if res.get("success"):
                return f"✅ RayLab Sentinel systemd user timer & service installed. ({res.get('timer_interval')})"
            return f"❌ Failed to install service: {res.get('error')}"

        if action == "uninstall_service":
            res = uninstall_systemd_service()
            return json.dumps(res, indent=2) if json_out else "✅ RayLab Sentinel systemd user timer & service removed."

        if action == "run_once":
            res = sentinel.scan_and_reconcile(force_notify=notify, dry_run_notify=dry_run)
            if json_out:
                return json.dumps(res, indent=2, ensure_ascii=False)
            return f"🛰️ Sentinel scan complete: {res['online_nodes']}/{res['total_nodes']} nodes online. Transitions: {len(res['transitions'])}. Alerts: {len(res['notifications_sent'])}."

        state = sentinel.get_status()
        if json_out:
            return json.dumps(state, indent=2, ensure_ascii=False)
        return self._format_sentinel_table(state)

    def _handle_memory_groom(self, args: Dict[str, Any]) -> str:
        """Handler for catalyst_memory_groom MCP tool."""
        namespace = args.get("namespace")
        dry_run = args.get("dry_run", False)
        json_out = args.get("json", False)

        mem = AgentMemory()
        res = mem.groom(dry_run=dry_run, namespace=namespace)
        if json_out:
            return json.dumps(res, indent=2)

        mode_str = "[DRY-RUN] " if res["dry_run"] else ""
        ns_str = f" in namespace `{res['namespace']}`" if res["namespace"] else " across all namespaces"
        lines = [
            f"### 🧹 Memory Groom Complete {mode_str}{ns_str}",
            f"- **Empty KV Records Purged**: `{res['purged_empty_kv']}`",
            f"- **Alias Keys Consolidated**: `{res['consolidated_aliases']}`",
            f"- **Duplicate Episodic Events Purged**: `{res['purged_duplicate_episodes']}`",
            f"- **VACUUM & PRAGMA Optimize**: `{'Completed' if res['vacuumed'] else 'Skipped'}`",
        ]
        return "\n".join(lines)

    def _handle_vision_actuator(self, args: Dict[str, Any]) -> str:
        """Handler for catalyst_vision_actuator MCP tool."""
        if VisionActuator is None:
            return "❌ Optional pack 'ops-sentinel' (vision_actuator) is not installed."
        actuator = VisionActuator()
        action = args.get("action", "click_abs")
        goal = args.get("goal")
        node = args.get("node", "tablet")
        text = args.get("text")
        key = args.get("key")
        x = args.get("x")
        y = args.get("y")
        verify = args.get("verify", False)
        dry_run = args.get("dry_run", False)
        json_out = args.get("json", False)

        if action == "capture":
            cap_res = actuator.capture_screen(node=node)
            return json.dumps(cap_res, indent=2) if json_out else f"📸 Captured screen [{node}]: {cap_res.get('image_path') or cap_res.get('error')}"

        if action == "detect":
            cap_res = actuator.capture_screen(node=node)
            if not cap_res.get("success"):
                return f"❌ Screen capture failed: {cap_res.get('error')}"
            elem = actuator.detect_element(cap_res["image_path"], goal or "Target UI element")
            return json.dumps(elem.to_dict(), indent=2) if json_out else f"🎯 Detected UI Element: found={elem.target_found} at ({elem.pixel_x}, {elem.pixel_y}) - {elem.reasoning}"

        res = actuator.actuate(
            goal=goal,
            node=node,
            action=action,
            text=text,
            key=key,
            x=x,
            y=y,
            verify=verify,
            dry_run=dry_run,
        )
        return json.dumps(res.to_dict(), indent=2) if json_out else format_actuation_markdown(res)

    def _handle_skill_forge(self, args: Dict[str, Any]) -> str:
        """Handler for catalyst_skill_forge MCP tool."""
        action = args.get("action", "forge")
        forge_engine = SkillForge()
        json_out = args.get("json", False)

        if action == "list":
            skills = forge_engine.list_skills()
            return json.dumps(skills, indent=2) if json_out else format_skills_list_markdown(skills)

        if action == "validate":
            target = args.get("name") or args.get("target")
            if not target:
                return "❌ Error: 'name' or 'target' is required for validate action"
            report = forge_engine.validate(target)
            return json.dumps(report.to_dict(), indent=2) if json_out else format_validation_markdown(report)

        if action == "export":
            name = args.get("name")
            if not name:
                return "❌ Error: 'name' is required for export action"
            exp_res = forge_engine.export_skill(name)
            return json.dumps(exp_res, indent=2) if json_out else f"📦 Exported skill [{name}]: {exp_res.get('path') or exp_res.get('error')}"

        # Default action: forge
        name = args.get("name")
        desc = args.get("description")
        if not name or not desc:
            return "❌ Error: 'name' and 'description' are required for forging a skill"

        spec = SkillSpec(
            name=name,
            description=desc,
            title=args.get("title"),
            overview=args.get("overview", ""),
            commands=args.get("commands", ""),
            workflow=args.get("workflow", ""),
            troubleshooting=args.get("troubleshooting", ""),
        )
        res = forge_engine.forge(spec, overwrite=args.get("overwrite", False), dry_run=args.get("dry_run", False))
        return json.dumps(res, indent=2) if json_out else f"🛠️ Skill Forge [{name}]: {res.get('path') or res.get('error')}"

    def _handle_cluster_pipeline(self, args: Dict[str, Any]) -> str:
        """Handler for catalyst_cluster_pipeline MCP tool."""
        action = args.get("action", "run")
        orchestrator = ClusterPipeline()
        json_out = args.get("json", False)

        source = args.get("pipeline_file") or args.get("pipeline_json")
        if not source:
            return "❌ Error: 'pipeline_file' or 'pipeline_json' is required"

        if action == "validate":
            try:
                data = orchestrator.load_pipeline(source)
                report = {
                    "valid": True,
                    "name": data.get("name", "unnamed"),
                    "stage_count": len(data.get("stages", [])),
                }
                return json.dumps(report, indent=2) if json_out else f"✅ Pipeline '{report['name']}' is valid ({report['stage_count']} stages)."
            except Exception as e:
                return json.dumps({"valid": False, "error": str(e)}, indent=2) if json_out else f"❌ Pipeline validation error: {e}"

        # Action: run
        try:
            res = orchestrator.run(
                pipeline_source=source,
                cli_vars=args.get("vars"),
                send_notify=args.get("notify", False),
                dry_run=args.get("dry_run", False),
                overall_timeout=args.get("timeout"),
            )
            return json.dumps(res.to_dict(), indent=2) if json_out else format_pipeline_markdown(res)
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)}, indent=2) if json_out else f"❌ Pipeline execution error: {e}"

    def _handle_pcb_render(self, args: Dict[str, Any]) -> str:
        """Handler for catalyst_pcb_render MCP tool."""
        if render_pcb_with_grid is None:
            return "❌ Error: KiCad Grid Renderer module not available."
        pcb_path = args.get("pcb_path", "")
        if not pcb_path:
            return "❌ Error: 'pcb_path' is required."
        try:
            res = render_pcb_with_grid(
                pcb_path=pcb_path,
                output_path=args.get("output_path"),
                side=args.get("side", "top"),
                preset=args.get("preset", "smd"),
                grid_minor=args.get("grid_minor"),
                grid_major=args.get("grid_major"),
                origin_mode=args.get("origin_mode", "relative"),
                quality=args.get("quality", "basic"),
                width=args.get("width", 1600),
                height=args.get("height", 1200),
                crop_padding=args.get("crop_padding", 40),
                do_crop=args.get("do_crop", True),
                show_ratsnest=args.get("show_ratsnest", True)
            )
            dims = res.get("dimensions_px", [0, 0])
            b_size = res.get("board_size_mm", [0.0, 0.0])
            b_size_str = f"{b_size[0]} x {b_size[1]}" if isinstance(b_size, (list, tuple)) else str(b_size)
            rats = res.get("ratsnest", {})
            rats_str = f" | **Ratsnest**: {rats.get('airwires_count', 0)} wires ({rats.get('nets_count', 0)} nets)" if rats.get("airwires_count", 0) > 0 else ""
            lines = [
                "### 🎨 KiCad PCB Grid & Ruler Render",
                f"- **Board File**: `{pcb_path}`",
                f"- **Render Output**: `{res.get('output_path')}`",
                f"- **Side**: `{res.get('side')}` | **Preset**: `{args.get('preset', 'smd')}`{rats_str}",
                f"- **Dimensions**: `{dims}` | **Scale**: `{res.get('scale_px_per_mm')} px/mm`",
                f"- **Physical Size**: `{b_size_str} mm`",
                f"- **Grid Spacing**: Minor `{res.get('grid_minor_mm')} mm`, Major `{res.get('grid_major_mm')} mm`",
                "",
                "```json",
                json.dumps(res, indent=2),
                "```"
            ]
            return "\n".join(lines)
        except Exception as e:
            return f"❌ Error rendering PCB grid: {e}\n{traceback.format_exc()}"

    def _handle_pcb_inspect(self, args: Dict[str, Any]) -> str:
        """Handler for catalyst_pcb_inspect MCP tool."""
        if inspect_pcb is None:
            return "❌ Error: KiCad Inspector module not available."
        pcb_path = args.get("pcb_path", "")
        if not pcb_path:
            return "❌ Error: 'pcb_path' is required."
        include_drc = args.get("include_drc", True)
        try:
            data = inspect_pcb(pcb_path=pcb_path, include_drc=include_drc)
            bbox = data.get("board_bbox", {})
            drc = data.get("drc", {})
            fps = data.get("footprints", [])

            lines = [
                f"### 🔍 KiCad PCB Inspection: `{os.path.basename(pcb_path)}`",
                f"- **Board Dimensions**: `{bbox.get('width_mm')} x {bbox.get('height_mm')} mm` (Origin: `[{bbox.get('origin_x_mm')}, {bbox.get('origin_y_mm')}]`)",
                f"- **Footprints Count**: `{data.get('total_footprints')}`",
                f"- **Total Pads**: `{data.get('total_pads')}`",
                f"- **Unique Nets**: `{len(data.get('nets', []))}`",
                f"- **DRC Status**: `{drc.get('status', 'N/A')}` (Violations: `{drc.get('violation_count', 'N/A')}`)",
            ]
            if drc.get("summary"):
                lines.append(f"- **DRC Summary**: {drc.get('summary')}")

            lines.append("\n#### Footprint Placement Sample (First 10):")
            for fp in fps[:10]:
                lines.append(f"- **{fp['reference']}** ({fp['value']}): pos=`({fp['x']}, {fp['y']})` rot=`{fp['rotation']}°` pads=`{fp['pad_count']}` bbox=`[{fp['bbox']['width']}x{fp['bbox']['height']} mm]`")
            if len(fps) > 10:
                lines.append(f"- *(...and {len(fps) - 10} more footprints)*")

            lines.append("\n```json")
            lines.append(json.dumps(data, indent=2))
            lines.append("```")
            return "\n".join(lines)
        except Exception as e:
            return f"❌ Error inspecting PCB: {e}\n{traceback.format_exc()}"

    def _handle_pcb_stage(self, args: Dict[str, Any]) -> str:
        """Handler for catalyst_pcb_stage MCP tool."""
        if batch_stage_pcb is None:
            return "❌ Error: KiCad Batch Stager module not available."
        pcb_path = args.get("pcb_path", "")
        placements = args.get("placements")
        if not pcb_path:
            return "❌ Error: 'pcb_path' is required."
        if placements is None:
            return "❌ Error: 'placements' is required."
        edge_cuts = args.get("edge_cuts")
        snap_grid = args.get("snap_grid", 1.0)
        output_path = args.get("output_path")
        min_clearance = args.get("min_clearance", 1.0)

        try:
            res = batch_stage_pcb(
                pcb_path=pcb_path,
                placements=placements,
                edge_cuts=edge_cuts,
                snap_grid=snap_grid,
                output_path=output_path,
                min_clearance_mm=min_clearance
            )
            colls = res.get("collisions", [])
            near_misses = res.get("near_misses", [])
            b_viols = res.get("boundary_violations", [])
            lines = [
                f"### ⚡ KiCad PCB Batch Stager: `{os.path.basename(res.get('pcb_path', pcb_path))}`",
                f"- **Placed / Transformed**: `{res.get('placed_count')}` components",
                f"- **Not Found**: `{res.get('not_found_count')}`",
                f"- **Grid Snapping**: `{res.get('snap_grid_mm')} mm`",
                f"- **Edge.Cuts Updated**: `{'Yes' if res.get('edge_cuts_updated') else 'No'}`",
                f"- **Collisions (Overlaps)**: `{res.get('collision_count')}`",
                f"- **Near-Miss Clearances (< {min_clearance}mm)**: `{res.get('near_miss_count')}`",
                f"- **Boundary Margin Issues**: `{res.get('boundary_violation_count')}`",
            ]
            if colls:
                lines.append("\n#### ❌ Overlap Collisions Detected:")
                for c in colls:
                    lines.append(f"- **{c['ref1']}** <-> **{c['ref2']}** ({c.get('type')})")
            if near_misses:
                lines.append("\n#### ⚠️ Closest Clearances:")
                for nm in near_misses[:5]:
                    lines.append(f"- **{nm['ref1']}** <-> **{nm['ref2']}**: `{nm['clearance_mm']} mm`")
            if b_viols:
                lines.append("\n#### ⚠️ Boundary Violations:")
                for bv in b_viols[:5]:
                    lines.append(f"- **{bv['reference']}**: `{bv['type']}` (margin `{bv['margin_mm']} mm`)")

            lines.append("\n```json")
            lines.append(json.dumps(res, indent=2))
            lines.append("```")
            return "\n".join(lines)
        except Exception as e:
            return f"❌ Error batch staging PCB: {e}\n{traceback.format_exc()}"

    def _handle_pcb_route(self, args: Dict[str, Any]) -> str:
        """Handler for catalyst_pcb_route MCP tool."""
        if autoroute_pcb is None:
            return "❌ Error: KiCad Autoroute Pipeline module not available."
        pcb_path = args.get("pcb_path", "")
        if not pcb_path:
            return "❌ Error: 'pcb_path' is required."
        try:
            res = autoroute_pcb(
                pcb_path=pcb_path,
                output_path=args.get("output_path"),
                fab_mode=args.get("fab_mode", "A"),
                passes=args.get("passes", 50),
                threads=args.get("threads", 1),
                fill_zones=args.get("fill_zones", True),
                render_result=args.get("render_result", False),
                render_output_path=args.get("render_output_path"),
            )
            status_emoji = "✅" if res.get("status") == "success" else "⚠️"
            m = res.get("metrics", {})
            lines = [
                f"{status_emoji} **KiCad Autorouting Pipeline Complete**",
                f"- **Status**: `{res.get('status')}`",
                f"- **Source PCB**: `{res.get('source_pcb')}`",
                f"- **Routed PCB**: `{res.get('target_pcb')}`",
                f"- **Fab Mode**: Mode {res.get('fab_mode')}",
                f"- **Total Time**: {res.get('total_time_sec')}s",
                "",
                "### Routing Metrics & Verification",
                f"- **Completion Rate**: {res.get('completion_rate_pct', 0.0)}%",
                f"- **Unrouted Nets**: {m.get('unrouted_nets', 0)}",
                f"- **Via Count**: {m.get('via_count', 0)}",
                f"- **Total Trace Length**: {m.get('total_trace_length_mm', 0.0)} mm",
                f"- **Total Segments**: {m.get('total_segments', 0)}",
            ]
            stages = res.get("stages", {})
            if "stage_4_drc_audit" in stages:
                drc = stages["stage_4_drc_audit"]
                lines.append(f"- **DRC Violations**: {drc.get('clearance_violations', 0)} ({drc.get('summary', '')})")
            if "stage_5_render" in stages and stages["stage_5_render"].get("image_path"):
                lines.append(f"- **Render Overlay**: `{stages['stage_5_render'].get('image_path')}`")
            lines.append("\n```json")
            lines.append(json.dumps(res, indent=2))
            lines.append("```")
            return "\n".join(lines)
        except Exception as e:
            return f"❌ Error running autoroute pipeline: {e}\n{traceback.format_exc()}"

    # JSON-RPC Protocol Dispatcher
    def handle_request(self, req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Process a single JSON-RPC 2.0 request."""
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params", {})

        # Handle notifications (requests without id)
        if "id" not in req:
            if method == "notifications/initialized":
                sys.stderr.write("[MCP] Client initialized notification received.\n")
            return None

        # 1. initialize
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {}
                    },
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "version": SERVER_VERSION
                    }
                }
            }

        # 2. ping
        elif method == "ping":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {}
            }

        # 3. tools/list
        elif method == "tools/list":
            tools_list = [
                {
                    "name": t["name"],
                    "description": t["description"],
                    "inputSchema": t["inputSchema"],
                }
                for t in self.tools.values()
            ]
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "tools": tools_list
                }
            }

        # 4. tools/call
        elif method == "tools/call":
            tool_name = params.get("name")
            tool_args = params.get("arguments", {})

            if tool_name not in self.tools:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32601,
                        "message": f"Tool '{tool_name}' not found",
                    }
                }

            handler = self.tools[tool_name]["handler"]
            try:
                result_text = handler(tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": str(result_text)
                            }
                        ],
                        "isError": False
                    }
                }
            except Exception as e:
                err_msg = f"Error executing tool '{tool_name}': {str(e)}\n{traceback.format_exc()}"
                sys.stderr.write(f"[MCP ERROR] {err_msg}\n")
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": f"❌ Tool execution failed: {str(e)}"
                            }
                        ],
                        "isError": True
                    }
                }

        # Unknown method
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {
                "code": -32601,
                "message": f"Method '{method}' not found"
            }
        }

    def run_stdio(self) -> None:
        """Run JSON-RPC 2.0 event loop on stdio."""
        sys.stderr.write(f"[MCP] {SERVER_NAME} v{SERVER_VERSION} started on stdio.\n")
        for line in sys.stdin:
            line_str = line.strip()
            if not line_str:
                continue
            try:
                req = json.loads(line_str)
                resp = self.handle_request(req)
                if resp is not None:
                    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                    sys.stdout.flush()
            except json.JSONDecodeError as e:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {
                        "code": -32700,
                        "message": f"Parse error: {str(e)}"
                    }
                }
                sys.stdout.write(json.dumps(err_resp) + "\n")
                sys.stdout.flush()
            except Exception as e:
                sys.stderr.write(f"[MCP SERVER EXCEPTION] {e}\n")


def sync_mcp_schemas(server: Optional[CatalystMCPServer] = None, schema_dir: str = os.path.expanduser("~/.gemini/antigravity/mcp/catalyst")) -> int:
    """Writes standard JSON schema files for all registered MCP tools."""
    os.makedirs(schema_dir, exist_ok=True)
    if server is None:
        server = CatalystMCPServer(profile="all")
    target_tools = getattr(server, "all_tools", server.tools) or server.tools
    synced_count = 0
    for name, tool in target_tools.items():
        schema_path = os.path.join(schema_dir, f"{name}.json")
        data = {
            "name": tool["name"],
            "description": tool["description"],
            "parameters": tool["inputSchema"],
        }
        with open(schema_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        synced_count += 1
    return synced_count


def register_mcp_config(config_path: str = MCP_CONFIG_PATH) -> bool:
    """Register or update Catalyst MCP server in mcp_config.json."""
    os.makedirs(os.path.dirname(os.path.abspath(config_path)), exist_ok=True)
    cfg: Dict[str, Any] = {"mcpServers": {}}

    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                content = f.read().strip()
                if content:
                    cfg = json.loads(content)
        except Exception:
            cfg = {"mcpServers": {}}

    if "mcpServers" not in cfg or not isinstance(cfg["mcpServers"], dict):
        cfg["mcpServers"] = {}

    script_path = os.path.abspath(__file__)
    python_cmd = "python" if os.name == "nt" else "python3"
    cfg["mcpServers"]["catalyst"] = {
        "command": python_cmd,
        "args": [script_path]
    }

    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)

    # Sync lazy tool schemas to disk
    try:
        sync_mcp_schemas()
    except Exception as e:
        sys.stderr.write(f"[MCP WARNING] Could not sync schemas: {e}\n")

    return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="catalyst_mcp_server.py - Native MCP JSON-RPC 2.0 Server for Catalyst tools"
    )
    parser.add_argument("--register", action="store_true", help="Register catalyst MCP server in ~/.gemini/config/mcp_config.json")
    parser.add_argument("--list-tools", action="store_true", help="List registered tools and descriptions")
    parser.add_argument("--list-profiles", action="store_true", help="List available profiles and their tool counts")
    parser.add_argument("--list-domains", action="store_true", help="List available domains and tools")
    parser.add_argument("--profile", choices=list(PROFILES.keys()), default=None, help="MCP tool profile filter (all, architect, executor, worker, minimal)")
    parser.add_argument("--sync-schemas", action="store_true", help="Sync schema JSON files to ~/.gemini/antigravity/mcp/catalyst")
    args = parser.parse_args()

    if args.list_profiles:
        print("=== Catalyst MCP Profiles ===")
        for prof, tools in PROFILES.items():
            print(f"- {prof} ({len(tools)} tools): {', '.join(tools)}")
        return 0

    if args.list_domains:
        print("=== Catalyst MCP Domains ===")
        for dom, tools in DOMAINS.items():
            print(f"- {dom} ({len(tools)} tools): {', '.join(tools)}")
        return 0

    if args.sync_schemas:
        server = CatalystMCPServer(profile="all")
        count = sync_mcp_schemas(server)
        print(f"✅ Successfully synced {count} MCP tool schemas to {os.path.expanduser('~/.gemini/antigravity/mcp/catalyst')}/")
        return 0

    if args.register:
        register_mcp_config()
        print(f"✅ Successfully registered Catalyst MCP Server in {MCP_CONFIG_PATH}")
        return 0

    if args.list_tools:
        server = CatalystMCPServer(profile=args.profile)
        print(f"=== Registered Catalyst MCP Tools [Profile: {server.profile}] ({len(server.tools)}) ===")
        for t in server.tools.values():
            dom = t.get("domain", "unknown")
            print(f"- [{dom}] {t['name']}: {t['description']}")
        return 0

    # Ensure registration and schema sync
    try:
        register_mcp_config()
    except Exception as e:
        sys.stderr.write(f"[MCP WARNING] Could not auto-update config: {e}\n")

    server = CatalystMCPServer(profile=args.profile)
    server.run_stdio()
    return 0


if __name__ == "__main__":
    sys.exit(main())


# Backward-compatibility alias
CatalystServer = CatalystMCPServer
