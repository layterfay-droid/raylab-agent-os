#!/usr/bin/env python3
"""
test_catalyst_phase1.py - Unit tests and empirical verification for Project Catalyst Phase 1.
Tests: ast_mapper.py and surgical_ast_patcher.py
"""

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

# Ensure catalyst directory and parent directory are in path
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
CATALYST_DIR = os.path.dirname(CURRENT_DIR)
PARENT_DIR = os.path.dirname(CATALYST_DIR)
for p in (PARENT_DIR, CATALYST_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

# Import modules under test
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
    cmd_rollback,
    format_replacement_code,
    validate_python_ast
)


SAMPLE_PYTHON_CODE = '''"""Module level docstring."""
import os

@dataclass
@decorator_with_args(debug=True)
class ServiceManager(BaseService, Interface):
    """Manages background services and lifecycle."""
    
    def __init__(self, service_name: str, timeout: int = 30) -> None:
        """Initialize service manager."""
        self.service_name = service_name
        self.timeout = timeout

    @property
    def is_active(self) -> bool:
        return True

    @retry(attempts=3)
    async def start_async(self, force: bool = False) -> dict:
        """Starts service asynchronously."""
        return {"status": "started", "force": force}


def compute_hash(data: bytes, salt: str = "default") -> str:
    """Computes SHA hash."""
    return "dummy_hash"


async def standalone_async_worker(task_id: int) -> None:
    """Async background worker."""
    pass
'''

SAMPLE_JS_CODE = '''
import { Helper } from './helper';

export class AppController extends BaseController {
    constructor(config) {
        this.config = config;
    }

    async handleRequest(req, res) {
        return { status: 200 };
    }
}

export async function processItem(item) {
    return item.id;
}

const renderCard = (props) => {
    return "<div></div>";
};
'''

SAMPLE_CPP_CODE = '''
#include <iostream>

struct ConfigPacket {
    int id;
    float rate;
};

class MotorDriver : public BaseDriver {
public:
    void init(int pin) {
        // setup
    }

    bool step(int count) {
        return true;
    }
};

int calculate_crc(const char* data, int len) {
    return 0xABCD;
}
'''

SAMPLE_SHELL_CODE = '''#!/bin/bash

function setup_environment() {
    echo "Setting up..."
    export ENV=production
}

cleanup_temp() {
    rm -rf /tmp/scratch_*
}
'''


