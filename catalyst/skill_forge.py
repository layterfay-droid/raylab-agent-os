#!/usr/bin/env python3
"""
skill_forge.py - Autonomous Dynamic Skill Evolution & Compiler for RayLab.
Part of Project Catalyst (Phase 7).

Provides:
- Compiles standard Antigravity Skill packages into ~/.gemini/config/skills/<skill-name>/SKILL.md.
- Strict YAML frontmatter and structured markdown generation.
- Built-in skill linter, syntax checker, and structural validator.
- Automated catalog registration in SQLite AgentMemory.
- Skill export and bundling.
"""

import argparse
import ast
import json
import os
import re
import shutil
import sys
import tarfile
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union

# Ensure catalyst directory in sys.path
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

try:
    from agent_memory import AgentMemory
except ImportError:
    try:
        from catalyst.agent_memory import AgentMemory
    except ImportError:
        AgentMemory = None

DEFAULT_SKILLS_DIR = os.path.expanduser("~/.gemini/config/skills")
BUILTIN_SKILLS_DIR = os.path.expanduser("~/.gemini/antigravity/builtin/skills")


@dataclass
class SkillSpec:
    """Specification data used to compile an Antigravity skill."""
    name: str
    description: str
    title: Optional[str] = None
    overview: str = ""
    commands: str = ""
    workflow: str = ""
    troubleshooting: str = ""
    scripts: Dict[str, str] = field(default_factory=dict)
    references: Dict[str, str] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)


@dataclass
class ValidationReport:
    """Skill validation and linting report."""
    valid: bool
    skill_name: str
    skill_path: str
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    has_frontmatter: bool = False
    has_scripts: bool = False
    script_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)


