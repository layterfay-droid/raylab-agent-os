#!/usr/bin/env python3
"""
ollama_pipe.py - Blazing Fast 0-Quota Local LLM Code Offload Client & Pipeline.
Part of Project Catalyst (Phase 3).

Directly communicates with Ollama instances configured via OLLAMA_HOST or cluster_config
using pure Python standard library `urllib.request`. Zero external dependencies.
"""

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Generator, List, Optional, Union

try:
    from catalyst.cluster_config import get_ollama_hosts as _get_ollama_hosts
except ImportError:
    try:
        from cluster_config import get_ollama_hosts as _get_ollama_hosts
    except ImportError:
        def _get_ollama_hosts():
            env_h = os.environ.get("OLLAMA_HOST", "").strip()
            hosts = [h.strip().rstrip("/") for h in env_h.split(",") if h.strip()] if env_h else []
            if "http://127.0.0.1:11434" not in hosts:
                hosts.append("http://127.0.0.1:11434")
            return hosts

DEFAULT_HOSTS = _get_ollama_hosts()
DEFAULT_MODEL = "qwen2.5-coder:7b"
DEFAULT_TTFT_TIMEOUT = 120
DEFAULT_IDLE_TIMEOUT = 60
DEFAULT_TIMEOUT = 120
DEFAULT_CONNECT_TIMEOUT = 5


class OllamaPipeError(Exception):
    """Base exception for OllamaPipe operations."""
    pass


class OllamaPipe:
    """Fast, zero-dependency client for local/remote Ollama instances with auto-failover."""

    def __init__(
        self,
        hosts: Optional[List[str]] = None,
        default_model: str = DEFAULT_MODEL,
        timeout: int = DEFAULT_TTFT_TIMEOUT,
        idle_timeout: int = DEFAULT_IDLE_TIMEOUT,
        connect_timeout: int = DEFAULT_CONNECT_TIMEOUT,
    ):
        if hosts:
            self.hosts = [h.rstrip("/") for h in hosts]
        else:
            env_host = os.environ.get("OLLAMA_HOST")
            configured_hosts = _get_ollama_hosts()
            if env_host:
                env_hosts = [h.strip().rstrip("/") for h in env_host.split(",") if h.strip()]
                self.hosts = env_hosts + [h for h in configured_hosts if h not in env_hosts]
            else:
                self.hosts = list(configured_hosts)

        self.default_model = default_model
        self.timeout = timeout
        self.idle_timeout = idle_timeout
        self.connect_timeout = connect_timeout
        self._active_host: Optional[str] = None

    def _request(
        self,
        endpoint: str,
        payload: Optional[Dict[str, Any]] = None,
        method: str = "POST",
        stream: bool = False,
        timeout_override: Optional[int] = None,
    ) -> Any:
        """Execute HTTP request against hosts with automatic failover."""
        # Prioritize previously active host if known
        host_order = list(self.hosts)
        if self._active_host and self._active_host in host_order:
            host_order.remove(self._active_host)
            host_order.insert(0, self._active_host)

        last_error = None
        data_bytes = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        timeout = timeout_override or self.timeout

        for host in host_order:
            url = f"{host}{endpoint}"
            req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
            try:
                # Use connection/request timeout
                response = urllib.request.urlopen(req, timeout=timeout)
                self._active_host = host
                if stream:
                    return response  # Caller handles reading stream
                with response:
                    raw_data = response.read().decode("utf-8")
                    try:
                        return json.loads(raw_data)
                    except json.JSONDecodeError:
                        return raw_data
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
                last_error = f"Host {host} error: {e}"
                continue

        raise OllamaPipeError(
            f"Failed to connect to any Ollama host ({', '.join(host_order)}). Last error: {last_error}"
        )

    def list_models(self) -> List[Dict[str, Any]]:
        """List all available models on the active Ollama host."""
        data = self._request("/api/tags", method="GET", timeout_override=self.connect_timeout)
        if isinstance(data, dict):
            return data.get("models", [])
        return []

    def check_health(self) -> Dict[str, Any]:
        """Perform health check on configured Ollama endpoints."""
        results = []
        best_host = None
        for host in self.hosts:
            url = f"{host}/api/version"
            start_t = time.time()
            try:
                req = urllib.request.Request(url, method="GET")
                with urllib.request.urlopen(req, timeout=self.connect_timeout) as resp:
                    latency = round((time.time() - start_t) * 1000, 2)
                    vdata = json.loads(resp.read().decode("utf-8"))
                    version = vdata.get("version", "unknown")
                    results.append({
                        "host": host,
                        "status": "online",
                        "latency_ms": latency,
                        "version": version
                    })
                    if best_host is None:
                        best_host = host
            except Exception as e:
                results.append({
                    "host": host,
                    "status": "offline",
                    "latency_ms": None,
                    "error": str(e)
                })

        online_count = sum(1 for r in results if r["status"] == "online")
        return {
            "healthy": online_count > 0,
            "active_host": best_host,
            "hosts": results
        }

    def query(
        self,
        prompt: str,
        model: Optional[str] = None,
        system: Optional[str] = None,
        stream: bool = False,
        images: Optional[List[str]] = None,
        options: Optional[Dict[str, Any]] = None,
        format_json: bool = False,
    ) -> Union[str, Generator[str, None, None]]:
        """
        Send generation query to Ollama.
        If stream=True, returns a generator of response chunks.
        If stream=False, returns the complete generated string.
        """
        target_model = model or self.default_model
        payload: Dict[str, Any] = {
            "model": target_model,
            "prompt": prompt,
            "stream": stream
        }

        if system:
            payload["system"] = system
        if format_json:
            payload["format"] = "json"
        if options:
            payload["options"] = options

        if images:
            b64_images = []
            for img in images:
                if os.path.isfile(img):
                    with open(img, "rb") as img_file:
                        b64_images.append(base64.b64encode(img_file.read()).decode("utf-8"))
                else:
                    b64_images.append(img)
            payload["images"] = b64_images

        if stream:
            payload["stream"] = True
            return self._stream_generator(payload)
        else:
            # Force streaming accumulator underneath to avoid wall-clock socket timeouts during long generations
            payload["stream"] = True
            tokens = []
            for tok in self._stream_generator(payload):
                tokens.append(tok)
            return "".join(tokens)

    def _stream_generator(self, payload: Dict[str, Any], idle_timeout: Optional[int] = None) -> Generator[str, None, None]:
        """Yield tokens from Ollama streaming endpoint with idle timeout protection."""
        resp = self._request("/api/generate", payload=payload, method="POST", stream=True)
        effective_idle = idle_timeout or self.idle_timeout
        sock = getattr(getattr(resp, "fp", None), "raw", None)
        if sock and hasattr(sock, "_sock") and hasattr(sock._sock, "settimeout"):
            sock._sock.settimeout(effective_idle)
        try:
            for line in resp:
                line_str = line.decode("utf-8").strip()
                if not line_str:
                    continue
                try:
                    chunk = json.loads(line_str)
                    token = chunk.get("response", "")
                    if token:
                        yield token
                    if chunk.get("done", False):
                        break
                except json.JSONDecodeError:
                    continue
        except (TimeoutError, OSError) as e:
            raise OllamaPipeError(f"Ollama stream timed out after {effective_idle}s of inactivity (Idle Timeout): {e}")
        finally:
            resp.close()


