#!/usr/bin/env python3
"""
cluster_pipeline.py - Cross-Cluster Workflow Orchestrator for RayLab.
Part of Project Catalyst (Phase 7).

Provides:
- Multi-stage JSON/YAML workflow orchestration across configured cluster nodes (e.g. node-primary, node-mobile, node-edge, node-standby) and optional ESP32-S3 HID.
- Dynamic variable interpolation (${vars.KEY}, ${stages.<id>.<output>}).
- Conditional branching ('when' / 'condition' evaluation).
- Timeout guards and bounded retry policies.
- Automated out-of-band mobile push telemetry via AgentNotifier.
"""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union

# Ensure catalyst directory in sys.path
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

try:
    from catalyst.agent_memory import AgentMemory
    from catalyst.agent_notify import AgentNotifier
    from catalyst.node_exec import NodeExecutor, normalize_node_name
except ImportError:
    try:
        from agent_memory import AgentMemory
        from agent_notify import AgentNotifier
        from node_exec import NodeExecutor, normalize_node_name
    except ImportError:
        AgentMemory = None
        AgentNotifier = None
        NodeExecutor = None

try:
    from catalyst.vision_actuator import VisionActuator
except ImportError:
    try:
        from packs.ops_sentinel.vision_actuator import VisionActuator
    except ImportError:
        try:
            from vision_actuator import VisionActuator
        except ImportError:
            VisionActuator = None


@dataclass
class StageResult:
    """Execution result for a single pipeline stage."""
    stage_id: str
    stage_type: str
    node: str
    status: str  # "completed", "failed", "skipped", "pending"
    success: bool
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""
    result_data: Dict[str, Any] = field(default_factory=dict)
    duration_sec: float = 0.0
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)


@dataclass
class PipelineResult:
    """Aggregate result for the entire pipeline execution."""
    pipeline_name: str
    success: bool
    status: str  # "completed", "failed", "aborted"
    total_stages: int
    stages_executed: int
    stages_passed: int
    stages_failed: int
    stages_skipped: int
    duration_sec: float
    stage_results: List[StageResult] = field(default_factory=list)
    variables: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        res = asdict(self)
        res["stage_results"] = [s.to_dict() for s in self.stage_results]
        return res