class SkillForge:
    """Autonomous Self-Learning Skill Compiler and Linter."""

    def __init__(
        self,
        skills_dir: str = DEFAULT_SKILLS_DIR,
        agent_memory: Optional[Any] = None,
    ):
        """Initialize SkillForge instance."""
        self.skills_dir = os.path.abspath(os.path.expanduser(skills_dir))
        self.memory = agent_memory or (AgentMemory() if AgentMemory else None)
        os.makedirs(self.skills_dir, exist_ok=True)

    def normalize_skill_name(self, name: str) -> str:
        """Sanitize and format skill name to kebab-case."""
        cleaned = name.strip().lower().replace("_", "-")
        cleaned = re.sub(r"[^a-z0-9-]+", "-", cleaned)
        cleaned = re.sub(r"-+", "-", cleaned).strip("-")
        return cleaned or "custom-skill"

    def compile_skill_markdown(self, spec: SkillSpec) -> str:
        """Generate valid Antigravity SKILL.md with strict YAML frontmatter."""
        name = self.normalize_skill_name(spec.name)
        desc = spec.description.strip().replace("\n", " ")
        title = spec.title or name.replace("-", " ").title()

        lines = [
            "---",
            f"name: {name}",
            "description: >",
            f"  {desc}",
            "---",
            "",
            f"# {title}",
            "",
            spec.overview.strip() or f"Autonomous skill for `{name}`.",
            "",
            "## 🚀 Quick Reference & CLI Commands",
            "",
        ]

        if spec.commands.strip():
            lines.extend(["```bash", spec.commands.strip(), "```", ""])
        else:
            lines.extend(["```bash", f"# Execute {name} operations", f"python3 -m {name} --help", "```", ""])

        lines.extend([
            "## 📖 Workflow & Architecture",
            "",
            spec.workflow.strip() or f"Standard execution pipeline for `{name}`.",
            "",
            "## ⚠️ Error Handling & Troubleshooting",
            "",
            spec.troubleshooting.strip() or "Inspect stdout/stderr logs and verify runtime environment flags.",
            "",
        ])

        return "\n".join(lines)

    def _write_companion_files(self, target_dir: str, spec: SkillSpec) -> None:
        """Write auxiliary scripts and reference documentation files."""
        if spec.scripts:
            scripts_dir = os.path.join(target_dir, "scripts")
            os.makedirs(scripts_dir, exist_ok=True)
            for fname, code in spec.scripts.items():
                s_path = os.path.join(scripts_dir, fname)
                with open(s_path, "w", encoding="utf-8") as sf:
                    sf.write(code)
                os.chmod(s_path, 0o755)

        if spec.references:
            refs_dir = os.path.join(target_dir, "references")
            os.makedirs(refs_dir, exist_ok=True)
            for fname, r_text in spec.references.items():
                r_path = os.path.join(refs_dir, fname)
                with open(r_path, "w", encoding="utf-8") as rf:
                    rf.write(r_text)

    def forge(
        self,
        spec: SkillSpec,
        overwrite: bool = False,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Forge and compile skill package to disk and register in memory."""
        name = self.normalize_skill_name(spec.name)
        target_dir = os.path.join(self.skills_dir, name)
        skill_file = os.path.join(target_dir, "SKILL.md")

        if os.path.exists(target_dir) and not overwrite:
            return {
                "success": False,
                "skill_name": name,
                "path": target_dir,
                "error": f"Skill '{name}' already exists at {target_dir}.",
            }

        md_content = self.compile_skill_markdown(spec)
        if dry_run:
            return {
                "success": True,
                "dry_run": True,
                "skill_name": name,
                "path": target_dir,
                "skill_file": skill_file,
                "scripts": list(spec.scripts.keys()),
            }

        os.makedirs(target_dir, exist_ok=True)
        with open(skill_file, "w", encoding="utf-8") as f:
            f.write(md_content)

        self._write_companion_files(target_dir, spec)
        self.register_catalog(name, target_dir, spec.description)
        val_report = self.validate(target_dir)

        return {
            "success": True,
            "skill_name": name,
            "path": target_dir,
            "skill_file": skill_file,
            "scripts_written": list(spec.scripts.keys()),
            "references_written": list(spec.references.keys()),
            "validation": val_report.to_dict(),
        }

    def register_catalog(self, skill_name: str, skill_path: str, description: str) -> bool:
        """Register forged skill metadata in AgentMemory."""
        if not self.memory:
            return False
        try:
            val = {
                "name": skill_name,
                "path": skill_path,
                "description": description,
                "forged_at": time.time(),
                "status": "active",
            }
            self.memory.set(f"skill:{skill_name}", val, namespace="skills")
            self.memory.log_episodic("SKILL_FORGE", f"Forged skill '{skill_name}' at {skill_path}", status="success")
            return True
        except Exception:
            return False

    def _resolve_target_dir(self, skill_target: str) -> Optional[Tuple[str, str, str]]:
        """Resolve skill directory and file paths."""
        path = os.path.abspath(os.path.expanduser(skill_target))
        if not os.path.exists(path):
            alt_path = os.path.join(self.skills_dir, skill_target)
            if os.path.exists(alt_path):
                path = alt_path
            else:
                return None

        if os.path.isdir(path):
            return path, os.path.join(path, "SKILL.md"), os.path.basename(path)
        return os.path.dirname(path), path, os.path.basename(os.path.dirname(path))

    def _validate_frontmatter(self, content: str) -> Tuple[bool, List[str], List[str], int]:
        """Validate YAML frontmatter delimiter and required fields."""
        errors: List[str] = []
        warnings: List[str] = []
        fm_match = re.match(r"^---\s*\n(.*?)\n---\s*\n", content, re.DOTALL)
        if not fm_match:
            errors.append("SKILL.md must start with YAML frontmatter delimited by '---'")
            return False, errors, warnings, 0

        fm_text = fm_match.group(1)
        name_val = self._extract_frontmatter_field(fm_text, "name")
        desc_val = self._extract_frontmatter_field(fm_text, "description")

        if not name_val:
            errors.append("Frontmatter missing required field: 'name'")
        elif not re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", name_val):
            warnings.append(f"Skill name '{name_val}' should be kebab-case.")

        if not desc_val:
            errors.append("Frontmatter missing required field: 'description'")
        elif len(desc_val) < 10:
            warnings.append("Description is very short (<10 chars).")

        return True, errors, warnings, fm_match.end()

    def _validate_scripts(self, skill_dir: str) -> Tuple[int, List[str]]:
        """Validate scripts inside skill scripts/ folder."""
        scripts_dir = os.path.join(skill_dir, "scripts")
        errors: List[str] = []
        script_count = 0
        if not os.path.isdir(scripts_dir):
            return 0, errors

        for item in os.listdir(scripts_dir):
            s_file = os.path.join(scripts_dir, item)
            if os.path.isfile(s_file):
                script_count += 1
                if item.endswith(".py"):
                    py_err = self._check_python_syntax(s_file)
                    if py_err:
                        errors.append(f"Python syntax error in script '{item}': {py_err}")

        return script_count, errors

    def validate(self, skill_target: str) -> ValidationReport:
        """Lint and validate a skill directory or SKILL.md file."""
        resolved = self._resolve_target_dir(skill_target)
        if not resolved:
            return ValidationReport(valid=False, skill_name=skill_target, skill_path=skill_target, errors=[f"Target path does not exist: {skill_target}"])

        skill_dir, skill_md, skill_name = resolved
        if not os.path.isfile(skill_md):
            return ValidationReport(valid=False, skill_name=skill_name, skill_path=skill_dir, errors=[f"Missing SKILL.md in {skill_dir}"])

        with open(skill_md, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()

        has_fm, fm_errors, fm_warnings, _ = self._validate_frontmatter(content)
        script_count, script_errors = self._validate_scripts(skill_dir)

        all_errors = fm_errors + script_errors
        return ValidationReport(
            valid=len(all_errors) == 0,
            skill_name=skill_name,
            skill_path=skill_dir,
            errors=all_errors,
            warnings=fm_warnings,
            has_frontmatter=has_fm,
            has_scripts=script_count > 0,
            script_count=script_count,
        )

    def _extract_frontmatter_field(self, fm_text: str, field_name: str) -> Optional[str]:
        """Extract a single key from simple YAML frontmatter string."""
        pattern = rf"^{field_name}:\s*(?:>|\|)?\s*\n?(.*?)(?=^[a-zA-Z0-9_-]+:|\Z)"
        match = re.search(pattern, fm_text, re.MULTILINE | re.DOTALL)
        if match:
            val = match.group(1).strip()
            return val.replace("\n", " ") if val else None
        return None

    def _check_python_syntax(self, py_path: str) -> Optional[str]:
        """Verify Python code syntax via AST parse."""
        try:
            with open(py_path, "r", encoding="utf-8") as f:
                code = f.read()
            ast.parse(code, filename=py_path)
            return None
        except SyntaxError as e:
            return f"Line {e.lineno}: {e.msg}"
        except Exception as e:
            return str(e)

    def list_skills(self) -> List[Dict[str, Any]]:
        """List all skills in custom and builtin skill directories."""
        found: Dict[str, Dict[str, Any]] = {}
        for base_dir, source in [(self.skills_dir, "custom"), (BUILTIN_SKILLS_DIR, "builtin")]:
            if not os.path.exists(base_dir):
                continue
            for item in sorted(os.listdir(base_dir)):
                full_path = os.path.join(base_dir, item)
                if os.path.isdir(full_path) and os.path.isfile(os.path.join(full_path, "SKILL.md")):
                    val_rep = self.validate(full_path)
                    found[item] = {
                        "name": item,
                        "path": full_path,
                        "source": source,
                        "valid": val_rep.valid,
                        "script_count": val_rep.script_count,
                    }
        return list(found.values())

    def _export_tar(self, target_dir: str, name: str, out_dir: str) -> Dict[str, Any]:
        """Export skill directory as tar.gz archive."""
        tar_path = os.path.join(out_dir, f"{name}.tar.gz")
        with tarfile.open(tar_path, "w:gz") as tar:
            tar.add(target_dir, arcname=name)
        return {"success": True, "format": "tar.gz", "path": tar_path, "bytes": os.path.getsize(tar_path)}

    def _export_bundle(self, target_dir: str, name: str, out_dir: str) -> Dict[str, Any]:
        """Export skill package as JSON bundle."""
        skill_md = os.path.join(target_dir, "SKILL.md")
        with open(skill_md, "r", encoding="utf-8", errors="ignore") as f:
            md_text = f.read()

        scripts: Dict[str, str] = {}
        s_dir = os.path.join(target_dir, "scripts")
        if os.path.isdir(s_dir):
            for s_item in os.listdir(s_dir):
                sf = os.path.join(s_dir, s_item)
                if os.path.isfile(sf):
                    with open(sf, "r", encoding="utf-8", errors="ignore") as sf_obj:
                        scripts[s_item] = sf_obj.read()

        bundle = {"name": name, "skill_md": md_text, "scripts": scripts, "exported_at": time.time()}
        json_path = os.path.join(out_dir, f"{name}_bundle.json")
        with open(json_path, "w", encoding="utf-8") as jf:
            json.dump(bundle, jf, indent=2)
        return {"success": True, "format": "json_bundle", "path": json_path, "bytes": os.path.getsize(json_path)}

    def export_skill(
        self,
        skill_name: str,
        export_format: str = "bundle",
        output_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Export skill package as JSON bundle or tar.gz archive."""
        name = self.normalize_skill_name(skill_name)
        target_dir = os.path.join(self.skills_dir, name)
        if not os.path.exists(target_dir):
            target_dir = os.path.join(BUILTIN_SKILLS_DIR, name)

        if not os.path.exists(target_dir):
            return {"success": False, "error": f"Skill '{name}' not found."}

        out_dir = output_dir or tempfile.gettempdir()
        os.makedirs(out_dir, exist_ok=True)

        if export_format == "tar":
            return self._export_tar(target_dir, name, out_dir)
        return self._export_bundle(target_dir, name, out_dir)


def format_skills_list_markdown(skills: List[Dict[str, Any]]) -> str:
    """Format skill list as Markdown table."""
    lines = [
        "### 🛠️ Antigravity Skills Catalog",
        "| Skill Name | Type | Status | Scripts | Path |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for s in skills:
        status = "✅ Valid" if s.get("valid") else "⚠️ Issues"
        lines.append(f"| `{s['name']}` | `{s.get('source', 'custom')}` | {status} | `{s.get('script_count', 0)}` | `{s['path']}` |")
    return "\n".join(lines)


def format_validation_markdown(val: ValidationReport) -> str:
    """Format validation report as Markdown."""
    status = "✅ Valid" if val.valid else "❌ Invalid"
    lines = [
        f"### 🔍 Skill Validation Report: `{val.skill_name}` ({status})",
        f"- **Path**: `{val.skill_path}`",
        f"- **Frontmatter**: {'✅ Present' if val.has_frontmatter else '❌ Missing'}",
        f"- **Scripts**: {val.script_count} companion scripts",
    ]
    if val.errors:
        lines.append("\n**Errors:**")
        for err in val.errors:
            lines.append(f"- ❌ {err}")
    return "\n".join(lines)


def _cli_forge(forge_engine: SkillForge, args: argparse.Namespace) -> int:
    """CLI forge action executor."""
    spec = SkillSpec(
        name=args.name,
        description=args.description,
        title=args.title,
        overview=args.overview or "",
        commands=args.commands or "",
        workflow=args.workflow or "",
        troubleshooting=args.troubleshooting or "",
    )
    res = forge_engine.forge(spec, overwrite=args.overwrite, dry_run=args.dry_run)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        status = "✅" if res.get("success") else "❌"
        print(f"{status} Skill Forge [{args.name}]: {res.get('path') or res.get('error')}")
    return 0 if res.get("success") else 1


def _cli_validate(forge_engine: SkillForge, args: argparse.Namespace) -> int:
    """CLI validate action executor."""
    report = forge_engine.validate(args.target)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(format_validation_markdown(report))
    return 0 if report.valid else 1


def main() -> int:
    """CLI entrypoint for skill-forge."""
    parser = argparse.ArgumentParser(description="Autonomous Antigravity Skill Compiler & Validator.")
    subparsers = parser.add_subparsers(dest="command", help="Skill Forge Command")

    # forge
    forge_parser = subparsers.add_parser("forge", help="Compile new skill package")
    forge_parser.add_argument("name", help="Skill name (kebab-case)")
    forge_parser.add_argument("--description", "-d", required=True, help="Skill description for AI routing")
    forge_parser.add_argument("--title", "-t", help="Display title")
    forge_parser.add_argument("--overview", help="Overview section markdown")
    forge_parser.add_argument("--commands", help="Quick reference commands block")
    forge_parser.add_argument("--workflow", help="Workflow section markdown")
    forge_parser.add_argument("--troubleshooting", help="Troubleshooting section markdown")
    forge_parser.add_argument("--spec", help="Path to JSON/YAML spec file")
    forge_parser.add_argument("--overwrite", action="store_true", help="Overwrite existing skill")
    forge_parser.add_argument("--dry-run", action="store_true", help="Simulate without writing files")
    forge_parser.add_argument("--skills-dir", default=DEFAULT_SKILLS_DIR, help="Base skills directory")
    forge_parser.add_argument("--json", action="store_true", help="Output JSON")

    # validate
    val_parser = subparsers.add_parser("validate", help="Validate and lint skill")
    val_parser.add_argument("target", help="Skill name or path to SKILL.md")
    val_parser.add_argument("--skills-dir", default=DEFAULT_SKILLS_DIR, help="Base skills directory")
    val_parser.add_argument("--json", action="store_true", help="Output JSON")

    # list
    list_parser = subparsers.add_parser("list", help="List all available skills")
    list_parser.add_argument("--skills-dir", default=DEFAULT_SKILLS_DIR, help="Base skills directory")
    list_parser.add_argument("--json", action="store_true", help="Output JSON")

    # export
    exp_parser = subparsers.add_parser("export", help="Export skill package")
    exp_parser.add_argument("name", help="Skill name to export")
    exp_parser.add_argument("--format", choices=["bundle", "tar"], default="bundle", help="Export format")
    exp_parser.add_argument("--output", "-o", help="Output directory")
    exp_parser.add_argument("--skills-dir", default=DEFAULT_SKILLS_DIR, help="Base skills directory")
    exp_parser.add_argument("--json", action="store_true", help="Output JSON")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        return 1

    forge_engine = SkillForge(skills_dir=getattr(args, "skills_dir", DEFAULT_SKILLS_DIR))
    if args.command == "forge":
        return _cli_forge(forge_engine, args)
    if args.command == "validate":
        return _cli_validate(forge_engine, args)
    if args.command == "list":
        skills = forge_engine.list_skills()
        print(json.dumps(skills, indent=2) if args.json else format_skills_list_markdown(skills))
        return 0
    if args.command == "export":
        res = forge_engine.export_skill(args.name, export_format=args.format, output_dir=args.output)
        print(json.dumps(res, indent=2) if args.json else f"{'✅' if res.get('success') else '❌'} Exported: {res.get('path') or res.get('error')}")
        return 0 if res.get("success") else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
