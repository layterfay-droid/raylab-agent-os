"""
Project Catalyst - Agent-Centric Superpower Tools.
Phase 1: AST Mapper & Surgical AST Patcher
Phase 2: Smart Test Runner, Agent Memory Store, Auto Checkpoint & Rollback
Phase 3: Ollama Pipe, Smart Diff, Catalyst MCP Server
Phase 4: Code Impact Radar, Test Scaffold Auto-Tester, Code Health Lens, Task Graph Mission HUD
Phase 5: Multi-Node Exec, MCU & Serial Pulse, Systemd & Port Service Pulse
Phase 6: Mobile Telemetry Notifier, Cluster Sentinel Heartbeat
Phase 7: Vision-Action Actuator, Dynamic Skill Forge, Cross-Cluster Workflow Pipeline
"""

from catalyst.ast_mapper import (
    PythonASTParser,
    PolyglotParser,
    parse_source_file,
    filter_symbols,
    format_outline,
    SymbolInfo
)
from catalyst.surgical_ast_patcher import (
    ASTSymbolFinder,
    cmd_extract,
    cmd_replace,
    cmd_insert,
    cmd_delete,
    cmd_rollback
)
from catalyst.smart_test_runner import (
    run_tests,
    detect_and_parse_output,
    strip_ansi,
    TestRunSummary,
    FailureDetail,
    PythonUnittestParser,
    PytestParser,
    JestNpmParser,
    GenericRunnerParser,
    format_compact_markdown
)
from catalyst.agent_memory import AgentMemory
from catalyst.auto_checkpoint import AutoCheckpoint
from catalyst.ollama_pipe import (
    OllamaPipe,
    OllamaPipeError,
    query_ollama,
    list_models,
    check_health
)
from catalyst.smart_diff import (
    SmartDiff,
    ASTDiffExtractor,
    SymbolDelta,
    FileDiffResult,
    DiffSummary,
    format_markdown_thai
)
from catalyst.catalyst_mcp_server import (
    CatalystMCPServer,
    register_mcp_config
)
from catalyst.code_impact import (
    CodeImpactAnalyzer,
    CallerReference,
    SymbolImpact,
    FileImpactResult,
    format_callers_markdown,
    format_impact_markdown
)
from catalyst.test_scaffold import (
    TestScaffoldGenerator,
    generate_scaffold
)
from catalyst.code_health import (
    CodeHealthChecker,
    FunctionHealth,
    FileHealthReport,
    format_health_report
)
from catalyst.task_graph import (
    TaskGraph,
    TaskGraphError,
    DependencyCycleError,
    DependencyUnmetError
)
from catalyst.node_exec import (
    NodeExecutor,
    DEFAULT_NODES,
    NODE_ALIASES,
    normalize_node_name,
    check_tcp_port,
    format_list_nodes_markdown,
    format_execution_markdown,
    format_multi_execution_markdown
)
try:
    from catalyst.mcu_pulse import (
        MCUPulse,
        KNOWN_VID_PID,
        get_user_dialout_status,
        find_usb_sysfs_info,
        check_port_lock_state,
        format_scan_markdown as format_mcu_markdown
    )
except ImportError:
    try:
        from packs.ops_sentinel.mcu_pulse import (
            MCUPulse,
            KNOWN_VID_PID,
            get_user_dialout_status,
            find_usb_sysfs_info,
            check_port_lock_state,
            format_scan_markdown as format_mcu_markdown
        )
    except ImportError:
        MCUPulse = None
        KNOWN_VID_PID = {}
        get_user_dialout_status = None
        find_usb_sysfs_info = None
        check_port_lock_state = None
        format_mcu_markdown = None
from catalyst.service_pulse import (
    ServicePulse,
    DEFAULT_SERVICES,
    KNOWN_PORT_ROLES,
    run_systemctl_show,
    parse_ss_line,
    format_scan_markdown as format_service_markdown,
    format_free_port_markdown
)
from catalyst.agent_notify import (
    AgentNotifier,
    DEFAULT_NTFY_SERVER,
    DEFAULT_NTFY_TOPIC,
)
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
        RayLabSentinel = None
        install_systemd_service = None
        uninstall_systemd_service = None