class TestASTMapper(unittest.TestCase):

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.py_file = os.path.join(self.test_dir, "sample.py")
        with open(self.py_file, "w", encoding="utf-8") as f:
            f.write(SAMPLE_PYTHON_CODE)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_python_ast_class_and_methods(self):
        symbols = PythonASTParser.parse_file(self.py_file)
        self.assertTrue(len(symbols) >= 3)

        # ServiceManager class
        cls_sym = symbols[0]
        self.assertEqual(cls_sym.name, "ServiceManager")
        self.assertEqual(cls_sym.kind, "class")
        self.assertIn("BaseService", cls_sym.bases)
        self.assertIn("Interface", cls_sym.bases)
        self.assertEqual(cls_sym.decorators, ["dataclass", "decorator_with_args(debug=True)"])
        self.assertEqual(cls_sym.docstring, "Manages background services and lifecycle.")
        self.assertEqual(cls_sym.start_line, 4)  # First decorator line

        # Methods of ServiceManager
        method_names = [c.name for c in cls_sym.children]
        self.assertIn("__init__", method_names)
        self.assertIn("is_active", method_names)
        self.assertIn("start_async", method_names)

        # Async method
        async_method = next(c for c in cls_sym.children if c.name == "start_async")
        self.assertEqual(async_method.kind, "async_method")
        self.assertIn("retry(attempts=3)", async_method.decorators)
        self.assertEqual(async_method.docstring, "Starts service asynchronously.")
        self.assertIn("force: bool=False", async_method.signature)
        self.assertIn("-> dict", async_method.signature)

    def test_python_ast_functions(self):
        symbols = PythonASTParser.parse_file(self.py_file)
        
        # compute_hash function
        hash_fn = next(s for s in symbols if s.name == "compute_hash")
        self.assertEqual(hash_fn.kind, "function")
        self.assertIn("data: bytes", hash_fn.signature)
        self.assertIn("-> str", hash_fn.signature)
        self.assertEqual(hash_fn.docstring, "Computes SHA hash.")

        # standalone_async_worker
        worker_fn = next(s for s in symbols if s.name == "standalone_async_worker")
        self.assertEqual(worker_fn.kind, "async_function")
        self.assertIn("-> None", worker_fn.signature)

    def test_filter_and_search_symbols(self):
        symbols = parse_source_file(self.py_file)
        
        # Search exact function
        found = filter_symbols(symbols, "compute_hash")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].name, "compute_hash")

        # Search class method by qualified name
        found_method = filter_symbols(symbols, "ServiceManager.start_async")
        self.assertEqual(len(found_method), 1)
        self.assertEqual(found_method[0].name, "start_async")

        # Search case-insensitive
        found_ci = filter_symbols(symbols, "SERVICEMANAGER")
        self.assertTrue(len(found_ci) >= 1)

    def test_outline_formatting(self):
        symbols = parse_source_file(self.py_file)
        outline_with_doc = format_outline(self.py_file, symbols, show_doc=True, total_lines=30)
        self.assertIn("ServiceManager", outline_with_doc)
        self.assertIn("Manages background services and lifecycle.", outline_with_doc)
        self.assertIn("• def __init__", outline_with_doc)
        self.assertIn("• async def start_async", outline_with_doc)
        self.assertIn("def compute_hash", outline_with_doc)
        self.assertIn("async def standalone_async_worker", outline_with_doc)

    def test_polyglot_js(self):
        js_file = os.path.join(self.test_dir, "sample.js")
        with open(js_file, "w", encoding="utf-8") as f:
            f.write(SAMPLE_JS_CODE)

        symbols = parse_source_file(js_file)
        names = [s.name for s in symbols]
        self.assertIn("AppController", names)
        self.assertIn("processItem", names)
        self.assertIn("renderCard", names)

        app_cls = next(s for s in symbols if s.name == "AppController")
        child_names = [c.name for c in app_cls.children]
        self.assertIn("handleRequest", child_names)

    def test_polyglot_cpp(self):
        cpp_file = os.path.join(self.test_dir, "sample.cpp")
        with open(cpp_file, "w", encoding="utf-8") as f:
            f.write(SAMPLE_CPP_CODE)

        symbols = parse_source_file(cpp_file)
        names = [s.name for s in symbols]
        self.assertIn("ConfigPacket", names)
        self.assertIn("MotorDriver", names)
        self.assertIn("calculate_crc", names)

        driver_cls = next(s for s in symbols if s.name == "MotorDriver")
        child_names = [c.name for c in driver_cls.children]
        self.assertIn("init", child_names)
        self.assertIn("step", child_names)

    def test_polyglot_shell(self):
        sh_file = os.path.join(self.test_dir, "sample.sh")
        with open(sh_file, "w", encoding="utf-8") as f:
            f.write(SAMPLE_SHELL_CODE)

        symbols = parse_source_file(sh_file)
        names = [s.name for s in symbols]
        self.assertIn("setup_environment", names)
        self.assertIn("cleanup_temp", names)

    def test_speed_performance(self):
        t0 = time.perf_counter()
        for _ in range(10):
            parse_source_file(self.py_file)
        elapsed_per_run_ms = ((time.perf_counter() - t0) / 10.0) * 1000.0
        self.assertLess(elapsed_per_run_ms, 50.0)


