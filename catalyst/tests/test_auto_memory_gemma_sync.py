#!/usr/bin/env python3
"""Comprehensive unit tests for auto_memory_gemma_sync.py."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import auto_memory_gemma_sync as sync
from agent_memory import AgentMemory


class TestAutoMemoryGemmaSync(unittest.TestCase):
    """Unit tests for Auto-Memory Gemma Synchronizer."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_memory.db")
        self.mem = AgentMemory(db_path=self.db_path)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_clean_json_response_direct(self):
        """Test clean JSON response directly formatted."""
        raw = '{"key_values": [{"namespace": "hardware", "key": "test_pin", "value": "GPIO1"}], "episodes": []}'
        res = sync.clean_json_response(raw)
        self.assertIsNotNone(res)
        self.assertEqual(len(res.get("key_values", [])), 1)
        self.assertEqual(res["key_values"][0]["key"], "test_pin")

    def test_clean_json_response_fenced(self):
        """Test clean JSON response wrapped in markdown backticks."""
        raw = '```json\n{"key_values": [], "episodes": [{"namespace": "system", "event": "booted", "details": "ok"}]}\n```'
        res = sync.clean_json_response(raw)
        self.assertIsNotNone(res)
        self.assertEqual(len(res.get("episodes", [])), 1)
        self.assertEqual(res["episodes"][0]["event"], "booted")

    def test_clean_json_response_embedded(self):
        """Test clean JSON response embedded inside text."""
        raw = 'Here is the extracted knowledge:\n{"key_values": [{"namespace": "net", "key": "ip", "value": "192.0.2.50"}], "episodes": []}\nHope this helps!'
        res = sync.clean_json_response(raw)
        self.assertIsNotNone(res)
        self.assertEqual(res["key_values"][0]["value"], "192.0.2.50")

    def test_clean_json_response_invalid(self):
        """Test invalid JSON response returns None."""
        raw = "This is not valid JSON at all."
        res = sync.clean_json_response(raw)
        self.assertIsNone(res)

    def test_fallback_regex_distill(self):
        """Test fallback regex extractor parses canonical cluster IPs without noisy service KV bloat."""
        text = """# System Setup Walkthrough
Configured server at 192.0.2.10 and Ollama at 192.0.2.13.
Installed local-audio-station.service and tested playback.
"""
        res = sync.fallback_regex_distill(text, "test_session_12345")
        self.assertIn("key_values", res)
        self.assertIn("episodes", res)

        keys = {item["key"]: item["value"] for item in res["key_values"]}
        self.assertIn("node_primary_ip", keys)
        self.assertEqual(keys["node_primary_ip"], "192.0.2.10")
        self.assertIn("node_standby_ip", keys)
        self.assertEqual(keys["node_standby_ip"], "192.0.2.13")
        self.assertNotIn("service_local_audio_station", keys)

        self.assertTrue(len(res["episodes"]) > 0)
        self.assertIn("System Setup Walkthrough", res["episodes"][0]["event"])

    def test_ingest_to_memory(self):
        """Test ingesting structured data into AgentMemory."""
        distilled = {
            "key_values": [
                {"namespace": "hardware", "key": "test_pin", "value": "GPIO15"},
                {"namespace": "network", "key": "port_num", "value": 8080}
            ],
            "episodes": [
                {"namespace": "tasks", "event": "Deployed test service", "details": "Unit test run"}
            ]
        }
        k_cnt, ep_cnt = sync.ingest_to_memory(distilled, self.mem, dry_run=False)
        self.assertEqual(k_cnt, 2)
        self.assertEqual(ep_cnt, 1)

        # Verify retrieved values (node-prefixed for hardware/network)
        node_id = self.mem.local_node_id
        val1 = self.mem.get(f"{node_id}_test_pin", namespace="hardware")
        self.assertEqual(val1, "GPIO15")
        val2 = self.mem.get(f"{node_id}_port_num", namespace="network")
        self.assertEqual(val2, 8080)

        episodes = self.mem.recall(namespace="tasks", limit=5)
        self.assertEqual(len(episodes), 1)
        self.assertEqual(episodes[0]["event"], f"[Host: {node_id}] Deployed test service")

    def test_ingest_to_memory_dry_run(self):
        """Test dry run does not persist data to SQLite."""
        distilled = {
            "key_values": [{"namespace": "test", "key": "dry_key", "value": "abc"}],
            "episodes": [{"namespace": "test", "event": "dry_event", "details": "xyz"}]
        }
        k_cnt, ep_cnt = sync.ingest_to_memory(distilled, self.mem, dry_run=True)
        self.assertEqual(k_cnt, 1)
        self.assertEqual(ep_cnt, 1)

        val = self.mem.get("dry_key", namespace="test")
        self.assertIsNone(val)
        eps = self.mem.recall(namespace="test", limit=5)
        self.assertEqual(len(eps), 0)

    def test_get_and_update_last_sync_time(self):
        """Test timestamp persistence in mtime file."""
        mtime_file = os.path.join(self.tmp_dir.name, ".last_synced_mtime")
        now_ts = 1750000000.5

        sync.update_last_sync_time(mtime_file, now_ts)
        retrieved = sync.get_last_sync_time(mtime_file)
        self.assertAlmostEqual(retrieved, now_ts, places=3)

    def test_extract_session_data(self):
        """Test session data extraction from folder structure."""
        sess_dir = os.path.join(self.tmp_dir.name, "session_abc")
        os.makedirs(os.path.join(sess_dir, ".system_generated", "logs"), exist_ok=True)

        with open(os.path.join(sess_dir, "walkthrough.md"), "w") as f:
            f.write("# Task Summary\nAll steps completed successfully.")

        transcript_path = os.path.join(sess_dir, ".system_generated", "logs", "transcript.jsonl")
        with open(transcript_path, "w") as f:
            f.write('{"type": "USER_INPUT", "content": "Please configure network"}\n')
            f.write('{"type": "PLANNER_RESPONSE", "content": "Network configured."}\n')

        data = sync.extract_session_data(sess_dir)
        self.assertTrue(data["has_content"])
        self.assertIn("Task Summary", data["text"])
        self.assertIn("Please configure network", data["text"])
        self.assertIn("Network configured.", data["text"])

    @patch("socket.gethostname")
    def test_resolve_node_id(self, mock_gethostname):
        """Test hostname mapping to canonical cluster node IDs."""
        mock_gethostname.return_value = "node-primary"
        self.assertEqual(sync.resolve_node_id(), "node-primary")

        mock_gethostname.return_value = "node-primary.local"
        self.assertEqual(sync.resolve_node_id(), "node-primary")

        mock_gethostname.return_value = "node-mobile"
        self.assertEqual(sync.resolve_node_id(), "node-mobile")

        mock_gethostname.return_value = "node-mobile.local"
        self.assertEqual(sync.resolve_node_id(), "node-mobile")

        mock_gethostname.return_value = "node-edge"
        self.assertEqual(sync.resolve_node_id(), "node-edge")

        mock_gethostname.return_value = "node-edge.local"
        self.assertEqual(sync.resolve_node_id(), "node-edge")

        mock_gethostname.return_value = "node-standby"
        self.assertEqual(sync.resolve_node_id(), "node-standby")

        mock_gethostname.return_value = "node-standby.local"
        self.assertEqual(sync.resolve_node_id(), "node-standby")

        mock_gethostname.return_value = "Custom-Node_01"
        self.assertEqual(sync.resolve_node_id(), "custom-node_01")

    def test_get_node_mtime_file(self):
        """Test node-specific mtime file path helper and SyncConfig integration."""
        path_tablet = sync.get_node_mtime_file("tablet")
        self.assertTrue(path_tablet.endswith(".last_synced_mtime_tablet"))

        path_server = sync.get_node_mtime_file("node_primary")
        self.assertTrue(path_server.endswith(".last_synced_mtime_node_primary"))

        cfg = sync.SyncConfig(node_id="node_standby")
        self.assertEqual(cfg.node_id, "node_standby")
        self.assertTrue(cfg.mtime_file.endswith(".last_synced_mtime_node_standby"))

    def test_node_attribution_in_distillation_prompt(self):
        """Test distillation prompt includes Host Node, node-prefixed instructions, and details."""
        sess_data = {
            "session_id": "test_sess_12345678",
            "date_str": "2026-09-18 10:00:00",
            "text": "Configured Wayland display and audio station."
        }
        prompt = sync.build_distillation_prompt(sess_data, node_id="tablet")
        self.assertIn("Host Node: tablet", prompt)
        self.assertIn("tablet_display_server", prompt)
        self.assertIn("| Node: tablet", prompt)

    @patch("time.sleep", return_value=None)
    def test_sqlite_write_retry_guard(self, mock_sleep):
        """Test SQLite retry guard handles database locked errors and respects max retries."""
        # 1. Action that fails twice with "database is locked" then succeeds
        attempts = 0
        def flappy_action():
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise sqlite3.OperationalError("database is locked")
            return "success"

        result = sync._execute_db_write_with_retry(flappy_action)
        self.assertEqual(result, "success")
        self.assertEqual(attempts, 3)
        self.assertEqual(mock_sleep.call_count, 2)

        # 2. Action that always fails with "database is locked" exceeds max retries
        mock_sleep.reset_mock()
        def always_locked():
            raise sqlite3.OperationalError("database is locked")

        with self.assertRaises(sqlite3.OperationalError):
            sync._execute_db_write_with_retry(always_locked)
        self.assertEqual(mock_sleep.call_count, 3)

        # 3. Action that fails with non-lock operational error raises immediately
        mock_sleep.reset_mock()
        def syntax_error_action():
            raise sqlite3.OperationalError("near 'SYNTAX': syntax error")

        with self.assertRaises(sqlite3.OperationalError):
            sync._execute_db_write_with_retry(syntax_error_action)
        self.assertEqual(mock_sleep.call_count, 0)

        # 4. Ingest key-values with memory.set flappy lock
        mock_sleep.reset_mock()
        set_attempts = 0
        original_set = self.mem.set

        def flappy_set(*args, **kwargs):
            nonlocal set_attempts
            set_attempts += 1
            if set_attempts == 1:
                raise sqlite3.OperationalError("database is locked")
            return original_set(*args, **kwargs)

        with patch.object(self.mem, "set", side_effect=flappy_set):
            count = sync._ingest_key_values(
                [{"namespace": "system", "key": "test_retry_key", "value": "retry_val"}],
                self.mem,
                dry_run=False
            )
            self.assertEqual(count, 1)
            self.assertEqual(set_attempts, 2)
            self.assertEqual(mock_sleep.call_count, 1)

        node_id = self.mem.local_node_id
        val = self.mem.get(f"{node_id}_test_retry_key", namespace="system")
        self.assertEqual(val, "retry_val")

    def test_secret_sanitization(self):
        """Test that sensitive credential keys are dropped and password leaks redacted."""
        distilled = {
            "key_values": [
                {"namespace": "system", "key": "credentials_sudo", "value": "dummy_sudo_secret"},
                {"namespace": "system", "key": "wifi_password", "value": "secret123"},
                {"namespace": "system", "key": "api_key_gemini", "value": "AIzaSy..."},
                {"namespace": "system", "key": "benign_key", "value": "normal_val with echo dummy_pw | sudo -S cmd"},
            ],
            "episodes": [
                {"namespace": "system", "event": "Ran echo dummy_pw | sudo -S apt update", "details": "Fixed issue"}
            ]
        }
        k_cnt, ep_cnt = sync.ingest_to_memory(distilled, self.mem, dry_run=False)
        self.assertEqual(k_cnt, 1)  # Only benign_key accepted
        self.assertEqual(ep_cnt, 1)

        self.assertIsNone(self.mem.get("credentials_sudo", namespace="system"))
        self.assertIsNone(self.mem.get("wifi_password", namespace="system"))
        self.assertIsNone(self.mem.get("api_key_gemini", namespace="system"))

        node_id = self.mem.local_node_id
        benign = self.mem.get(f"{node_id}_benign_key", namespace="system")
        self.assertNotIn("dummy_pw", benign)
        self.assertIn("<REDACTED_SUDO>", benign)

        eps = self.mem.recall(namespace="system", limit=5)
        self.assertEqual(len(eps), 1)
        self.assertNotIn("dummy_pw", eps[0]["event"])
        self.assertIn("<REDACTED_SUDO>", eps[0]["event"])

    def test_fallback_regex_no_stale_ips(self):
        """Test that ghost IP is ignored and 198.51.100.10 is matched."""
        stale_ip = "203.0.113." + "77"
        text = f"Server is on {stale_ip} and tailscale 198.51.100.10"
        res = sync.fallback_regex_distill(text, "session_test")
        keys = {item["key"]: item["value"] for item in res["key_values"]}
        self.assertNotIn(stale_ip, list(keys.values()))
        self.assertEqual(keys.get("node_primary_ip_mesh"), "198.51.100.10")

    def test_extract_session_data_full_untruncated(self):
        """Test that all turns (>3) and large artifacts (>12,000 chars) are extracted without truncation."""
        sess_dir = os.path.join(self.tmp_dir.name, "session_large")
        os.makedirs(os.path.join(sess_dir, ".system_generated", "logs"), exist_ok=True)

        large_walkthrough = "# Full Walkthrough\n" + ("Detailed step description. " * 400) + "\nEND_OF_WALKTHROUGH_MARKER"
        with open(os.path.join(sess_dir, "walkthrough.md"), "w") as f:
            f.write(large_walkthrough)

        transcript_path = os.path.join(sess_dir, ".system_generated", "logs", "transcript.jsonl")
        with open(transcript_path, "w") as f:
            for idx in range(1, 11):
                u_msg = f"USER_TURN_{idx}_START " + ("x" * 2500) + f" USER_TURN_{idx}_END"
                p_msg = f"PLANNER_TURN_{idx}_START " + ("y" * 2500) + f" PLANNER_TURN_{idx}_END"
                f.write(f'{{"type": "USER_INPUT", "content": "{u_msg}"}}\n')
                f.write(f'{{"type": "PLANNER_RESPONSE", "content": "{p_msg}"}}\n')

        data = sync.extract_session_data(sess_dir)
        self.assertTrue(data["has_content"])
        self.assertGreater(len(data["text"]), 50000)
        self.assertIn("END_OF_WALKTHROUGH_MARKER", data["text"])
        self.assertIn("USER_TURN_1_START", data["text"])
        self.assertIn("USER_TURN_1_END", data["text"])
        self.assertIn("PLANNER_TURN_1_END", data["text"])
        self.assertIn("USER_TURN_10_END", data["text"])
        self.assertNotIn("...(truncated)...", data["text"])

    def test_idle_cooldown_skips_active_session(self):
        """Test that sessions modified within cooldown_minutes are skipped until idle."""
        brain_dir = os.path.join(self.tmp_dir.name, "brain_cd")
        sess_dir = os.path.join(brain_dir, "sess_active")
        os.makedirs(sess_dir, exist_ok=True)
        wf_path = os.path.join(sess_dir, "walkthrough.md")
        with open(wf_path, "w") as f:
            f.write("# Active Work\nConfigured server at 192.0.2.10 and tested system.")

        # 1. File modified right now (0 mins idle < 45 mins cooldown) -> should skip
        cfg_active = sync.SyncConfig(
            brain_dir=brain_dir,
            db_path=self.db_path,
            mtime_file=os.path.join(self.tmp_dir.name, ".mtime_cd"),
            state_file=os.path.join(self.tmp_dir.name, ".state_cd.json"),
            cooldown_minutes=45.0,
            since_hours=24.0,
        )
        stats1 = sync.run_sync(cfg_active)
        self.assertEqual(stats1.sessions_cooling_down, 1)
        self.assertEqual(stats1.sessions_processed, 0)

        # 2. Set mtime to 60 minutes ago (> 45 mins cooldown) -> should process
        old_ts = time.time() - (60 * 60)
        os.utime(wf_path, (old_ts, old_ts))
        os.utime(sess_dir, (old_ts, old_ts))
        with patch("auto_memory_gemma_sync.call_gemma_api", return_value=('{"key_values": [{"namespace": "network", "key": "test_cd_ip", "value": "192.0.2.10"}], "episodes": []}', None)):
            with patch("auto_memory_gemma_sync.load_api_key", return_value="fake_key"):
                stats2 = sync.run_sync(cfg_active)
        self.assertEqual(stats2.sessions_cooling_down, 0)
        self.assertEqual(stats2.sessions_processed, 1)

    def test_api_failure_queues_pending_cloud_sync_and_recovers(self):
        """Test that Cloud API failure queues session as pending_cloud_sync and retries when API recovers."""
        brain_dir = os.path.join(self.tmp_dir.name, "brain_q")
        sess_dir = os.path.join(brain_dir, "sess_retry")
        os.makedirs(sess_dir, exist_ok=True)
        wf_path = os.path.join(sess_dir, "walkthrough.md")
        with open(wf_path, "w") as f:
            f.write("# Retry Test\nServer on 192.0.2.10 with special_cloud_fact=42.")

        old_ts = time.time() - (120 * 60)
        os.utime(wf_path, (old_ts, old_ts))
        os.utime(sess_dir, (old_ts, old_ts))

        state_file = os.path.join(self.tmp_dir.name, ".state_q.json")
        cfg = sync.SyncConfig(
            brain_dir=brain_dir,
            db_path=self.db_path,
            mtime_file=os.path.join(self.tmp_dir.name, ".mtime_q"),
            state_file=state_file,
            cooldown_minutes=45.0,
            since_hours=24.0,
        )

        # Run 1: Cloud API fails -> falls back to local/regex, marks pending_cloud_sync
        with patch("auto_memory_gemma_sync.load_api_key", return_value="bad_key"), \
             patch("auto_memory_gemma_sync.call_gemma_api", return_value=(None, "HTTP 403: Quota exceeded")), \
             patch("auto_memory_gemma_sync.call_local_ollama_api", return_value=(None, "offline")), \
             patch("auto_memory_gemma_sync._notify_api_failure_if_needed"):
            stats_fail = sync.run_sync(cfg)

        self.assertEqual(stats_fail.sessions_queued_retry, 1)
        st_data = sync.load_session_state(state_file)
        self.assertEqual(st_data["sessions"]["sess_retry"]["status"], "pending_cloud_sync")

        # Run 2: Cloud API recovers -> automatically picks up pending_cloud_sync session and marks ok
        cloud_json = '{"key_values": [{"namespace": "system", "key": "special_cloud_fact", "value": 42}], "episodes": []}'
        with patch("auto_memory_gemma_sync.load_api_key", return_value="good_key"), \
             patch("auto_memory_gemma_sync.call_gemma_api", return_value=(cloud_json, None)):
            stats_ok = sync.run_sync(cfg)

        self.assertEqual(stats_ok.sessions_queued_retry, 0)
        self.assertEqual(stats_ok.sessions_processed, 1)
        st_data_after = sync.load_session_state(state_file)
        self.assertEqual(st_data_after["sessions"]["sess_retry"]["status"], "ok")

    def test_tri_store_merge_protects_manual_keys(self):
        """Test that AgentMemory.merge_core_db protects Manual DB keys while adding new Auto DB keys."""
        manual_path = os.path.join(self.tmp_dir.name, "test_manual.db")
        auto_path = os.path.join(self.tmp_dir.name, "test_auto.db")
        core_path = os.path.join(self.tmp_dir.name, "test_core.db")

        m_mem = AgentMemory(db_path=manual_path)
        a_mem = AgentMemory(db_path=auto_path)

        # Manual has detailed JSON for node_edge_hardware
        detailed_hw = {"cpu": "i5-3610ME", "cmos_battery": "Dead / Discharged"}
        m_mem.set("node_edge_hardware", detailed_hw, namespace="hardware")

        # Auto has short string for node_edge_hardware AND a brand new key from chat
        a_mem.set("node_edge_hardware", "short auto string", namespace="hardware")
        a_mem.set("new_chat_discovery", "320x320x9 mm", namespace="hardware")

        merge_stats = AgentMemory.merge_core_db(
            manual_db_path=manual_path,
            auto_db_path=auto_path,
            core_db_path=core_path,
        )
        self.assertEqual(merge_stats["manual_kv_protected"], 1)
        self.assertEqual(merge_stats["auto_kv_added"], 1)

        c_mem = AgentMemory(db_path=core_path)
        self.assertEqual(c_mem.get("node_edge_hardware", namespace="hardware"), detailed_hw)
        self.assertEqual(c_mem.get("new_chat_discovery", namespace="hardware"), "320x320x9 mm")

    def test_clean_user_input(self):
        """Test extraction of clean user request while stripping envelope tags."""
        raw_msg = (
            "<USER_REQUEST>\n"
            "Please calibrate the ESP32 pinout config\n"
            "</USER_REQUEST>\n"
            "<ADDITIONAL_METADATA>\n"
            "local_time: 2026-11-02T02:00:00\n"
            "</ADDITIONAL_METADATA>\n"
            "<USER_SETTINGS_CHANGE>\n"
            "model: gemini-3.8-flash\n"
            "</USER_SETTINGS_CHANGE>"
        )
        cleaned = sync.clean_user_input(raw_msg)
        self.assertEqual(cleaned, "Please calibrate the ESP32 pinout config")

        plain = "Simple question without tags"
        self.assertEqual(sync.clean_user_input(plain), plain)

    def test_parse_system_message_subagent_vs_task(self):
        """Test that subagent handover reports are extracted and task finished dumps are dropped."""
        subagent_msg = (
            "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n"
            "<SYSTEM_MESSAGE>\n"
            "[Message] timestamp=2026-11-01T10:00:00Z sender=9b5d13e6-d70b-417e-b3ef-08683055c80e priority=MESSAGE_PRIORITY_HIGH content="
            "### 1. Executive Summary\nFound active GEMINI_API_KEY in ~/.bashrc\n"
            "</SYSTEM_MESSAGE>"
        )
        report = sync.parse_system_message(subagent_msg)
        self.assertIsNotNone(report)
        self.assertIn("Found active GEMINI_API_KEY in ~/.bashrc", report)

        # Background task completion output must return None (dropped)
        task_msg = (
            "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n"
            "<SYSTEM_MESSAGE>\n"
            "[Message] timestamp=2026-11-01T10:05:00Z sender=351054c1-792c-4281-a530-b9a183b63f26/task-14 priority=MESSAGE_PRIORITY_HIGH content="
            "Task id \"task-14\" finished with result:\nCommand exited with code 0.\nCommand output:\nBUILD SUCCESS\n"
            "</SYSTEM_MESSAGE>"
        )
        self.assertIsNone(sync.parse_system_message(task_msg))

    def test_truncate_large_code_blocks(self):
        """Test that large code blocks are truncated while keeping head and tail lines."""
        short_code = "Explain:\n```python\na = 1\nb = 2\n```\nDone."
        self.assertEqual(sync.truncate_large_code_blocks(short_code), short_code)

        long_lines = [f"val_{i} = {i}" for i in range(100)]
        long_code = "Script:\n```python\n" + "\n".join(long_lines) + "\n```\nEnd."
        truncated = sync.truncate_large_code_blocks(long_code)
        self.assertIn("# ... [truncated", truncated)
        self.assertIn("val_0 = 0", truncated)
        self.assertIn("val_99 = 99", truncated)
        self.assertLess(len(truncated.splitlines()), 30)

    def test_is_subagent_session_detection(self):
        """Test detection of spawned subagent sessions vs real user sessions."""
        sub_dir = os.path.join(self.tmp_dir.name, "sub_sess")
        os.makedirs(os.path.join(sub_dir, ".system_generated", "logs"), exist_ok=True)
        t_sub = os.path.join(sub_dir, ".system_generated", "logs", "transcript.jsonl")
        with open(t_sub, "w") as f:
            f.write('{"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "[Message] timestamp=... sender=parent_uuid"}\n')
            f.write('{"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Working on research"}\n')

        user_dir = os.path.join(self.tmp_dir.name, "user_sess")
        os.makedirs(os.path.join(user_dir, ".system_generated", "logs"), exist_ok=True)
        t_user = os.path.join(user_dir, ".system_generated", "logs", "transcript.jsonl")
        with open(t_user, "w") as f:
            f.write('{"step_index": 0, "type": "USER_INPUT", "content": "Fix the network"}\n')
            f.write('{"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Done"}\n')

        self.assertTrue(sync.is_subagent_session(sub_dir))
        self.assertFalse(sync.is_subagent_session(user_dir))

    def test_extract_transcript_messages_chronological_and_subagent_report(self):
        """Test chronological turns and subagent inclusion with thinking dropped."""
        sess_dir = os.path.join(self.tmp_dir.name, "sess_chrono")
        os.makedirs(os.path.join(sess_dir, ".system_generated", "logs"), exist_ok=True)
        t_path = os.path.join(sess_dir, ".system_generated", "logs", "transcript.jsonl")

        with open(t_path, "w") as f:
            f.write('{"type": "USER_INPUT", "content": "<USER_REQUEST>How to setup UART?</USER_REQUEST>"}\n')
            f.write('{"type": "PLANNER_RESPONSE", "thinking": "Internal long thinking monologue...", "content": ""}\n')
            f.write('{"type": "SYSTEM_MESSAGE", "content": "[Message] sender=scout_uuid content=### Research Finding\\nUART on pins 43/44"}\n')
            f.write('{"type": "PLANNER_RESPONSE", "content": "Use pins 43 and 44 for UART."}\n')

        text = sync.extract_transcript_messages(t_path)
        self.assertIn("[User]:\nHow to setup UART?", text)
        self.assertIn("[Subagent Report]:\n### Research Finding\nUART on pins 43/44", text)
        self.assertIn("[Agent]:\nUse pins 43 and 44 for UART.", text)
        self.assertNotIn("Internal long thinking monologue", text)

        # Check chronological order: User appears before Subagent, Subagent before Agent response
        pos_user = text.find("[User]")
        pos_sub = text.find("[Subagent Report]")
        pos_agent = text.find("[Agent]")
        self.assertTrue(pos_user < pos_sub < pos_agent)

    def test_transcript_full_precedence_over_transcript(self):
        """Test that transcript_full.jsonl is preferred over truncated transcript.jsonl."""
        sess_dir = os.path.join(self.tmp_dir.name, "sess_full_prec")
        os.makedirs(os.path.join(sess_dir, ".system_generated", "logs"), exist_ok=True)
        t_trunc = os.path.join(sess_dir, ".system_generated", "logs", "transcript.jsonl")
        t_full = os.path.join(sess_dir, ".system_generated", "logs", "transcript_full.jsonl")

        with open(t_trunc, "w") as f:
            f.write('{"type": "USER_INPUT", "content": "SHORT_TRUNCATED_SNIPPET"}\n')

        with open(t_full, "w") as f:
            f.write('{"type": "USER_INPUT", "content": "LONG_COMPLETE_RECORD"}\n')

        data = sync.extract_session_data(sess_dir)
        self.assertIn("LONG_COMPLETE_RECORD", data["text"])
        self.assertNotIn("SHORT_TRUNCATED_SNIPPET", data["text"])

    def test_ingest_key_values_shared_prefixes(self):
        """Test that shared cluster prefixes (esp32_, cluster_, shared_) are not prepended with node_id."""
        db_p = os.path.join(self.tmp_dir.name, "test_prefix.db")
        mem = AgentMemory(db_path=db_p)
        mem.local_node_id = "tablet"

        items = [
            {"key": "esp32_hid_ip", "value": "192.0.2.50", "namespace": "hardware"},
            {"key": "cluster_nodes", "value": ["node_primary", "tablet"], "namespace": "network"},
            {"key": "display_server", "value": "wayland", "namespace": "system"},
            {"key": "tablet_battery", "value": "90%", "namespace": "hardware"},
        ]

        sync._ingest_key_values(items, mem, dry_run=False)

        # Shared keys remain intact
        self.assertEqual(mem.get("esp32_hid_ip", namespace="hardware"), "192.0.2.50")
        self.assertEqual(mem.get("cluster_nodes", namespace="network"), ["node_primary", "tablet"])

        # Host-specific key gets prefixed
        self.assertEqual(mem.get("tablet_display_server", namespace="system"), "wayland")

        # Already prefixed key does not become tablet_tablet_
        self.assertEqual(mem.get("tablet_battery", namespace="hardware"), "90%")
        self.assertIsNone(mem.get("tablet_tablet_battery", namespace="hardware"))

    def test_extract_session_data_max_chars_default_remains_none(self):
        """Ensure extract_session_data keeps max_chars=None by default (no truncation cap)."""
        import inspect
        sig = inspect.signature(sync.extract_session_data)
        self.assertIsNone(sig.parameters["max_chars"].default)

    def test_call_gemma_api_per_model_tier_503_429_retry_and_gemma_omits_service_tier(self):
        """Verify 503/429 retry (3 attempts, 5s->15s backoff), gemma omits serviceTier, timeout=300, and ledger tier."""
        import io
        import json
        import urllib.error

        self.assertEqual(
            sync.FALLBACK_MODELS,
            [
                ("gemini-3.5-flash-lite", "flex"),
                ("gemini-3.1-flash-lite", "flex"),
                ("gemma-4-31b-it", None),
            ],
        )

        recorded_calls = []
        recorded_timeouts = []
        sleep_calls = []

        def mock_urlopen(req, timeout=60):
            recorded_timeouts.append(timeout)
            payload = json.loads(req.data.decode("utf-8"))
            url = req.full_url
            model_in_url = url.split("/models/")[1].split(":")[0]
            recorded_calls.append((model_in_url, payload.get("serviceTier"), "serviceTier" in payload))

            if model_in_url == "gemini-3.5-flash-lite":
                fp = io.BytesIO(b'{"error": "Service Unavailable"}')
                raise urllib.error.HTTPError(url, 503, "Service Unavailable", {}, fp)
            if model_in_url == "gemini-3.1-flash-lite":
                fp = io.BytesIO(b'{"error": "Too Many Requests"}')
                raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, fp)

            class MockResp:
                def read(self):
                    return json.dumps({
                        "modelVersion": "gemma-4-31b-it",
                        "candidates": [{"content": {"role": "model", "parts": [{"text": '{"key_values": [], "episodes": []}'}]}}],
                        "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 20},
                    }).encode("utf-8")
                def __enter__(self): return self
                def __exit__(self, *args): pass
            return MockResp()

        try:
            import pro_architect  # noqa: F401
            has_pro = True
        except ImportError:
            has_pro = False

        if has_pro:
            with patch("urllib.request.urlopen", side_effect=mock_urlopen), \
                 patch("time.sleep", side_effect=sleep_calls.append), \
                 patch("pro_architect.GeminiBudgetLedger.record_usage") as mock_ledger:
                res_text, err = sync.call_gemma_api("distill this", "fake_key")
            mock_ledger.assert_called_once()
            self.assertEqual(mock_ledger.call_args.kwargs["model"], "gemma-4-31b-it")
            self.assertEqual(mock_ledger.call_args.kwargs["service_tier"], "standard")
        else:
            with patch("urllib.request.urlopen", side_effect=mock_urlopen), \
                 patch("time.sleep", side_effect=sleep_calls.append):
                res_text, err = sync.call_gemma_api("distill this", "fake_key")

        self.assertIsNone(err)
        self.assertIn("key_values", res_text)
        self.assertTrue(all(t == 300 for t in recorded_timeouts))
        # 3 attempts on 3.5-flash-lite (503) + 3 attempts on 3.1-flash-lite (429) + 1 success on gemma-4-31b-it
        self.assertEqual(
            recorded_calls,
            [
                ("gemini-3.5-flash-lite", "flex", True),
                ("gemini-3.5-flash-lite", "flex", True),
                ("gemini-3.5-flash-lite", "flex", True),
                ("gemini-3.1-flash-lite", "flex", True),
                ("gemini-3.1-flash-lite", "flex", True),
                ("gemini-3.1-flash-lite", "flex", True),
                ("gemma-4-31b-it", None, False),
            ],
        )
        # 5s -> 15s for 3.5-flash-lite, then 5s -> 15s for 3.1-flash-lite
        self.assertEqual(sleep_calls, [5, 15, 5, 15])

    def test_call_gemma_api_permanent_400_no_retry(self):
        """Verify permanent HTTP errors (400/401/403/404) do not retry on the same model."""
        import io
        import urllib.error

        attempts = []

        def mock_urlopen(req, timeout=60):
            model_in_url = req.full_url.split("/models/")[1].split(":")[0]
            attempts.append(model_in_url)
            fp = io.BytesIO(b'{"error": "Bad Request"}')
            raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, fp)

        with patch("urllib.request.urlopen", side_effect=mock_urlopen), \
             patch("time.sleep") as mock_sleep:
            res_text, err = sync.call_gemma_api("bad prompt", "fake_key")

        self.assertIsNone(res_text)
        self.assertIn("HTTP 400", err)
        self.assertEqual(attempts, ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemma-4-31b-it"])
        self.assertEqual(mock_sleep.call_count, 0)

    def test_prompt_neutral_display_server_placeholder_no_wayland_bias(self):
        """Ensure distillation prompt no longer embeds 'Wayland' example value."""
        sess_data = {
            "session_id": "neutral_sess_1234",
            "date_str": "2026-12-23 10:00:00",
            "text": "Checked desktop service status.",
        }
        prompt = sync.build_distillation_prompt(sess_data, node_id="node_primary")
        self.assertIn("node_primary_display_server", prompt)
        self.assertNotIn('"Wayland"', prompt)
        self.assertNotIn("INCREMENTAL SYNC RULE", prompt)

        inc_prompt = sync.build_distillation_prompt({**sess_data, "is_incremental": True}, node_id="node_primary")
        self.assertIn("INCREMENTAL SYNC RULE", inc_prompt)
        self.assertIn("[RECENT CONTEXT ONLY — ALREADY SUMMARIZED, DO NOT RE-EXTRACT]", inc_prompt)
        self.assertIn("[NEW CONVERSATION SINCE LAST SYNC]", inc_prompt)

    def test_incremental_new_session_captures_offsets(self):
        """Case 1: New session (start_line=0) reads everything and records line count, filename, and artifact mtimes."""
        import json

        brain_dir = os.path.join(self.tmp_dir.name, "brain_inc1")
        sess_dir = os.path.join(brain_dir, "sess_new_0001")
        logs_dir = os.path.join(sess_dir, ".system_generated", "logs")
        os.makedirs(logs_dir, exist_ok=True)

        wt_path = os.path.join(sess_dir, "walkthrough.md")
        with open(wt_path, "w", encoding="utf-8") as f:
            f.write("# Initial Walkthrough\nBuilt feature A.")

        tx_path = os.path.join(logs_dir, "transcript_full.jsonl")
        with open(tx_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": "Start feature A"}) + "\n")
            f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "Feature A started."}) + "\n")
            f.write(json.dumps({"type": "USER_INPUT", "content": "Add unit test"}) + "\n")
            f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "Unit test added."}) + "\n")

        old_ts = time.time() - 7200
        os.utime(wt_path, (old_ts, old_ts))
        os.utime(tx_path, (old_ts, old_ts))
        os.utime(sess_dir, (old_ts, old_ts))

        state_file = os.path.join(self.tmp_dir.name, ".state_inc1.json")
        cfg = sync.SyncConfig(
            brain_dir=brain_dir,
            db_path=self.db_path,
            mtime_file=os.path.join(self.tmp_dir.name, ".mtime_inc1"),
            state_file=state_file,
            cooldown_minutes=45.0,
            since_hours=24.0,
        )

        captured_prompts = []

        def fake_api(prompt, api_key):
            captured_prompts.append(prompt)
            return ('{"key_values": [], "episodes": [{"namespace": "tasks", "event": "Done A", "details": "ok"}]}', None)

        with patch("auto_memory_gemma_sync.load_api_key", return_value="fake_key"), \
             patch("auto_memory_gemma_sync.call_gemma_api", side_effect=fake_api):
            stats = sync.run_sync(cfg)

        self.assertEqual(stats.sessions_processed, 1)
        self.assertEqual(stats.api_calls, 1)
        self.assertIn("Initial Walkthrough", captured_prompts[0])
        self.assertIn("Start feature A", captured_prompts[0])
        self.assertIn("Unit test added.", captured_prompts[0])

        meta = sync.load_session_state(state_file)["sessions"]["sess_new_0001"]
        self.assertEqual(meta["status"], "ok")
        self.assertEqual(meta["synced_line_count"], 4)
        self.assertEqual(meta["synced_transcript_file"], "transcript_full.jsonl")
        self.assertIn("walkthrough.md", meta["artifact_mtimes"])
        self.assertAlmostEqual(meta["artifact_mtimes"]["walkthrough.md"], os.path.getmtime(wt_path), places=3)

    def test_incremental_delta_overlap_and_artifact_filter(self):
        """Case 2: Existing session sends only new lines + last 3 turns overlap and filters unchanged artifacts."""
        import json

        brain_dir = os.path.join(self.tmp_dir.name, "brain_inc2")
        sess_dir = os.path.join(brain_dir, "sess_delta_0002")
        logs_dir = os.path.join(sess_dir, ".system_generated", "logs")
        os.makedirs(logs_dir, exist_ok=True)

        wt_path = os.path.join(sess_dir, "walkthrough.md")
        with open(wt_path, "w", encoding="utf-8") as f:
            f.write("# Old Walkthrough\nOLD_ARTIFACT_MARKER")

        plan_path = os.path.join(sess_dir, "implementation_plan.md")
        with open(plan_path, "w", encoding="utf-8") as f:
            f.write("# Updated Plan\nNEW_PLAN_MARKER")

        tx_path = os.path.join(logs_dir, "transcript_full.jsonl")
        entries = []
        for i in range(1, 7):
            entries.append({"type": "USER_INPUT", "content": f"OLD_TURN_{i}"})
        entries.append({"type": "USER_INPUT", "content": "BRAND_NEW_TURN_7"})
        entries.append({"type": "PLANNER_RESPONSE", "content": "BRAND_NEW_REPLY_8"})
        with open(tx_path, "w", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

        old_wt_ts = time.time() - 10800
        new_ts = time.time() - 7200
        os.utime(wt_path, (old_wt_ts, old_wt_ts))
        os.utime(plan_path, (new_ts, new_ts))
        os.utime(tx_path, (new_ts, new_ts))
        os.utime(sess_dir, (new_ts, new_ts))

        state_file = os.path.join(self.tmp_dir.name, ".state_inc2.json")
        sync.save_session_state(state_file, {
            "sessions": {
                "sess_delta_0002": {
                    "synced_mtime": old_wt_ts,
                    "synced_line_count": 6,
                    "synced_transcript_file": "transcript_full.jsonl",
                    "artifact_mtimes": {"walkthrough.md": old_wt_ts},
                    "status": "ok",
                }
            },
            "_last_alert_ts": 0.0,
        })

        # Verify _read_transcript_lines default/incremental helper returns overlap + new turns
        inc_turns = sync._read_transcript_lines(tx_path, start_line=6, overlap_turns=3)
        self.assertEqual(len(inc_turns), 5)  # OLD_TURN_4,5,6 + BRAND_NEW_TURN_7, REPLY_8

        cfg = sync.SyncConfig(
            brain_dir=brain_dir,
            db_path=self.db_path,
            mtime_file=os.path.join(self.tmp_dir.name, ".mtime_inc2"),
            state_file=state_file,
            cooldown_minutes=45.0,
            since_hours=24.0,
        )
        captured_prompts = []

        def fake_api(prompt, api_key):
            captured_prompts.append(prompt)
            return ('{"key_values": [], "episodes": []}', None)

        with patch("auto_memory_gemma_sync.load_api_key", return_value="fake_key"), \
             patch("auto_memory_gemma_sync.call_gemma_api", side_effect=fake_api):
            stats = sync.run_sync(cfg)

        self.assertEqual(stats.sessions_processed, 1)
        self.assertEqual(stats.api_calls, 1)
        prompt = captured_prompts[0]
        content_body = prompt.split('Content:\n"""\n', 1)[1]
        # Old turns 1-3 excluded; turns 4-6 present only under context header
        self.assertNotIn("OLD_TURN_1", content_body)
        self.assertNotIn("OLD_TURN_2", content_body)
        self.assertNotIn("OLD_TURN_3", content_body)
        self.assertIn("[RECENT CONTEXT ONLY — ALREADY SUMMARIZED, DO NOT RE-EXTRACT]", content_body)
        self.assertIn("[NEW CONVERSATION SINCE LAST SYNC]", content_body)
        ctx_idx = content_body.find("[RECENT CONTEXT ONLY — ALREADY SUMMARIZED, DO NOT RE-EXTRACT]")
        new_idx = content_body.find("[NEW CONVERSATION SINCE LAST SYNC]")
        self.assertLess(ctx_idx, content_body.find("OLD_TURN_4"))
        self.assertLess(content_body.find("OLD_TURN_6"), new_idx)
        self.assertLess(new_idx, content_body.find("BRAND_NEW_TURN_7"))
        self.assertLess(new_idx, content_body.find("BRAND_NEW_REPLY_8"))
        # Artifact filtering: old walkthrough skipped, updated plan included
        self.assertNotIn("OLD_ARTIFACT_MARKER", content_body)
        self.assertIn("NEW_PLAN_MARKER", content_body)

        meta = sync.load_session_state(state_file)["sessions"]["sess_delta_0002"]
        self.assertEqual(meta["synced_line_count"], 8)
        self.assertIn("walkthrough.md", meta["artifact_mtimes"])
        self.assertIn("implementation_plan.md", meta["artifact_mtimes"])

    def test_incremental_noop_skips_api_call_when_no_new_turns_or_artifacts(self):
        """Case 3: File mtime advances due to non-chat internal log lines -> updates offsets with 0 API calls."""
        import json

        brain_dir = os.path.join(self.tmp_dir.name, "brain_noop")
        sess_dir = os.path.join(brain_dir, "sess_noop_0003")
        logs_dir = os.path.join(sess_dir, ".system_generated", "logs")
        os.makedirs(logs_dir, exist_ok=True)

        wt_path = os.path.join(sess_dir, "walkthrough.md")
        with open(wt_path, "w", encoding="utf-8") as f:
            f.write("# Stable Walkthrough\nNo change.")

        tx_path = os.path.join(logs_dir, "transcript_full.jsonl")
        with open(tx_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": "Hello"}) + "\n")
            f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "Hi there"}) + "\n")
            f.write(json.dumps({"type": "CHECKPOINT", "content": "internal checkpoint"}) + "\n")
            f.write(json.dumps({"type": "GENERIC", "content": "internal log noise"}) + "\n")

        old_ts = time.time() - 10800
        new_ts = time.time() - 7200
        os.utime(wt_path, (old_ts, old_ts))
        os.utime(tx_path, (new_ts, new_ts))
        os.utime(sess_dir, (new_ts, new_ts))

        state_file = os.path.join(self.tmp_dir.name, ".state_noop.json")
        sync.save_session_state(state_file, {
            "sessions": {
                "sess_noop_0003": {
                    "synced_mtime": old_ts,
                    "synced_line_count": 2,
                    "synced_transcript_file": "transcript_full.jsonl",
                    "artifact_mtimes": {"walkthrough.md": old_ts},
                    "status": "ok",
                }
            },
            "_last_alert_ts": 0.0,
        })

        cfg = sync.SyncConfig(
            brain_dir=brain_dir,
            db_path=self.db_path,
            mtime_file=os.path.join(self.tmp_dir.name, ".mtime_noop"),
            state_file=state_file,
            cooldown_minutes=45.0,
            since_hours=24.0,
        )

        with patch("auto_memory_gemma_sync.load_api_key", return_value="fake_key"), \
             patch("auto_memory_gemma_sync.call_gemma_api") as mock_api:
            stats = sync.run_sync(cfg)

        mock_api.assert_not_called()
        self.assertEqual(stats.api_calls, 0)
        self.assertEqual(stats.sessions_processed, 0)
        meta = sync.load_session_state(state_file)["sessions"]["sess_noop_0003"]
        self.assertEqual(meta["status"], "ok")
        self.assertEqual(meta["synced_line_count"], 4)
        self.assertGreater(meta["synced_mtime"], old_ts)

    def test_incremental_reset_on_file_shrink_or_filename_change(self):
        """Case 4: Transcript shrink or incompatible filename change safely resets start_line to 0."""
        import json

        sess_dir = os.path.join(self.tmp_dir.name, "sess_reset_0004")
        logs_dir = os.path.join(sess_dir, ".system_generated", "logs")
        os.makedirs(logs_dir, exist_ok=True)

        tx_path = os.path.join(logs_dir, "transcript_full.jsonl")
        with open(tx_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": "REWRITTEN_LINE_1"}) + "\n")
            f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "REWRITTEN_LINE_2"}) + "\n")

        # 4a. File shrunk (synced_line_count=50 > actual 2)
        data_shrink = sync.extract_session_data(
            sess_dir,
            start_line=50,
            prev_transcript_file="transcript_full.jsonl",
        )
        self.assertTrue(data_shrink["was_reset"])
        self.assertFalse(data_shrink["is_incremental"])
        self.assertEqual(data_shrink["start_line"], 0)
        self.assertEqual(data_shrink["line_count"], 2)
        self.assertIn("REWRITTEN_LINE_1", data_shrink["text"])
        self.assertIn("REWRITTEN_LINE_2", data_shrink["text"])
        self.assertNotIn("[NEW CONVERSATION SINCE LAST SYNC]", data_shrink["text"])

        # 4b. Transcript filename changed (transcript.jsonl -> transcript_full.jsonl)
        data_rename = sync.extract_session_data(
            sess_dir,
            start_line=1,
            prev_transcript_file="transcript.jsonl",
        )
        self.assertTrue(data_rename["was_reset"])
        self.assertFalse(data_rename["is_incremental"])
        self.assertEqual(data_rename["start_line"], 0)
        self.assertIn("REWRITTEN_LINE_1", data_rename["text"])

    def test_pending_cloud_sync_preserves_offsets_until_recovery(self):
        """Case 5: Cloud API failure preserves previous synced_line_count, transcript file, and artifact_mtimes."""
        import json

        brain_dir = os.path.join(self.tmp_dir.name, "brain_retry_off")
        sess_dir = os.path.join(brain_dir, "sess_retry_0005")
        logs_dir = os.path.join(sess_dir, ".system_generated", "logs")
        os.makedirs(logs_dir, exist_ok=True)

        wt_path = os.path.join(sess_dir, "walkthrough.md")
        with open(wt_path, "w", encoding="utf-8") as f:
            f.write("# Retry Walkthrough\nUPDATED_ARTIFACT_V2")

        tx_path = os.path.join(logs_dir, "transcript_full.jsonl")
        with open(tx_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": "OLD_1"}) + "\n")
            f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "OLD_2"}) + "\n")
            f.write(json.dumps({"type": "USER_INPUT", "content": "UNSYNCED_NEW_3"}) + "\n")
            f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "UNSYNCED_NEW_4"}) + "\n")

        old_ts = time.time() - 10800
        new_ts = time.time() - 7200
        os.utime(wt_path, (new_ts, new_ts))
        os.utime(tx_path, (new_ts, new_ts))
        os.utime(sess_dir, (new_ts, new_ts))

        state_file = os.path.join(self.tmp_dir.name, ".state_retry_off.json")
        sync.save_session_state(state_file, {
            "sessions": {
                "sess_retry_0005": {
                    "synced_mtime": old_ts,
                    "synced_line_count": 2,
                    "synced_transcript_file": "transcript_full.jsonl",
                    "artifact_mtimes": {"walkthrough.md": old_ts},
                    "status": "ok",
                }
            },
            "_last_alert_ts": 0.0,
        })

        cfg = sync.SyncConfig(
            brain_dir=brain_dir,
            db_path=self.db_path,
            mtime_file=os.path.join(self.tmp_dir.name, ".mtime_retry_off"),
            state_file=state_file,
            cooldown_minutes=45.0,
            since_hours=24.0,
        )

        # Run 1: Cloud API fails -> offsets MUST NOT advance
        with patch("auto_memory_gemma_sync.load_api_key", return_value="bad_key"), \
             patch("auto_memory_gemma_sync.call_gemma_api", return_value=(None, "HTTP 503")), \
             patch("auto_memory_gemma_sync.call_local_ollama_api", return_value=(None, "offline")), \
             patch("auto_memory_gemma_sync._notify_api_failure_if_needed"):
            stats_fail = sync.run_sync(cfg)

        self.assertEqual(stats_fail.sessions_queued_retry, 1)
        meta_fail = sync.load_session_state(state_file)["sessions"]["sess_retry_0005"]
        self.assertEqual(meta_fail["status"], "pending_cloud_sync")
        self.assertEqual(meta_fail["synced_line_count"], 2)
        self.assertEqual(meta_fail["synced_transcript_file"], "transcript_full.jsonl")
        self.assertAlmostEqual(meta_fail["artifact_mtimes"]["walkthrough.md"], old_ts, places=3)

        # Run 2: Cloud API recovers -> still receives UNSYNCED_NEW_3/4 & UPDATED_ARTIFACT_V2, then advances to line 4
        seen_prompts = []

        def ok_api(prompt, api_key):
            seen_prompts.append(prompt)
            return ('{"key_values": [], "episodes": []}', None)

        with patch("auto_memory_gemma_sync.load_api_key", return_value="good_key"), \
             patch("auto_memory_gemma_sync.call_gemma_api", side_effect=ok_api):
            stats_ok = sync.run_sync(cfg)

        self.assertEqual(stats_ok.sessions_queued_retry, 0)
        self.assertEqual(stats_ok.sessions_processed, 1)
        self.assertIn("UNSYNCED_NEW_3", seen_prompts[0])
        self.assertIn("UPDATED_ARTIFACT_V2", seen_prompts[0])
        meta_ok = sync.load_session_state(state_file)["sessions"]["sess_retry_0005"]
        self.assertEqual(meta_ok["status"], "ok")
        self.assertEqual(meta_ok["synced_line_count"], 4)
        self.assertAlmostEqual(meta_ok["artifact_mtimes"]["walkthrough.md"], new_ts, places=3)

    def test_multiday_incremental_milestones_do_not_overwrite_prior_days(self):
        """Case 6: Incremental sync on different days creates separate milestones while same-day updates in-place."""
        import json
        from datetime import datetime

        brain_dir = os.path.join(self.tmp_dir.name, "brain_ms")
        sess_dir = os.path.join(brain_dir, "876c6e8b-1111-2222-3333-444444444444")
        logs_dir = os.path.join(sess_dir, ".system_generated", "logs")
        os.makedirs(logs_dir, exist_ok=True)
        tx_path = os.path.join(logs_dir, "transcript_full.jsonl")

        day1_ts = datetime(2026, 12, 21, 12, 0, 0).timestamp()
        day2_ts1 = datetime(2026, 12, 22, 10, 0, 0).timestamp()
        day2_ts2 = datetime(2026, 12, 22, 18, 0, 0).timestamp()

        with open(tx_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": "Day 1 topic"}) + "\n")
            f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "Day 1 done"}) + "\n")
            f.write(json.dumps({"type": "USER_INPUT", "content": "Day 2 morning topic"}) + "\n")
            f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "Day 2 morning done"}) + "\n")
        os.utime(tx_path, (day2_ts1, day2_ts1))
        os.utime(sess_dir, (day2_ts1, day2_ts1))

        # Seed Day 1 milestone via standard full sync key (876c6e8b)
        self.mem.remember_milestone(
            "[Host: node_primary] 📌 สรุปงานวันที่ 21 ธ.ค.",
            details="Session 876c6e8b | Category: achievement | Node: node_primary",
            session_id="876c6e8b-1111-2222-3333-444444444444",
            created_at=day1_ts,
        )

        state_file = os.path.join(self.tmp_dir.name, ".state_ms.json")
        sync.save_session_state(state_file, {
            "sessions": {
                "876c6e8b-1111-2222-3333-444444444444": {
                    "synced_mtime": day1_ts,
                    "synced_line_count": 2,
                    "synced_transcript_file": "transcript_full.jsonl",
                    "artifact_mtimes": {},
                    "status": "ok",
                }
            },
            "_last_alert_ts": 0.0,
        })

        cfg = sync.SyncConfig(
            brain_dir=brain_dir,
            db_path=self.db_path,
            mtime_file=os.path.join(self.tmp_dir.name, ".mtime_ms"),
            state_file=state_file,
            cooldown_minutes=0.0,
            force=True,
            since_hours=None,
            full_scan=False,
        )
        cfg.session_id = "876c6e8b-1111-2222-3333-444444444444"

        day2_ms1 = '{"key_values": [], "episodes": [], "milestones": [{"event": "[Host: node_primary] 📌 สรุปงานเช้า 22 ธ.ค.", "details": "Session 876c6e8b | Category: architecture | Node: node_primary"}]}'
        with patch("auto_memory_gemma_sync.load_api_key", return_value="fake_key"), \
             patch("auto_memory_gemma_sync.call_gemma_api", return_value=(day2_ms1, None)):
            sync.run_sync(cfg)

        # Second incremental sync on SAME day (2026-12-22 evening) -> updates Day 2 in-place
        with open(tx_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": "Day 2 evening topic"}) + "\n")
            f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "Day 2 evening done"}) + "\n")
        os.utime(tx_path, (day2_ts2, day2_ts2))
        os.utime(sess_dir, (day2_ts2, day2_ts2))

        day2_ms2 = '{"key_values": [], "episodes": [], "milestones": [{"event": "[Host: node_primary] 📌 สรุปงานเย็น 22 ธ.ค. (อัปเดต)", "details": "Session 876c6e8b | Category: architecture | Node: node_primary"}]}'
        with patch("auto_memory_gemma_sync.load_api_key", return_value="fake_key"), \
             patch("auto_memory_gemma_sync.call_gemma_api", return_value=(day2_ms2, None)):
            sync.run_sync(cfg)

        ms_events = self.mem.recall(namespace="milestones", limit=10)
        texts = [e["event"] for e in ms_events]
        self.assertEqual(len(ms_events), 2)
        self.assertTrue(any("21 ธ.ค." in t for t in texts))
        self.assertTrue(any("เย็น 22 ธ.ค." in t for t in texts))
        self.assertFalse(any("เช้า 22 ธ.ค." in t for t in texts))

    def test_backward_compat_legacy_state_and_seed_offsets(self):
        """Case 7: Legacy state without offset fields works safely and --seed-offsets populates offsets with 0 API calls."""
        import json

        brain_dir = os.path.join(self.tmp_dir.name, "brain_seed")
        old_ts = time.time() - 7200
        for s_id, line_cnt in (("sess_ok_seed", 5), ("sess_excluded", 10), ("sess_pending", 3)):
            s_dir = os.path.join(brain_dir, s_id)
            logs_dir = os.path.join(s_dir, ".system_generated", "logs")
            os.makedirs(logs_dir, exist_ok=True)
            wt_p = os.path.join(s_dir, "walkthrough.md")
            with open(wt_p, "w", encoding="utf-8") as f:
                f.write(f"# {s_id}\nLegacy artifact content.")
            tx_p = os.path.join(logs_dir, "transcript_full.jsonl")
            with open(tx_p, "w", encoding="utf-8") as f:
                for i in range(line_cnt):
                    f.write(json.dumps({"type": "USER_INPUT", "content": f"{s_id} turn {i}"}) + "\n")
            os.utime(wt_p, (old_ts, old_ts))
            os.utime(tx_p, (old_ts, old_ts))
            os.utime(s_dir, (old_ts, old_ts))

        state_file = os.path.join(self.tmp_dir.name, ".state_seed.json")
        sync.save_session_state(state_file, {
            "sessions": {
                "sess_ok_seed": {"synced_mtime": old_ts, "status": "ok", "updated_at": "2026-12-22T10:00:00"},
                "sess_excluded": {"synced_mtime": old_ts, "status": "ok", "updated_at": "2026-12-22T10:00:00"},
                "sess_pending": {"synced_mtime": 0.0, "status": "pending_cloud_sync", "updated_at": "2026-12-22T10:00:00"},
            },
            "_last_alert_ts": 0.0,
        })

        # Dry-run seed must NOT write to disk
        cfg_dry = sync.SyncConfig(
            brain_dir=brain_dir,
            state_file=state_file,
            seed_offsets=True,
            exclude_sessions=["sess_excluded"],
            dry_run=True,
        )
        with patch("auto_memory_gemma_sync.call_gemma_api") as mock_api:
            dry_res = sync.seed_session_offsets(cfg_dry)
        mock_api.assert_not_called()
        self.assertEqual(dry_res["seeded"], 1)
        self.assertEqual(dry_res["skipped_excluded"], 1)
        self.assertEqual(dry_res["skipped_not_ok"], 1)
        self.assertNotIn("synced_line_count", sync.load_session_state(state_file)["sessions"]["sess_ok_seed"])

        # Real seed writes offsets for ok non-excluded session only
        cfg_seed = sync.SyncConfig(
            brain_dir=brain_dir,
            state_file=state_file,
            seed_offsets=True,
            exclude_sessions=["sess_excluded"],
            dry_run=False,
        )
        with patch("auto_memory_gemma_sync.call_gemma_api") as mock_api:
            res = sync.seed_session_offsets(cfg_seed)
        mock_api.assert_not_called()
        self.assertEqual(res["seeded"], 1)

        after = sync.load_session_state(state_file)["sessions"]
        self.assertEqual(after["sess_ok_seed"]["synced_line_count"], 5)
        self.assertEqual(after["sess_ok_seed"]["synced_transcript_file"], "transcript_full.jsonl")
        self.assertIn("walkthrough.md", after["sess_ok_seed"]["artifact_mtimes"])
        self.assertNotIn("synced_line_count", after["sess_excluded"])
        self.assertNotIn("synced_line_count", after["sess_pending"])

        # Legacy entry without synced_line_count still triggers safe full read on run_sync
        tx_ex = os.path.join(brain_dir, "sess_excluded", ".system_generated", "logs", "transcript_full.jsonl")
        new_ts = time.time() - 3600
        os.utime(tx_ex, (new_ts, new_ts))
        os.utime(os.path.join(brain_dir, "sess_excluded"), (new_ts, new_ts))
        cfg_legacy = sync.SyncConfig(
            brain_dir=brain_dir,
            db_path=self.db_path,
            mtime_file=os.path.join(self.tmp_dir.name, ".mtime_seed"),
            state_file=state_file,
            cooldown_minutes=45.0,
            since_hours=24.0,
        )
        seen = []
        with patch("auto_memory_gemma_sync.load_api_key", return_value="fake_key"), \
             patch("auto_memory_gemma_sync.call_gemma_api", side_effect=lambda p, k: (seen.append(p), ('{"key_values": [], "episodes": []}', None))[1]):
            stats = sync.run_sync(cfg_legacy)
        # sess_excluded (legacy, mtime advanced) is read in full; sess_pending is retried in full
        self.assertEqual(stats.sessions_processed, 2)
        excluded_prompt = next(p for p in seen if "sess_excluded" in p)
        self.assertIn("sess_excluded turn 0", excluded_prompt)
        self.assertIn("sess_excluded turn 9", excluded_prompt)
        self.assertEqual(sync.load_session_state(state_file)["sessions"]["sess_excluded"]["synced_line_count"], 10)

    def test_pro_architect_helium_pricing(self):
        """Verify GeminiBudgetLedger.calculate_cost_usd supports helium standard and flex rates."""
        try:
            from pro_architect import GeminiBudgetLedger
        except ImportError:
            self.skipTest("Optional pro_architect module not included in Core package")

        std = GeminiBudgetLedger.calculate_cost_usd(
            "gemini-helium-high",
            prompt_tokens=2_000_000,
            cached_tokens=1_000_000,
            output_tokens=1_000_000,
            service_tier="standard",
        )
        self.assertAlmostEqual(std, 1.50 + 0.075 + 7.50, places=6)

        flex = GeminiBudgetLedger.calculate_cost_usd(
            "gemini-helium-high",
            prompt_tokens=2_000_000,
            cached_tokens=1_000_000,
            output_tokens=1_000_000,
            service_tier="flex",
        )
        self.assertAlmostEqual(flex, (1.50 + 0.075 + 7.50) * 0.5, places=6)


if __name__ == "__main__":
    unittest.main()