def query_ollama(
    prompt: str,
    model: str = DEFAULT_MODEL,
    system: Optional[str] = None,
    hosts: Optional[List[str]] = None,
    timeout: int = DEFAULT_TTFT_TIMEOUT,
    idle_timeout: int = DEFAULT_IDLE_TIMEOUT,
    stream: bool = False,
    images: Optional[List[str]] = None,
) -> Union[str, Generator[str, None, None]]:
    """Helper function to execute Ollama query directly."""
    client = OllamaPipe(hosts=hosts, default_model=model, timeout=timeout, idle_timeout=idle_timeout)
    return client.query(prompt=prompt, model=model, system=system, stream=stream, images=images)


def list_models(hosts: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Helper function to list models."""
    client = OllamaPipe(hosts=hosts)
    return client.list_models()


def check_health(hosts: Optional[List[str]] = None) -> Dict[str, Any]:
    """Helper function to check health."""
    client = OllamaPipe(hosts=hosts)
    return client.check_health()


def main() -> int:
    # Auto-route direct queries to 'query' subcommand if not list/check/help
    if len(sys.argv) > 1 and sys.argv[1] not in ["list", "check", "query", "-h", "--help"]:
        sys.argv.insert(1, "query")

    parser = argparse.ArgumentParser(
        description="ollama_pipe.py - Blazing fast 0-quota local LLM pipeline (Project Catalyst Phase 3)"
    )
    subparsers = parser.add_subparsers(dest="subcommand", help="Subcommand to execute")

    # Command: list
    subparsers.add_parser("list", help="List available models on the active Ollama host")

    # Command: check
    subparsers.add_parser("check", help="Check health and latency of Ollama hosts")

    # Command: query
    query_parser = subparsers.add_parser("query", help="Query Ollama model with streaming and idle timeout")

    for p in [query_parser, parser]:
        p.add_argument("prompt_pos", nargs="*", help="Prompt text")
        p.add_argument("--prompt", "-p", type=str, help="Prompt text")
        p.add_argument("--model", "-m", type=str, default=DEFAULT_MODEL, help=f"Ollama model name (default: {DEFAULT_MODEL})")
        p.add_argument("--system", "-s", type=str, help="System instructions")
        p.add_argument("--input", "-i", type=str, help="Input context file to prepend to prompt")
        p.add_argument("--output", "-o", type=str, help="Output file to write generated code/response")
        p.add_argument("--image", type=str, help="Image file path for vision models")
        p.add_argument("--host", type=str, help="Custom Ollama host (e.g. http://192.0.2.10:11434)")
        p.add_argument("--timeout", "-t", type=int, default=DEFAULT_TIMEOUT, help=f"Timeout in seconds (default: {DEFAULT_TIMEOUT})")
        p.add_argument("--idle-timeout", type=int, default=DEFAULT_IDLE_TIMEOUT, help=f"Inter-chunk idle timeout in seconds (default: {DEFAULT_IDLE_TIMEOUT})")
        p.add_argument("--stream", action="store_true", help="Stream response tokens in real-time")
        p.add_argument("--raw", "-r", action="store_true", help="Output raw generated text without any extra headers")
        p.add_argument("--json", action="store_true", help="Output structured JSON")

    args = parser.parse_args()

    hosts = [args.host] if args.host else None
    client = OllamaPipe(hosts=hosts, default_model=args.model, timeout=args.timeout, idle_timeout=args.idle_timeout)

    if args.subcommand == "list":
        try:
            models = client.list_models()
            if args.json:
                print(json.dumps(models, indent=2))
                return 0
            print(f"[*] Available models on {client._active_host or 'active host'}:")
            for m in models:
                name = m.get("name", "unknown")
                size_gb = round(m.get("size", 0) / (1024 ** 3), 2)
                modified = m.get("modified_at", "")[:10]
                print(f"  - {name:<30} ({size_gb:>5.2f} GB)  [modified: {modified}]")
            return 0
        except Exception as e:
            print(f"[!] Error listing models: {e}", file=sys.stderr)
            return 1

    elif args.subcommand == "check":
        health = client.check_health()
        if args.json:
            print(json.dumps(health, indent=2))
            return 0 if health["healthy"] else 1
        print("=== Ollama Host Health Check ===")
        for h in health["hosts"]:
            status_symbol = "🟢" if h["status"] == "online" else "🔴"
            latency = f"{h['latency_ms']}ms" if h.get("latency_ms") is not None else "N/A"
            extra = f"version: {h.get('version')}" if h["status"] == "online" else f"error: {h.get('error')}"
            print(f"{status_symbol} {h['host']:<32} | {h['status']:<7} | Latency: {latency:<8} | {extra}")
        print(f"Active Primary Host: {health.get('active_host') or 'None'}")
        return 0 if health["healthy"] else 1

    # Query Execution
    prompt_parts = []
    if args.input:
        if not os.path.exists(args.input):
            print(f"[!] Input file not found: {args.input}", file=sys.stderr)
            return 1
        with open(args.input, "r", encoding="utf-8") as f:
            prompt_parts.append(f"Context from {args.input}:\n```\n{f.read()}\n```\n")

    if args.prompt:
        prompt_parts.append(args.prompt)
    elif args.prompt_pos:
        prompt_parts.append(" ".join(args.prompt_pos))
    elif not sys.stdin.isatty():
        # Read from pipe stdin
        stdin_content = sys.stdin.read().strip()
        if stdin_content:
            prompt_parts.append(stdin_content)

    full_prompt = "\n".join(prompt_parts).strip()
    if not full_prompt:
        parser.print_help()
        return 1

    images = [args.image] if args.image else None

    try:
        if args.stream and not args.output:
            if not args.raw:
                print(f"[*] Querying {args.model} (streaming)...", file=sys.stderr)
            for token in client.query(
                prompt=full_prompt,
                model=args.model,
                system=args.system,
                stream=True,
                images=images,
                format_json=args.json,
            ):
                sys.stdout.write(token)
                sys.stdout.flush()
            if not args.raw:
                sys.stdout.write("\n")
            return 0
        else:
            if not args.raw and not args.json:
                print(f"[*] Querying {args.model} via Ollama...", file=sys.stderr)
            response_text = client.query(
                prompt=full_prompt,
                model=args.model,
                system=args.system,
                stream=False,
                images=images,
                format_json=args.json,
            )

            if args.output:
                with open(args.output, "w", encoding="utf-8") as out_f:
                    out_f.write(response_text)
                if not args.raw:
                    print(f"[+] Output written to {args.output}", file=sys.stderr)
            else:
                if args.json:
                    try:
                        parsed = json.loads(response_text)
                        print(json.dumps(parsed, indent=2))
                    except Exception:
                        print(response_text)
                else:
                    if not args.raw:
                        print("\n--- Ollama Response ---")
                    print(response_text)
                    if not args.raw:
                        print("-----------------------")
            return 0

    except OllamaPipeError as e:
        print(f"[!] OllamaPipe Error: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"[!] Unexpected Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