try:
    from catalyst.vision_actuator import (
        VisionActuator,
        UIElementLocation,
        ActionResult,
        format_actuation_markdown,
    )
except ImportError:
    try:
        from packs.ops_sentinel.vision_actuator import (
            VisionActuator,
            UIElementLocation,
            ActionResult,
            format_actuation_markdown,
        )
    except ImportError:
        VisionActuator = None
        UIElementLocation = None
        ActionResult = None
        format_actuation_markdown = None
from catalyst.skill_forge import (
    SkillForge,
    SkillSpec,
    ValidationReport,
    format_skills_list_markdown,
    format_validation_markdown,
)
from catalyst.cluster_pipeline import (
    ClusterPipeline,
    StageResult,
    PipelineResult,
    format_pipeline_markdown,
)

__all__ = [
    # Phase 1
    "PythonASTParser",
    "PolyglotParser",
    "parse_source_file",
    "filter_symbols",
    "format_outline",
    "SymbolInfo",
    "ASTSymbolFinder",
    "cmd_extract",
    "cmd_replace",
    "cmd_insert",
    "cmd_delete",
    "cmd_rollback",
    # Phase 2
    "run_tests",
    "detect_and_parse_output",
    "strip_ansi",
    "TestRunSummary",
    "FailureDetail",
    "PythonUnittestParser",
    "PytestParser",
    "JestNpmParser",
    "GenericRunnerParser",
    "format_compact_markdown",
    "AgentMemory",
    "AutoCheckpoint",
    # Phase 3
    "OllamaPipe",
    "OllamaPipeError",
    "query_ollama",
    "list_models",
    "check_health",
    "SmartDiff",
    "ASTDiffExtractor",
    "SymbolDelta",
    "FileDiffResult",
    "DiffSummary",
    "format_markdown_thai",
    "CatalystMCPServer",
    "register_mcp_config",
    # Phase 4
    "CodeImpactAnalyzer",
    "CallerReference",
    "SymbolImpact",
    "FileImpactResult",
    "format_callers_markdown",
    "format_impact_markdown",
    "TestScaffoldGenerator",
    "generate_scaffold",
    "CodeHealthChecker",
    "FunctionHealth",
    "FileHealthReport",
    "format_health_report",
    "TaskGraph",
    "TaskGraphError",
    "DependencyCycleError",
    "DependencyUnmetError",
    # Phase 5
    "NodeExecutor",
    "DEFAULT_NODES",
    "NODE_ALIASES",
    "normalize_node_name",
    "check_tcp_port",
    "format_list_nodes_markdown",
    "format_execution_markdown",
    "format_multi_execution_markdown",
    "MCUPulse",
    "KNOWN_VID_PID",
    "get_user_dialout_status",
    "find_usb_sysfs_info",
    "check_port_lock_state",
    "format_mcu_markdown",
    "ServicePulse",
    "DEFAULT_SERVICES",
    "KNOWN_PORT_ROLES",
    "run_systemctl_show",
    "parse_ss_line",
    "format_service_markdown",
    "format_free_port_markdown",
    # Phase 6
    "AgentNotifier",
    "DEFAULT_NTFY_SERVER",
    "DEFAULT_NTFY_TOPIC",
    "RayLabSentinel",
    "install_systemd_service",
    "uninstall_systemd_service",
    # Phase 7
    "VisionActuator",
    "UIElementLocation",
    "ActionResult",
    "format_actuation_markdown",
    "SkillForge",
    "SkillSpec",
    "ValidationReport",
    "format_skills_list_markdown",
    "format_validation_markdown",
    "ClusterPipeline",
    "StageResult",
    "PipelineResult",
    "format_pipeline_markdown",
]