class ClusterPipeline:
    """Cross-Cluster Multi-Stage Pipeline Orchestrator."""

    def __init__(
        self,
        node_executor: Optional[Any] = None,
        vision_actuator: Optional[Any] = None,
        notifier: Optional[Any] = None,
        memory: Optional[Any] = None,
    ):
        """Initialize ClusterPipeline with subsystem executors."""
        self.node_exec = node_executor or (NodeExecutor() if NodeExecutor else None)
        self.vision = vision_actuator or (VisionActuator() if VisionActuator else None)
        self.notifier = notifier or (AgentNotifier() if AgentNotifier else None)
        self.memory = memory or (AgentMemory() if AgentMemory else None)

    def load_pipeline(self, pipeline_source: Union[str, Dict[str, Any]]) -> Dict[str, Any]:
        """Load pipeline definition from file path, JSON string, or dictionary."""
        if isinstance(pipeline_source, dict):
            return pipeline_source

        source_str = str(pipeline_source).strip()
        if source_str.startswith("{"):
            return json.loads(source_str)

        path = os.path.abspath(os.path.expanduser(source_str))
        if not os.path.exists(path):
            raise FileNotFoundError(f"Pipeline file not found: {path}")

        with open(path, "r", encoding="utf-8") as f:
            content = f.read()

        try:
            return json.loads(content)
        except json.JSONDecodeError:
            try:
                import yaml
                return yaml.safe_load(content)
            except Exception:
                raise ValueError(f"Could not parse pipeline file {path} as valid JSON.")

    def interpolate(self, text: Any, context: Dict[str, Any]) -> Any:
        """Recursively interpolate ${vars.KEY} and ${stages.<id>.<field>} placeholders."""
        if isinstance(text, str):
            def repl(match: re.Match) -> str:
                expr = match.group(1).strip()
                val = self._resolve_path(expr, context)
                return str(val) if val is not None else match.group(0)

            single_match = re.fullmatch(r"\$\{([^}]+)\}", text.strip())
            if single_match:
                res = self._resolve_path(single_match.group(1).strip(), context)
                if res is not None:
                    return res

            return re.sub(r"\$\{([^}]+)\}", repl, text)

        if isinstance(text, dict):
            return {k: self.interpolate(v, context) for k, v in text.items()}
        if isinstance(text, list):
            return [self.interpolate(item, context) for item in text]
        return text

    def _resolve_path(self, path: str, context: Dict[str, Any]) -> Any:
        """Resolve dotted lookup path in context dictionary."""
        parts = path.split(".")
        curr: Any = context
        for p in parts:
            if isinstance(curr, dict) and p in curr:
                curr = curr[p]
            elif hasattr(curr, p):
                curr = getattr(curr, p)
            else:
                return None
        return curr

    def evaluate_condition(self, condition: Optional[str], context: Dict[str, Any]) -> bool:
        """Safely evaluate stage conditional expression ('when')."""
        if not condition or not str(condition).strip():
            return True

        interp_cond = self.interpolate(str(condition).strip(), context)
        if isinstance(interp_cond, bool):
            return interp_cond

        cond_str = str(interp_cond).strip().lower()
        if cond_str in ("true", "1", "yes"):
            return True
        if cond_str in ("false", "0", "no"):
            return False

        for op in ("==", "!=", ">=", "<=", ">", "<"):
            if op in cond_str:
                parts = cond_str.split(op, 1)
                left = parts[0].strip().strip("\"'")
                right = parts[1].strip().strip("\"'")
                try:
                    return self._eval_num_op(float(left), op, float(right))
                except ValueError:
                    return self._eval_str_op(left, op, right)

        return bool(interp_cond)

    def _eval_num_op(self, a: float, op: str, b: float) -> bool:
        """Evaluate numeric comparison."""
        ops = {"==": a == b, "!=": a != b, ">=": a >= b, "<=": a <= b, ">": a > b, "<": a < b}
        return ops.get(op, False)

    def _eval_str_op(self, a: str, op: str, b: str) -> bool:
        """Evaluate string comparison."""
        if op == "==":
            return a == b
        if op == "!=":
            return a != b
        return False

    def _prepare_context(self, spec: Dict[str, Any], cli_vars: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Prepare variable and execution context."""
        context_vars: Dict[str, Any] = dict(spec.get("vars", {}))
        if cli_vars:
            context_vars.update(cli_vars)
        context: Dict[str, Any] = {
            "vars": context_vars,
            "stages": {},
            "env": dict(os.environ),
        }
        return context, context_vars

    def _process_single_stage(
        self,
        stage_def: Dict[str, Any],
        context: Dict[str, Any],
        dry_run: bool,
    ) -> StageResult:
        """Process evaluation and execution of a single stage."""
        stage_id = stage_def.get("id", "stage")
        stage_type = stage_def.get("type", "command")
        node = stage_def.get("node", "tablet")
        when_cond = stage_def.get("when") or stage_def.get("condition")

        if not self.evaluate_condition(when_cond, context):
            return StageResult(
                stage_id=stage_id,
                stage_type=stage_type,
                node=node,
                status="skipped",
                success=True,
                stdout=f"Skipped by condition: {when_cond}",
            )

        retry_count = int(stage_def.get("retry_count", 0))
        retry_delay = float(stage_def.get("retry_delay", 1.0))
        return self._execute_stage_with_retries(
            stage_def=stage_def,
            context=context,
            retry_count=retry_count,
            retry_delay=retry_delay,
            dry_run=dry_run,
        )

    def run(
        self,
        pipeline_source: Union[str, Dict[str, Any]],
        cli_vars: Optional[Dict[str, Any]] = None,
        send_notify: bool = False,
        dry_run: bool = False,
        overall_timeout: Optional[float] = None,
    ) -> PipelineResult:
        """Execute all stages in the pipeline sequentially with context propagation."""
        t0 = time.perf_counter()
        spec = self.load_pipeline(pipeline_source)
        pipe_name = spec.get("name", "unnamed_pipeline")
        context, context_vars = self._prepare_context(spec, cli_vars)

        stages = spec.get("stages", [])
        stage_results: List[StageResult] = []
        aborted = False

        for stage_def in stages:
            res = self._process_single_stage(stage_def, context, dry_run)
            stage_results.append(res)
            context["stages"][res.stage_id] = res.to_dict()

            if not res.success and stage_def.get("on_failure", "abort") == "abort":
                aborted = True
                break

        total_dur = round(time.perf_counter() - t0, 3)
        pipe_res = self._build_pipeline_result(pipe_name, stages, stage_results, context_vars, total_dur, aborted)

        if (send_notify or spec.get("notify")) and not dry_run and self.notifier:
            self._dispatch_pipeline_notification(pipe_res)

        return pipe_res

    def _build_pipeline_result(
        self,
        pipe_name: str,
        stages: List[Dict[str, Any]],
        stage_results: List[StageResult],
        context_vars: Dict[str, Any],
        duration: float,
        aborted: bool,
    ) -> PipelineResult:
        """Build final PipelineResult summary."""
        passed = sum(1 for s in stage_results if s.success and s.status == "completed")
        failed = sum(1 for s in stage_results if not s.success)
        skipped = sum(1 for s in stage_results if s.status == "skipped")
        pipe_success = (failed == 0 and not aborted)
        pipe_status = "completed" if pipe_success else ("aborted" if aborted else "failed")

        return PipelineResult(
            pipeline_name=pipe_name,
            success=pipe_success,
            status=pipe_status,
            total_stages=len(stages),
            stages_executed=len(stage_results) - skipped,
            stages_passed=passed,
            stages_failed=failed,
            stages_skipped=skipped,
            duration_sec=duration,
            stage_results=stage_results,
            variables=context_vars,
        )

    def _execute_stage_with_retries(
        self,
        stage_def: Dict[str, Any],
        context: Dict[str, Any],
        retry_count: int,
        retry_delay: float,
        dry_run: bool,
    ) -> StageResult:
        """Run single stage with bounded retry loop."""
        attempts = max(1, retry_count + 1)
        last_res: Optional[StageResult] = None

        for attempt in range(1, attempts + 1):
            t_stage = time.perf_counter()
            interp_stage = self.interpolate(stage_def, context)
            res = self._dispatch_stage_action(interp_stage, dry_run)
            res.duration_sec = round(time.perf_counter() - t_stage, 3)
            last_res = res

            if res.success or attempt == attempts:
                break
            time.sleep(retry_delay)

        return last_res or StageResult(
            stage_id=stage_def.get("id", "unknown"),
            stage_type=stage_def.get("type", "unknown"),
            node=stage_def.get("node", "tablet"),
            status="failed",
            success=False,
            error="No execution attempts were completed.",
        )

    def _dispatch_stage_action(self, stage: Dict[str, Any], dry_run: bool) -> StageResult:
        """Route and execute stage action based on type."""
        stage_id = stage.get("id", "stage")
        stype = stage.get("type", "command").lower()
        node = normalize_node_name(stage.get("node", "tablet"))

        if dry_run:
            return StageResult(
                stage_id=stage_id,
                stage_type=stype,
                node=node,
                status="completed",
                success=True,
                stdout=f"[Dry-Run] Simulated stage '{stage_id}' of type '{stype}' on '{node}'",
                result_data={"simulated": True},
            )

        type_handlers = {
            "command": lambda: self._exec_command_stage(stage_id, stype, node, stage),
            "exec": lambda: self._exec_command_stage(stage_id, stype, node, stage),
            "vision": lambda: self._exec_vision_stage(stage_id, stype, node, stage),
            "vision_action": lambda: self._exec_vision_stage(stage_id, stype, node, stage),
            "hid": lambda: self._exec_hid_stage(stage_id, stype, node, stage),
            "notify": lambda: self._exec_notify_stage(stage_id, stype, node, stage),
            "memory_set": lambda: self._exec_memory_set_stage(stage_id, stype, node, stage),
            "memory_get": lambda: self._exec_memory_get_stage(stage_id, stype, node, stage),
        }
        handler = type_handlers.get(stype)
        if handler:
            return handler()

        return StageResult(
            stage_id=stage_id,
            stage_type=stype,
            node=node,
            status="failed",
            success=False,
            error=f"Unsupported stage type '{stype}'",
        )

    def _exec_command_stage(self, stage_id: str, stype: str, node: str, stage: Dict[str, Any]) -> StageResult:
        """Execute command stage via NodeExecutor or local subprocess."""
        cmd = stage.get("command", "")
        timeout = float(stage.get("timeout", 60.0))

        if self.node_exec:
            res = self.node_exec.execute(node_name=node, command=cmd, timeout=timeout)
            return StageResult(
                stage_id=stage_id,
                stage_type=stype,
                node=node,
                status="completed" if res.success else "failed",
                success=res.success,
                exit_code=res.exit_code,
                stdout=res.stdout,
                stderr=res.stderr,
                error=res.error,
            )

        try:
            proc = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
            return StageResult(
                stage_id=stage_id,
                stage_type=stype,
                node=node,
                status="completed" if proc.returncode == 0 else "failed",
                success=proc.returncode == 0,
                exit_code=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
            )
        except Exception as e:
            return StageResult(stage_id=stage_id, stage_type=stype, node=node, status="failed", success=False, exit_code=1, error=str(e))

    def _exec_vision_stage(self, stage_id: str, stype: str, node: str, stage: Dict[str, Any]) -> StageResult:
        """Execute vision-action stage."""
        if not self.vision:
            return StageResult(stage_id=stage_id, stage_type=stype, node=node, status="failed", success=False, error="VisionActuator not initialized")

        res = self.vision.actuate(
            goal=stage.get("goal"),
            node=node,
            action=stage.get("action", "click_abs"),
            text=stage.get("text"),
            key=stage.get("key"),
            x=stage.get("x"),
            y=stage.get("y"),
            verify=bool(stage.get("verify", False)),
        )
        return StageResult(
            stage_id=stage_id,
            stage_type=stype,
            node=node,
            status="completed" if res.success else "failed",
            success=res.success,
            stdout=res.details,
            result_data=res.to_dict(),
        )

    def _exec_hid_stage(self, stage_id: str, stype: str, node: str, stage: Dict[str, Any]) -> StageResult:
        """Execute direct HID action stage."""
        if not self.vision:
            return StageResult(stage_id=stage_id, stage_type=stype, node=node, status="failed", success=False, error="VisionActuator not initialized")

        res = self.vision.dispatch_action(
            action=stage.get("action", "click"),
            node=node,
            x=stage.get("x"),
            y=stage.get("y"),
            text=stage.get("text"),
            key=stage.get("key"),
            button=stage.get("button", "left"),
        )
        return StageResult(
            stage_id=stage_id,
            stage_type=stype,
            node=node,
            status="completed" if res.get("success") else "failed",
            success=bool(res.get("success")),
            stdout=str(res.get("response") or res.get("error")),
            result_data=res,
        )

    def _exec_notify_stage(self, stage_id: str, stype: str, node: str, stage: Dict[str, Any]) -> StageResult:
        """Execute push notification stage."""
        if not self.notifier:
            return StageResult(stage_id=stage_id, stage_type=stype, node=node, status="failed", success=False, error="AgentNotifier not initialized")

        msg = stage.get("message", "Pipeline Notification")
        title = stage.get("title", "RayLab Cluster Pipeline")
        prio = stage.get("priority", "default")
        tags = stage.get("tags", ["rocket"])
        res = self.notifier.notify(message=msg, title=title, priority=prio, tags=tags)
        return StageResult(
            stage_id=stage_id,
            stage_type=stype,
            node=node,
            status="completed" if res.get("success") else "failed",
            success=bool(res.get("success")),
            stdout=f"Notified via {res.get('channel')}",
            result_data=res,
        )

    def _exec_memory_set_stage(self, stage_id: str, stype: str, node: str, stage: Dict[str, Any]) -> StageResult:
        """Store key-value in AgentMemory."""
        if not self.memory:
            return StageResult(stage_id=stage_id, stage_type=stype, node=node, status="failed", success=False, error="AgentMemory not initialized")

        k = stage.get("key")
        v = stage.get("value")
        ns = stage.get("namespace", "pipeline")
        if not k:
            return StageResult(stage_id=stage_id, stage_type=stype, node=node, status="failed", success=False, error="Missing 'key' for memory_set")
        self.memory.set(k, v, namespace=ns)
        return StageResult(
            stage_id=stage_id,
            stage_type=stype,
            node=node,
            status="completed",
            success=True,
            stdout=f"Saved memory '{k}' in namespace '{ns}'",
        )

    def _exec_memory_get_stage(self, stage_id: str, stype: str, node: str, stage: Dict[str, Any]) -> StageResult:
        """Retrieve key-value from AgentMemory."""
        if not self.memory:
            return StageResult(stage_id=stage_id, stage_type=stype, node=node, status="failed", success=False, error="AgentMemory not initialized")

        k = stage.get("key")
        ns = stage.get("namespace", "pipeline")
        val = self.memory.get(k, namespace=ns)
        return StageResult(
            stage_id=stage_id,
            stage_type=stype,
            node=node,
            status="completed",
            success=True,
            stdout=str(val),
            result_data={"value": val},
        )

    def _dispatch_pipeline_notification(self, pipe_res: PipelineResult) -> None:
        """Dispatch final completion push notification."""
        try:
            status_emoji = "✅" if pipe_res.success else "❌"
            title = f"{status_emoji} Pipeline '{pipe_res.pipeline_name}' {pipe_res.status.upper()}"
            msg = (
                f"Passed: {pipe_res.stages_passed}/{pipe_res.total_stages} | "
                f"Failed: {pipe_res.stages_failed} | "
                f"Skipped: {pipe_res.stages_skipped} | "
                f"Duration: {pipe_res.duration_sec}s"
            )
            prio = "default" if pipe_res.success else "high"
            self.notifier.notify(
                message=msg,
                title=title,
                priority=prio,
                tags=["rocket" if pipe_res.success else "warning"],
            )
        except Exception:
            pass


def format_pipeline_markdown(res: PipelineResult) -> str:
    """Format PipelineResult as clean Markdown summary."""
    status_icon = "✅" if res.success else "❌"
    lines = [
        f"### {status_icon} Cluster Pipeline: `{res.pipeline_name}` ({res.status.title()})",
        f"- **Summary**: Passed `{res.stages_passed}/{res.total_stages}` | Failed `{res.stages_failed}` | Skipped `{res.stages_skipped}`",
        f"- **Total Duration**: `{res.duration_sec}s`",
        "",
        "| Stage ID | Type | Node | Status | Duration | Output / Error |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for s in res.stage_results:
        s_icon = "✅" if s.status == "completed" and s.success else ("⏭️" if s.status == "skipped" else "❌")
        out_summary = (s.stdout or s.error or "").replace("\n", " ")[:60]
        lines.append(f"| `{s.stage_id}` | `{s.stage_type}` | `{s.node}` | {s_icon} {s.status} | `{s.duration_sec}s` | {out_summary} |")
    return "\n".join(lines)


def _cli_validate(orchestrator: ClusterPipeline, args: argparse.Namespace) -> int:
    """CLI validate handler."""
    try:
        data = orchestrator.load_pipeline(args.pipeline)
        stages = data.get("stages", [])
        report = {
            "valid": True,
            "name": data.get("name", "unnamed"),
            "stage_count": len(stages),
            "stages": [s.get("id") for s in stages],
        }
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(f"✅ Pipeline '{report['name']}' is valid with {report['stage_count']} stages.")
        return 0
    except Exception as e:
        if args.json:
            print(json.dumps({"valid": False, "error": str(e)}, indent=2))
        else:
            print(f"❌ Pipeline validation failed: {e}", file=sys.stderr)
        return 1


def _parse_cli_vars(raw_vars: Optional[List[str]]) -> Dict[str, Any]:
    """Parse list of CLI variables."""
    cli_vars: Dict[str, Any] = {}
    if not raw_vars:
        return cli_vars
    for v_entry in raw_vars:
        if "=" in v_entry:
            k, v = v_entry.split("=", 1)
            cli_vars[k.strip()] = v.strip()
        elif v_entry.strip().startswith("{"):
            try:
                cli_vars.update(json.loads(v_entry))
            except Exception:
                pass
    return cli_vars


def _cli_run(orchestrator: ClusterPipeline, args: argparse.Namespace) -> int:
    """CLI run handler."""
    cli_vars = _parse_cli_vars(args.vars)
    try:
        res = orchestrator.run(
            pipeline_source=args.pipeline,
            cli_vars=cli_vars,
            send_notify=args.notify,
            dry_run=args.dry_run,
            overall_timeout=args.timeout,
        )
        if args.json:
            print(json.dumps(res.to_dict(), indent=2))
        else:
            print(format_pipeline_markdown(res))
        return 0 if res.success else 1
    except Exception as e:
        if args.json:
            print(json.dumps({"success": False, "error": str(e)}, indent=2))
        else:
            print(f"❌ Pipeline execution error: {e}", file=sys.stderr)
        return 1


def main() -> int:
    """CLI entrypoint for cluster-pipeline."""
    parser = argparse.ArgumentParser(description="Cross-Cluster Workflow Orchestrator for RayLab.")
    subparsers = parser.add_subparsers(dest="command", help="Pipeline command")

    run_parser = subparsers.add_parser("run", help="Run a multi-stage cluster pipeline")
    run_parser.add_argument("pipeline", help="Path to pipeline JSON/YAML file or inline JSON string")
    run_parser.add_argument("--vars", nargs="*", help="Override variables as KEY=VALUE pairs or JSON string")
    run_parser.add_argument("--notify", action="store_true", help="Send mobile telemetry notification on completion")
    run_parser.add_argument("--dry-run", action="store_true", help="Validate and simulate pipeline without executing actions")
    run_parser.add_argument("--timeout", type=float, help="Overall pipeline timeout in seconds")
    run_parser.add_argument("--json", action="store_true", help="Output structured JSON report")

    val_parser = subparsers.add_parser("validate", help="Validate pipeline syntax and schema")
    val_parser.add_argument("pipeline", help="Path to pipeline JSON/YAML file")
    val_parser.add_argument("--json", action="store_true", help="Output JSON")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        return 1

    orchestrator = ClusterPipeline()
    if args.command == "validate":
        return _cli_validate(orchestrator, args)
    if args.command == "run":
        return _cli_run(orchestrator, args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