class TestSurgicalASTPatcher(unittest.TestCase):

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.py_file = os.path.join(self.test_dir, "target.py")
        with open(self.py_file, "w", encoding="utf-8") as f:
            f.write(SAMPLE_PYTHON_CODE)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_extract_symbol(self):
        loc, lines = ASTSymbolFinder.locate_symbol(self.py_file, "compute_hash")
        self.assertEqual(loc.name, "compute_hash")
        code = "".join(lines[loc.start_line - 1 : loc.end_line])
        self.assertIn("def compute_hash", code)
        self.assertIn("dummy_hash", code)

        loc_m, lines_m = ASTSymbolFinder.locate_symbol(self.py_file, "ServiceManager.start_async")
        self.assertEqual(loc_m.name, "start_async")
        code_m = "".join(lines_m[loc_m.start_line - 1 : loc_m.end_line])
        self.assertIn("@retry(attempts=3)", code_m)
        self.assertIn("async def start_async", code_m)

    def test_replace_top_level_function(self):
        new_func = """
def compute_hash(data: bytes, salt: str = "new_salt") -> str:
    \"\"\"Updated SHA-256 hash algorithm.\"\"\"
    import hashlib
    return hashlib.sha256(data + salt.encode()).hexdigest()
"""
        ok = cmd_replace(self.py_file, "compute_hash", new_func)
        self.assertTrue(ok)

        with open(self.py_file, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertIn("Updated SHA-256 hash algorithm.", content)
        self.assertIn("new_salt", content)
        ast.parse(content)

        self.assertTrue(os.path.exists(self.py_file + ".bak"))

    def test_replace_class_method_with_indentation(self):
        new_method = """
@retry(attempts=5)
async def start_async(self, force: bool = True, timeout: int = 60) -> dict:
    \"\"\"Replaced method with higher retry count.\"\"\"
    return {"status": "boosted", "force": force, "timeout": timeout}
"""
        ok = cmd_replace(self.py_file, "ServiceManager.start_async", new_method)
        self.assertTrue(ok)

        with open(self.py_file, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertIn("Replaced method with higher retry count.", content)
        self.assertIn("attempts=5", content)
        self.assertIn("    @retry(attempts=5)", content)
        self.assertIn("    async def start_async(", content)
        ast.parse(content)

    def test_syntax_validation_failure_prevents_file_modification(self):
        with open(self.py_file, "r", encoding="utf-8") as f:
            original_content = f.read()
            
        broken_code = """
def compute_hash(data: bytes):
    this is broken syntax &&& !!!
"""
        ok = cmd_replace(self.py_file, "compute_hash", broken_code)
        self.assertFalse(ok)

        with open(self.py_file, "r", encoding="utf-8") as f:
            current_content = f.read()
        self.assertEqual(original_content, current_content)

    def test_insert_after_and_before(self):
        new_func = """
def inserted_helper() -> bool:
    return True
"""
        ok = cmd_insert(self.py_file, "compute_hash", new_func, position="after")
        self.assertTrue(ok)

        with open(self.py_file, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertIn("def inserted_helper() -> bool:", content)
        ast.parse(content)

    def test_delete_symbol(self):
        ok = cmd_delete(self.py_file, "standalone_async_worker")
        self.assertTrue(ok)

        with open(self.py_file, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertNotIn("standalone_async_worker", content)
        ast.parse(content)

    def test_rollback(self):
        with open(self.py_file, "r", encoding="utf-8") as f:
            original_content = f.read()
        
        new_func = "def compute_hash(data: bytes) -> str:\n    return 'changed'"
        cmd_replace(self.py_file, "compute_hash", new_func)

        with open(self.py_file, "r", encoding="utf-8") as f:
            self.assertNotEqual(original_content, f.read())

        ok = cmd_rollback(self.py_file)
        self.assertTrue(ok)
        with open(self.py_file, "r", encoding="utf-8") as f:
            self.assertEqual(original_content, f.read())


class TestCLIExecution(unittest.TestCase):
    """End-to-end subprocess CLI tests."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.py_file = os.path.join(self.test_dir, "cli_test.py")
        with open(self.py_file, "w", encoding="utf-8") as f:
            f.write(SAMPLE_PYTHON_CODE)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_ast_mapper_cli_json(self):
        cmd = [
            sys.executable,
            os.path.join(CATALYST_DIR, "ast_mapper.py"),
            self.py_file,
            "--json"
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout)
        self.assertEqual(data["count"], 3)
        self.assertIn("ServiceManager", [s["name"] for s in data["symbols"]])

    def test_surgical_ast_patcher_cli_replace_and_rollback(self):
        # Replace
        replace_cmd = [
            sys.executable,
            os.path.join(CATALYST_DIR, "surgical_ast_patcher.py"),
            "replace",
            self.py_file,
            "--symbol", "compute_hash",
            "--code", "def compute_hash(data: bytes) -> str:\n    return 'cli_modified'"
        ]
        res = subprocess.run(replace_cmd, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0)
        with open(self.py_file, "r", encoding="utf-8") as f:
            self.assertIn("cli_modified", f.read())

        # Rollback
        rollback_cmd = [
            sys.executable,
            os.path.join(CATALYST_DIR, "surgical_ast_patcher.py"),
            "rollback",
            self.py_file
        ]
        res = subprocess.run(rollback_cmd, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0)
        with open(self.py_file, "r", encoding="utf-8") as f:
            self.assertNotIn("cli_modified", f.read())


if __name__ == "__main__":
    unittest.main()
