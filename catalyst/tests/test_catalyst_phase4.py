#!/usr/bin/env python3
"""
test_catalyst_phase4.py - Comprehensive Unit Tests & Empirical Verification for Project Catalyst Phase 4.
Tests:
- code_impact.py (The Radar - Reverse Call Graph & Impact Analyzer)
- test_scaffold.py (The Auto-Tester - Automated Test Scaffold Generator)
- code_health.py (The Clean Code Lens - Cyclomatic Complexity & Refactor Advisor)
- task_graph.py (The Mission HUD - Task State Machine & Milestone Tracker)
- catalyst_mcp_server.py (Phase 4 MCP Tool Handlers)
"""

import ast
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

# Ensure catalyst directory and parent directory are in path
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
CATALYST_DIR = os.path.dirname(CURRENT_DIR)
PARENT_DIR = os.path.dirname(CATALYST_DIR)
for p in (PARENT_DIR, CATALYST_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from catalyst.code_impact import (
    CodeImpactAnalyzer,
    CallerReference,
    SymbolImpact,
    FileImpactResult,
    format_callers_markdown,
    format_impact_markdown,
)
from catalyst.test_scaffold import (
    TestScaffoldGenerator,
    generate_scaffold,
    ASTSignatureExtractor,
)
from catalyst.code_health import (
    CodeHealthChecker,
    ComplexityVisitor,
    FunctionHealth,
    FileHealthReport,
    format_health_report,
)
from catalyst.task_graph import (
    TaskGraph,
    TaskGraphError,
    DependencyCycleError,
    DependencyUnmetError,
)
from catalyst.catalyst_mcp_server import (
    CatalystMCPServer,
    sync_mcp_schemas,
)


class TestCodeImpact(unittest.TestCase):
    """Unit tests for code_impact.py."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="test_impact_")
        
        # Create module_a.py
        self.mod_a = os.path.join(self.temp_dir, "module_a.py")
        with open(self.mod_a, "w", encoding="utf-8") as f:
            f.write("""
def calculate_tax(amount: float, rate: float = 0.07) -> float:
    \"\"\"Calculates tax amount.\"\"\"
    return amount * rate

class InvoiceService:
    def create_invoice(self, total: float):
        tax = calculate_tax(total)
        return {"total": total, "tax": tax}
""")

        # Create module_b.py
        self.mod_b = os.path.join(self.temp_dir, "module_b.py")
        with open(self.mod_b, "w", encoding="utf-8") as f:
            f.write("""
from module_a import calculate_tax, InvoiceService

def process_checkout(cart_total: float):
    tax_val = calculate_tax(cart_total)
    service = InvoiceService()
    return service.create_invoice(cart_total)
""")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_find_callers(self):
        analyzer = CodeImpactAnalyzer(root_dir=self.temp_dir)
        res = analyzer.find_callers("calculate_tax")
        
        self.assertEqual(res["symbol"], "calculate_tax")
        self.assertIn("module_a.py", res["defined_in"])
        self.assertGreaterEqual(len(res["callers"]), 1)
        self.assertGreaterEqual(len(res["imported_by"]), 1)
        self.assertIn(self.mod_b, res["affected_files"])

    def test_analyze_file_impact(self):
        analyzer = CodeImpactAnalyzer(root_dir=self.temp_dir)
        res = analyzer.analyze_file_impact(self.mod_a)

        self.assertEqual(res["target_file"], self.mod_a)
        self.assertIn("calculate_tax", res["defined_symbols"])
        self.assertIn("InvoiceService", res["defined_symbols"])
        self.assertIn(self.mod_b, res["affected_files"])
        self.assertGreaterEqual(res["total_external_callers"], 1)

    def test_format_markdown_reports(self):
        analyzer = CodeImpactAnalyzer(root_dir=self.temp_dir)
        callers_res = analyzer.find_callers("calculate_tax")
        md_callers = format_callers_markdown(callers_res)
        self.assertIn("### 📡 Code Impact Radar: `calculate_tax`", md_callers)
        self.assertIn("Blast Radius", md_callers)

        impact_res = analyzer.analyze_file_impact(self.mod_a)
        md_impact = format_impact_markdown(impact_res)
        self.assertIn("### 💥 File Impact Blast Radius", md_impact)
        self.assertIn("Impacted Dependent Files", md_impact)


class TestTestScaffold(unittest.TestCase):
    """Unit tests for test_scaffold.py."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="test_scaffold_")
        self.sample_py = os.path.join(self.temp_dir, "sample_service.py")
        with open(self.sample_py, "w", encoding="utf-8") as f:
            f.write("""
def add_numbers(a: int, b: int = 5) -> int:
    \"\"\"Adds two numbers.\"\"\"
    return a + b

def parse_config(raw_text: str, is_strict: bool = False) -> dict:
    return {"text": raw_text, "strict": is_strict}

class UserManager:
    def __init__(self, db_path: str = ":memory:"):
        self.db_path = db_path

    def register_user(self, username: str, age: int) -> bool:
        if age < 0:
            raise ValueError("Invalid age")
        return True
""")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_signature_extraction(self):
        with open(self.sample_py, "r") as f:
            code = f.read()
        extractor = ASTSignatureExtractor(code)
        tree = ast.parse(code)
        extractor.visit(tree)

        self.assertEqual(len(extractor.functions), 2)
        self.assertEqual(len(extractor.classes), 1)

        func_names = [f.name for f in extractor.functions]
        self.assertIn("add_numbers", func_names)
        self.assertIn("parse_config", func_names)

        cls = extractor.classes[0]
        self.assertEqual(cls.name, "UserManager")
        self.assertIsNotNone(cls.init_method)
        self.assertEqual(len(cls.methods), 2)

    def test_generate_unittest_syntax(self):
        gen = TestScaffoldGenerator(self.sample_py)
        test_code = gen.generate_unittest()

        # Must parse as valid Python syntax
        tree = ast.parse(test_code)
        self.assertIsNotNone(tree)
        self.assertIn("TestSampleServiceFunctions", test_code)
        self.assertIn("TestUserManager", test_code)
        self.assertIn("test_add_numbers_happy_path", test_code)
        self.assertIn("test_method_register_user_happy_path", test_code)

    def test_generate_pytest_syntax(self):
        gen = TestScaffoldGenerator(self.sample_py)
        test_code = gen.generate_pytest()

        tree = ast.parse(test_code)
        self.assertIsNotNone(tree)
        self.assertIn("test_add_numbers_happy_path", test_code)
        self.assertIn("usermanager_instance", test_code)

    def test_generate_scaffold_to_file(self):
        out_path = os.path.join(self.temp_dir, "test_sample_out.py")
        code = generate_scaffold(self.sample_py, output_path=out_path)
        self.assertTrue(os.path.isfile(out_path))
        with open(out_path, "r") as f:
            saved_content = f.read()
        self.assertEqual(code, saved_content)


class TestCodeHealth(unittest.TestCase):
    """Unit tests for code_health.py."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="test_health_")
        self.sample_py = os.path.join(self.temp_dir, "health_sample.py")
        with open(self.sample_py, "w", encoding="utf-8") as f:
            f.write("""
def simple_func(x: int) -> int:
    \"\"\"A clean simple function.\"\"\"
    return x * 2

def complex_func(a: int, b: int, c: int, d: int, e: int, f: int):
    # Highly complex function with nested branches
    if a > 0:
        if b > 0:
            for i in range(c):
                while d > 0:
                    try:
                        if e or f:
                            return 1
                    except Exception:
                        pass
    return 0
""")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_complexity_calculation(self):
        checker = CodeHealthChecker(max_complexity=5)
        report = checker.check_file(self.sample_py, max_complexity=5)

        self.assertEqual(report.total_functions, 2)
        funcs = {f.name: f for f in report.functions}

        # simple_func should have CC = 1
        self.assertEqual(funcs["simple_func"].complexity, 1)
        self.assertTrue(funcs["simple_func"].has_docstring)
        self.assertIn("A", funcs["simple_func"].grade)

        # complex_func should have high CC and recommendations
        self.assertGreater(funcs["complex_func"].complexity, 5)
        self.assertGreaterEqual(funcs["complex_func"].nesting_depth, 4)
        self.assertGreater(len(funcs["complex_func"].recommendations), 0)

    def test_check_directory(self):
        checker = CodeHealthChecker(max_complexity=10)
        dir_res = checker.check_directory(self.temp_dir)

        self.assertEqual(dir_res["total_files"], 1)
        self.assertEqual(dir_res["total_functions"], 2)
        self.assertIn("files", dir_res)

    def test_format_health_report(self):
        checker = CodeHealthChecker(max_complexity=10)
        report = checker.check_file(self.sample_py)
        md = format_health_report(report.to_dict())

        self.assertIn("### 🩺 Code Health & Complexity Lens", md)
        self.assertIn("simple_func", md)
        self.assertIn("complex_func", md)


class TestTaskGraph(unittest.TestCase):
    """Unit tests for task_graph.py."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="test_taskgraph_")
        self.db_path = os.path.join(self.temp_dir, "test_tasks.db")
        self.tg = TaskGraph(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_create_and_list_tasks(self):
        self.tg.create_project("proj1", description="Test Project")
        t1 = self.tg.add_task("task-1", title="Task One", project="proj1", status="pending")
        t2 = self.tg.add_task("task-2", title="Task Two", project="proj1", depends_on=["task-1"])

        tasks = self.tg.list_tasks(project="proj1")
        self.assertEqual(len(tasks), 2)
        self.assertEqual(tasks[0]["id"], "task-1")
        self.assertEqual(tasks[1]["dependencies"], ["task-1"])

    def test_dependency_enforcement(self):
        self.tg.add_task("t1", "Base Task", project="p_dep", status="pending")
        self.tg.add_task("t2", "Dependent Task", project="p_dep", depends_on=["t1"], status="pending")

        # Trying to mark t2 as done while t1 is pending should fail
        with self.assertRaises(DependencyUnmetError):
            self.tg.update_task("t2", status="done", project="p_dep")

        # Now mark t1 as done -> updating t2 should succeed
        self.tg.update_task("t1", status="done", project="p_dep")
        updated_t2 = self.tg.update_task("t2", status="done", project="p_dep")
        self.assertEqual(updated_t2["status"], "done")

    def test_cycle_detection(self):
        self.tg.add_task("node1", "Node 1", project="cycle_test")
        self.tg.add_task("node2", "Node 2", project="cycle_test", depends_on=["node1"])

        # Creating circular dependency node1 -> node2 -> node1 must raise DependencyCycleError
        with self.assertRaises(DependencyCycleError):
            self.tg.update_task("node1", depends_on=["node2"], project="cycle_test")

    def test_mission_hud_generation(self):
        self.tg.add_task("h1", "Step 1", project="hud_proj", status="done")
        self.tg.add_task("h2", "Step 2", project="hud_proj", depends_on=["h1"], status="in_progress")

        hud = self.tg.get_hud(project="hud_proj")
        self.assertIn("MISSION HUD: HUD_PROJ", hud)
        self.assertIn("50.0%", hud)
        self.assertIn("Step 1", hud)
        self.assertIn("Step 2", hud)


class TestCatalystMCPPhase4Handlers(unittest.TestCase):
    """Unit tests for Phase 4 MCP tool handlers."""

    def setUp(self):
        self.server = CatalystMCPServer()
        self.temp_dir = tempfile.mkdtemp(prefix="test_mcp_phase4_")
        self.test_py = os.path.join(self.temp_dir, "mcp_test_mod.py")
        with open(self.test_py, "w", encoding="utf-8") as f:
            f.write("""
def calculate_sum(a: int, b: int) -> int:
    \"\"\"Sums two integers.\"\"\"
    return a + b

class MathEngine:
    def multiply(self, x: int, y: int) -> int:
        return x * y
""")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_all_17_tools_registered(self):
        self.assertGreaterEqual(len(self.server.tools), 17)
        expected_tools = [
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
        ]
        for t in expected_tools:
            self.assertIn(t, self.server.tools)
        self.assertNotIn("catalyst_pro_architect", self.server.tools)

    def test_handle_code_impact(self):
        resp = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 101,
            "method": "tools/call",
            "params": {
                "name": "catalyst_code_impact",
                "arguments": {
                    "command": "find-callers",
                    "symbol": "calculate_sum",
                    "root_dir": self.temp_dir,
                },
            },
        })
        self.assertFalse(resp["result"]["isError"])
        content = resp["result"]["content"][0]["text"]
        self.assertIn("calculate_sum", content)

    def test_handle_test_scaffold(self):
        resp = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 102,
            "method": "tools/call",
            "params": {
                "name": "catalyst_test_scaffold",
                "arguments": {
                    "file_path": self.test_py,
                    "framework": "unittest",
                },
            },
        })
        self.assertFalse(resp["result"]["isError"])
        code = resp["result"]["content"][0]["text"]
        self.assertIn("TestMcpTestModFunctions", code)
        self.assertIn("TestMathEngine", code)

    def test_handle_code_health(self):
        resp = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 103,
            "method": "tools/call",
            "params": {
                "name": "catalyst_code_health",
                "arguments": {
                    "target": self.test_py,
                    "max_complexity": 10,
                },
            },
        })
        self.assertFalse(resp["result"]["isError"])
        content = resp["result"]["content"][0]["text"]
        self.assertIn("Code Health", content)
        self.assertIn("calculate_sum", content)

    def test_handle_task_graph(self):
        # 1. Add task via MCP
        resp_add = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 104,
            "method": "tools/call",
            "params": {
                "name": "catalyst_task_graph",
                "arguments": {
                    "action": "add_task",
                    "project": "mcp_p",
                    "task_id": "mcp-t1",
                    "title": "MCP Task 1",
                    "status": "pending",
                },
            },
        })
        self.assertFalse(resp_add["result"]["isError"])

        # 2. Get HUD via MCP
        resp_hud = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 105,
            "method": "tools/call",
            "params": {
                "name": "catalyst_task_graph",
                "arguments": {
                    "action": "get_hud",
                    "project": "mcp_p",
                },
            },
        })
        self.assertFalse(resp_hud["result"]["isError"])
        hud_text = resp_hud["result"]["content"][0]["text"]
        self.assertIn("MISSION HUD: MCP_P", hud_text)
        self.assertIn("mcp-t1", hud_text)


if __name__ == "__main__":
    unittest.main()
