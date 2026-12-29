#!/usr/bin/env python3

import urllib.request
import json
import re
import shutil
import tarfile
import subprocess
import argparse
import sys
import os
import pwd
import pathlib
import gzip
import io
import tempfile
import time

ANTIGRAVITY_DOWNLOAD_PAGE = 'https://antigravity.google/download'
ANTIGRAVITY_HUB_MANIFEST_URL = 'https://antigravity-hub-auto-updater-974169037036.us-central1.run.app/manifest/latest-x64-linux.yml'
ANTIGRAVITY_CLI_MANIFEST_URL = 'https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json'
NTFY_SERVER = os.environ.get('NTFY_SERVER', 'https://ntfy.sh').rstrip('/')
NTFY_TOPIC = os.environ.get('NTFY_TOPIC', '').strip()
NTFY_URL = f'{NTFY_SERVER}/{NTFY_TOPIC}' if NTFY_TOPIC else ''
DEFAULT_INSTALL_DIR = '/opt/antigravity'
APP_DIR_NAME = 'Antigravity-x64'
HUB_SYMLINK_PATH = '/usr/local/bin/antigravity'
HUB_BINARY_CANDIDATES = ('antigravity-app', 'antigravity')
CLI_BINARY_CANDIDATES = ('antigravity', 'agy')
VERSION_FILE_NAME = '.antigravity-linux-version'
SOURCE_URL_FILE_NAME = '.antigravity-linux-source-url'
BACKUP_SUFFIX = '.bak_prev'
UPDATE_STATE_FILE = os.environ.get(
    'ANTIGRAVITY_UPDATE_STATE_FILE',
    str(pathlib.Path.home() / '.gemini' / 'scripts' / 'catalyst' / 'data' / 'last_notified_update.json'),
)


def parse_semver(v: str) -> tuple:
    """Parse a semantic version string into a 3-tuple of integers."""
    nums = [int(x) for x in re.findall(r'\d+', str(v))[:3]]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)

def fetch_url(url: str, timeout: int = 15) -> bytes:
    """Fetch the content of a URL with gzip decompression and standard headers."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept-Encoding": "gzip, deflate",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        content = response.read()
        if response.info().get("Content-Encoding") == "gzip":
            content = gzip.decompress(content)
        return content

def get_upstream_hub_info() -> dict:
    """Fetch upstream hub version & download URL via primary scrape or fallback manifest."""
    try:
        data = fetch_url(ANTIGRAVITY_DOWNLOAD_PAGE, timeout=15)
        text = data.decode("utf-8", errors="ignore")
        m = re.search(
            r"https://storage\.googleapis\.com/antigravity-public/antigravity-hub/([0-9]+\.[0-9]+\.[0-9]+-[0-9]+)/linux-x64/Antigravity\.tar\.gz",
            text,
        )
        if m:
            return {
                "version": m.group(1),
                "url": m.group(0),
                "source": "primary_scrape",
            }
    except Exception:
        pass

    try:
        data = fetch_url(ANTIGRAVITY_HUB_MANIFEST_URL, timeout=15)
        text = data.decode("utf-8", errors="ignore")
        vm = re.search(r"version:\s*([0-9]+\.[0-9]+\.[0-9]+[^\s]*)", text)
        um = re.search(r"url:\s*(https://storage\.googleapis\.com/antigravity-public/antigravity-hub/[^\s]+Antigravity\.(?:tar\.gz|AppImage|deb))", text)
        if not um:
            um = re.search(r"url:\s*(https://\S+)", text)
        if vm and um:
            return {
                "version": vm.group(1),
                "url": um.group(1),
                "source": "fallback_manifest",
            }
    except Exception:
        pass

    return {}

def get_upstream_cli_info() -> dict:
    """Fetch and parse upstream CLI manifest JSON."""
    try:
        data = fetch_url(ANTIGRAVITY_CLI_MANIFEST_URL, timeout=15)
        parsed = json.loads(data.decode("utf-8"))
        return {
            "version": parsed.get("version", "0.0.0"),
            "url": parsed.get("url"),
            "sha512": parsed.get("sha512"),
            "source": "cli_manifest",
        }
    except Exception:
        return {}

def get_local_hub_info(install_dir: str = DEFAULT_INSTALL_DIR) -> dict:
    """Read local hub version from installation directory, defaulting to '0.0.0'."""
    version_file = os.path.join(install_dir, VERSION_FILE_NAME)
    source_url_file = os.path.join(install_dir, SOURCE_URL_FILE_NAME)
    version = "0.0.0"
    source_url = ""
    if os.path.exists(version_file):
        try:
            with open(version_file, "r", encoding="utf-8") as f:
                content = f.read().strip()
                if content:
                    version = content
        except Exception:
            pass
    if os.path.exists(source_url_file):
        try:
            with open(source_url_file, "r", encoding="utf-8") as f:
                source_url = f.read().strip()
        except Exception:
            pass
    return {"version": version, "source_url": source_url, "path": install_dir}

def _read_cli_version(path: str) -> str:
    """Helper to execute binary with --version and parse semantic version."""
    if not (os.path.exists(path) and os.access(path, os.X_OK)):
        return ""
    try:
        res = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=25)
        if res.returncode != 0:
            return ""
        ver_line = res.stdout.strip().splitlines()[0] if res.stdout.strip() else ""
        m = re.search(r"(\d+\.\d+\.\d+[^\s]*)", ver_line)
        return m.group(1) if m else ""
    except subprocess.TimeoutExpired:
        sys.stderr.write(f"Warning: Timed out reading CLI version from {path} after 25s\n")
        return ""
    except Exception:
        return ""

def get_local_cli_info(real_home: str = None) -> dict:
    """Retrieve local CLI version from ~/.local/bin/agy or PATH, defaulting to '0.0.0'."""
    candidate_paths = []
    if real_home:
        candidate_paths.append(os.path.join(real_home, ".local", "bin", "agy"))
    candidate_paths.append(os.path.expanduser("~/.local/bin/agy"))
    which_agy = shutil.which("agy")
    if which_agy:
        candidate_paths.append(which_agy)

    candidate_paths = list(dict.fromkeys(candidate_paths))
    found_existing_binary = None

    for path in candidate_paths:
        if os.path.exists(path) and os.access(path, os.X_OK) and not found_existing_binary:
            found_existing_binary = path
        ver = _read_cli_version(path)
        if ver:
            return {"version": ver, "path": path, "error": ""}

    if found_existing_binary:
        return {
            "version": "0.0.0",
            "path": found_existing_binary,
            "error": f"Failed to read CLI version from existing binary: {found_existing_binary}",
        }
    return {"version": "0.0.0", "path": candidate_paths[0] if candidate_paths else "agy", "error": ""}

def get_real_user_info() -> tuple:
    """Retrieve the real non-root user tuple: (username, uid, gid, home_dir)."""
    sudo_user = os.environ.get("SUDO_USER")
    if sudo_user and sudo_user != "root":
        try:
            pw = pwd.getpwnam(sudo_user)
            return (pw.pw_name, pw.pw_uid, pw.pw_gid, pw.pw_dir)
        except KeyError:
            pass

    pw = pwd.getpwuid(os.getuid())
    return (pw.pw_name, pw.pw_uid, pw.pw_gid, pw.pw_dir)

def send_ntfy_alert(title: str, message: str, tags: list = None) -> bool:
    """Send mobile push alert via ntfy.sh when NTFY_TOPIC is configured."""
    if not NTFY_TOPIC:
        return False
    url = NTFY_SERVER
    payload = {
        "topic": NTFY_TOPIC,
        "title": title,
        "message": message,
        "tags": tags or ["package", "rocket"],
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status == 200
    except Exception as e:
        sys.stderr.write(f"Warning: Failed to send ntfy alert: {e}\n")
        return False

def _try_agent_memory_cmd(key: str, val: str, script_path: str, db_path: str) -> bool:
    """Attempt syncing via agent_memory.py or CLI binary."""
    if os.path.exists(script_path) and os.path.exists(db_path):
        try:
            res = subprocess.run(
                [sys.executable, script_path, "--db-path", db_path, "set", key, str(val), "-n", "project_status"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode == 0:
                return True
        except Exception:
            pass

    if shutil.which("agent-memory"):
        try:
            res = subprocess.run(
                ["agent-memory", "set", key, str(val), "-n", "project_status"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode == 0:
                return True
        except Exception:
            pass
    return False

def _try_sqlite_sync(key: str, val: str, db_path: str) -> bool:
    """Fallback to direct SQLite write into memory_kv table."""
    if not os.path.exists(db_path):
        return False
    try:
        import sqlite3
        now = time.time()
        conn = sqlite3.connect(db_path, timeout=10.0)
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO memory_kv (namespace, key, value, value_type, created_at, updated_at)
                    VALUES ('project_status', ?, ?, 'string', ?, ?)
                    ON CONFLICT(namespace, key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (key, str(val), now, now),
                )
            return True
        finally:
            conn.close()
    except Exception:
        return False

def _sync_memory_entry(key: str, val: str, script_path: str, db_path: str) -> bool:
    """Helper to sync a single key to memory store via command or SQLite fallback."""
    return _try_agent_memory_cmd(key, val, script_path, db_path) or _try_sqlite_sync(key, val, db_path)

def sync_central_memory(hub_ver: str, cli_ver: str, real_home: str = None) -> bool:
    """Update Central Memory key antigravity_version and antigravity_cli_version under project_status."""
    if not real_home:
        real_home = str(pathlib.Path.home())
    db_path = os.path.join(real_home, ".gemini", "scripts", "catalyst", "data", "memory.db")
    script_path = os.path.join(real_home, ".gemini", "scripts", "catalyst", "agent_memory.py")

    success = True
    entries = [("antigravity_version", hub_ver), ("antigravity_cli_version", cli_ver)]
    for key, val in entries:
        if val and val != "0.0.0":
            if not _sync_memory_entry(key, val, script_path, db_path):
                success = False
    return success

def _harden_sandbox(extracted_dir: str, quiet: bool = False) -> None:
    """Apply root:root and chmod 4755 to chrome-sandbox."""
    sandbox_path = os.path.join(extracted_dir, "chrome-sandbox")
    if os.path.exists(sandbox_path):
        if not quiet:
            print("[*] Applying security hardening: root:root chmod 4755 to chrome-sandbox...")
        os.chown(sandbox_path, 0, 0)
        os.chmod(sandbox_path, 0o4755)

def _rotate_hub_inodes(extracted_dir: str, quiet: bool = False) -> None:
    """Safely rotate active install directory to backup and swap new dir."""
    dest_dir = os.path.join(DEFAULT_INSTALL_DIR, APP_DIR_NAME)
    backup_dir = dest_dir + BACKUP_SUFFIX
    os.makedirs(DEFAULT_INSTALL_DIR, exist_ok=True)
    if os.path.exists(backup_dir):
        if not quiet:
            print(f"[*] Removing stale backup at {backup_dir}...")
        shutil.rmtree(backup_dir, ignore_errors=True)
    if os.path.exists(dest_dir):
        if not quiet:
            print(f"[*] Rotating {dest_dir} -> {backup_dir}...")
        os.rename(dest_dir, backup_dir)
    if not quiet:
        print(f"[*] Deploying new Hub to {dest_dir}...")
    shutil.move(extracted_dir, dest_dir)

def _ensure_hub_symlink(
    install_dir: str = DEFAULT_INSTALL_DIR,
    symlink_path: str = HUB_SYMLINK_PATH,
    quiet: bool = False,
) -> str:
    """Ensure /usr/local/bin/antigravity points to the active Hub executable."""
    dest_dir = os.path.join(install_dir, APP_DIR_NAME)
    if not os.path.isdir(dest_dir):
        return ""

    target_bin = ""
    for candidate_name in HUB_BINARY_CANDIDATES:
        candidate_path = os.path.join(dest_dir, candidate_name)
        if os.path.isfile(candidate_path) and os.access(candidate_path, os.X_OK):
            target_bin = candidate_path
            break

    if not target_bin:
        return ""

    if os.path.islink(symlink_path) and os.readlink(symlink_path) == target_bin:
        return target_bin

    if os.path.isdir(symlink_path) and not os.path.islink(symlink_path):
        sys.stderr.write(f"Warning: {symlink_path} is a directory; skipping symlink update.\n")
        return ""

    symlink_dir = os.path.dirname(symlink_path)
    os.makedirs(symlink_dir, exist_ok=True)
    tmp_link = f"{symlink_path}.tmp.{os.getpid()}"
    if os.path.lexists(tmp_link):
        os.unlink(tmp_link)
    os.symlink(target_bin, tmp_link)
    os.replace(tmp_link, symlink_path)
    if not quiet:
        print(f"[*] Updated Hub launcher symlink: {symlink_path} -> {target_bin}", flush=True)
    return target_bin

def _write_hub_metadata(version: str, download_url: str) -> None:
    """Write version and source URL files to install directory."""
    version_file = os.path.join(DEFAULT_INSTALL_DIR, VERSION_FILE_NAME)
    source_url_file = os.path.join(DEFAULT_INSTALL_DIR, SOURCE_URL_FILE_NAME)
    clean_version = version.split("-")[0] if "-" in version else version
    with open(version_file, "w", encoding="utf-8") as f:
        f.write(clean_version + "\n")
    with open(source_url_file, "w", encoding="utf-8") as f:
        f.write(download_url + "\n")

def _download_stream(resp, f_out, desc: str = "Downloading", quiet: bool = False) -> None:
    """Download stream in chunks and print real-time progress percentage."""
    total_size = resp.getheader("Content-Length")
    total_size = int(total_size) if total_size and total_size.isdigit() else None

    downloaded = 0
    chunk_size = 1024 * 512  # 512 KB chunks
    start_time = time.time()
    last_print_time = 0.0

    while True:
        chunk = resp.read(chunk_size)
        if not chunk:
            break
        f_out.write(chunk)
        downloaded += len(chunk)

        now = time.time()
        if not quiet and (now - last_print_time >= 0.5 or (total_size and downloaded >= total_size)):
            last_print_time = now
            elapsed = max(now - start_time, 0.001)
            speed_mb = (downloaded / (1024 * 1024)) / elapsed
            mb_downloaded = downloaded / (1024 * 1024)
            if total_size:
                mb_total = total_size / (1024 * 1024)
                percent = (downloaded / total_size) * 100.0
                print(f"[*] {desc}: {mb_downloaded:.1f}/{mb_total:.1f} MB ({percent:.1f}%) [{speed_mb:.1f} MB/s]", flush=True)
            else:
                print(f"[*] {desc}: {mb_downloaded:.1f} MB [{speed_mb:.1f} MB/s]", flush=True)

    if not quiet and total_size:
        print(f"[+] {desc} complete: {downloaded / (1024 * 1024):.1f} MB downloaded.", flush=True)

def deploy_hub(hub_info: dict, staging_root: str, dry_run: bool = False, quiet: bool = False) -> None:
    """Download, harden sandbox, rotate inodes, and deploy Antigravity Desktop Hub."""
    download_url = hub_info.get("url")
    version = hub_info.get("version", "unknown")
    if not download_url:
        raise ValueError("Missing download URL for Hub deployment")

    tar_path = os.path.join(staging_root, "Antigravity.tar.gz")
    dest_dir = os.path.join(DEFAULT_INSTALL_DIR, APP_DIR_NAME)
    backup_dir = dest_dir + BACKUP_SUFFIX

    if dry_run:
        if not quiet:
            print(f"[DRY-RUN] [Hub] Would download: {download_url} -> {tar_path}", flush=True)
            print(f"[DRY-RUN] [Hub] Would extract {tar_path} into {staging_root}", flush=True)
            print("[DRY-RUN] [Hub] Would harden sandbox: chown 0:0 and chmod 0o4755 on chrome-sandbox", flush=True)
            print(f"[DRY-RUN] [Hub] Would rotate inode: {dest_dir} -> {backup_dir}", flush=True)
            print(f"[DRY-RUN] [Hub] Would ensure launcher symlink {HUB_SYMLINK_PATH} points to active binary in {dest_dir}", flush=True)
            print(f"[DRY-RUN] [Hub] Would write metadata files in {DEFAULT_INSTALL_DIR}", flush=True)
        return

    if not quiet:
        print(f"[*] Downloading Antigravity Hub {version}...", flush=True)
    req = urllib.request.Request(download_url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"})
    with urllib.request.urlopen(req, timeout=300) as resp, open(tar_path, "wb") as f_out:
        _download_stream(resp, f_out, desc="Hub Download", quiet=quiet)

    if not quiet:
        print("[*] Extracting Hub archive...", flush=True)
    with tarfile.open(tar_path, "r:gz") as tar:
        tar.extractall(path=staging_root)

    extracted_dir = os.path.join(staging_root, APP_DIR_NAME)
    if not os.path.exists(extracted_dir):
        extracted_dir = staging_root

    _harden_sandbox(extracted_dir, quiet=quiet)
    _rotate_hub_inodes(extracted_dir, quiet=quiet)
    _ensure_hub_symlink(DEFAULT_INSTALL_DIR, HUB_SYMLINK_PATH, quiet=quiet)
    _write_hub_metadata(version, download_url)

    if not quiet:
        print(f"[+] Antigravity Hub successfully updated to {version.split('-')[0]}!", flush=True)

def _install_cli_binary(extracted_bin: str, dest_path: str, uid: int, gid: int, quiet: bool = False) -> None:
    """Atomically install binary, setting real-user ownership and executable permissions."""
    dest_dir = os.path.dirname(dest_path) or "."
    if not os.path.exists(dest_dir):
        os.makedirs(dest_dir, exist_ok=True)
        try:
            os.chown(dest_dir, uid, gid)
        except PermissionError:
            pass

    if not quiet:
        print(f"[*] Installing CLI binary to {dest_path}...", flush=True)
    dest_name = os.path.basename(dest_path)
    tmp_path = os.path.join(dest_dir, f".{dest_name}.tmp.{os.getpid()}")
    try:
        if os.path.lexists(tmp_path):
            os.unlink(tmp_path)
        shutil.copy2(extracted_bin, tmp_path)
        os.chown(tmp_path, uid, gid)
        os.chmod(tmp_path, 0o755)
        os.replace(tmp_path, dest_path)
    except Exception:
        if os.path.lexists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise

def _resolve_cli_archive_member(tar: tarfile.TarFile):
    """Locate the CLI executable member inside a downloaded archive."""
    members = [m for m in tar.getmembers() if m.isfile()]
    by_name = {m.name.lstrip("./"): m for m in members}
    for candidate in CLI_BINARY_CANDIDATES:
        if candidate in by_name:
            return by_name[candidate]
    for candidate in CLI_BINARY_CANDIDATES:
        for m in members:
            if os.path.basename(m.name) == candidate:
                return m
    return None

def deploy_cli(cli_info: dict, staging_root: str, user_info: tuple, dry_run: bool = False, quiet: bool = False) -> None:
    """Download, extract, and deploy CLI with real-user ownership and permissions."""
    download_url = cli_info.get("url")
    version = cli_info.get("version", "unknown")
    if not download_url:
        raise ValueError("Missing download URL for CLI deployment")

    username, uid, gid, home_dir = user_info
    dest_path = os.path.join(home_dir, ".local", "bin", "agy")
    cli_tar_path = os.path.join(staging_root, "cli_linux_x64.tar.gz")

    if dry_run:
        if not quiet:
            print(f"[DRY-RUN] [CLI] Would download: {download_url} -> {cli_tar_path}", flush=True)
            candidates = " or ".join(repr(c) for c in CLI_BINARY_CANDIDATES)
            print(f"[DRY-RUN] [CLI] Would extract binary {candidates} from archive", flush=True)
            print(f"[DRY-RUN] [CLI] Would write binary to: {dest_path}", flush=True)
            print(f"[DRY-RUN] [CLI] Would apply permissions: chown {uid}:{gid} and chmod 0o755 on {dest_path}", flush=True)
        return

    if not quiet:
        print(f"[*] Downloading Antigravity CLI {version}...", flush=True)
    req = urllib.request.Request(download_url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(cli_tar_path, "wb") as f_out:
        _download_stream(resp, f_out, desc="CLI Download", quiet=quiet)

    if not quiet:
        print("[*] Extracting CLI binary...")
    with tarfile.open(cli_tar_path, "r:gz") as tar:
        member = _resolve_cli_archive_member(tar)
        if member is None:
            available = [m.name for m in tar.getmembers()[:10]]
            raise FileNotFoundError(
                f"CLI binary ({', '.join(CLI_BINARY_CANDIDATES)}) not found in archive; members={available}"
            )
        extracted_bin = os.path.join(staging_root, os.path.basename(member.name))
        src_stream = tar.extractfile(member)
        if src_stream is None:
            raise FileNotFoundError(f"Unable to read CLI binary member '{member.name}' from archive")
        with src_stream, open(extracted_bin, "wb") as dst_stream:
            shutil.copyfileobj(src_stream, dst_stream)

    _install_cli_binary(extracted_bin, dest_path, uid, gid, quiet=quiet)

    if not quiet:
        print(f"[+] Antigravity CLI successfully updated to {version} (owned by {username}:{gid})!")

def _print_version_status(user_info: tuple, status: dict) -> None:
    """Print formatted summary of current vs upstream versions."""
    username, uid, gid, home_dir = user_info
    print("=== Google Antigravity Version Status ===")
    print(f"  Target User: {username} (uid={uid}, gid={gid}, home={home_dir})")
    hub_status = "Update available" if status["hub_up"] else "Up to date"
    cli_status = "Update available" if status["cli_up"] else "Up to date"
    print(f"  Desktop Hub: Local = {status['local_hub']} | Upstream = {status['upstream_hub']['version']} ({hub_status})")
    print(f"  CLI Tool   : Local = {status['local_cli']} | Upstream = {status['upstream_cli']['version']} ({cli_status})")
    print("=========================================")

def _execute_deployment(args: argparse.Namespace, plan: dict) -> None:
    """Execute live or simulated deployment in temporary staging directory."""
    user_info = plan["user_info"]
    home_dir = user_info[3]
    staging_root = tempfile.mkdtemp(prefix="antigravity-staging-")
    try:
        if plan["hub_up"] or args.force:
            deploy_hub(plan["upstream_hub"], staging_root, dry_run=args.dry_run, quiet=args.quiet)

        if plan["cli_up"] or args.force:
            deploy_cli(plan["upstream_cli"], staging_root, user_info, dry_run=args.dry_run, quiet=args.quiet)

        if not args.dry_run:
            sync_central_memory(plan["upstream_hub"]["version"], plan["upstream_cli"]["version"], real_home=home_dir)
            if args.notify:
                clean_hub = plan["upstream_hub"]["version"].split("-")[0]
                send_ntfy_alert(
                    "Antigravity Updated",
                    f"Updated to Hub {clean_hub} and CLI {plan['upstream_cli']['version']} on host {os.uname().nodename}.",
                    tags=["rocket", "package"],
                )
        elif not args.quiet:
            print("[DRY-RUN] Staging, hardening, inode rotation, and bipartition guards simulated successfully.")
    finally:
        if os.path.exists(staging_root):
            shutil.rmtree(staging_root, ignore_errors=True)

def _parse_cli_arguments() -> argparse.Namespace:
    """Parse command line arguments for updater utility."""
    parser = argparse.ArgumentParser(
        description="Google Antigravity Automated Live Update Utility",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--check", action="store_true", help="Check for updates without installing (exit 0: up to date, exit 2: update available)")
    parser.add_argument("--dry-run", action="store_true", help="Simulate update process without writing any files")
    parser.add_argument("--force", action="store_true", help="Force re-download and re-installation even if already up to date")
    parser.add_argument("--notify", action="store_true", help="Send push notification via NTFY_TOPIC upon completion")
    parser.add_argument("--quiet", action="store_true", help="Suppress non-error stdout messages")
    return parser.parse_args()

def _check_privileges(args: argparse.Namespace) -> bool:
    """Ensure root privileges are present when live deployment is required."""
    if not args.check and not args.dry_run and os.geteuid() != 0:
        sys.stderr.write("Error: Safe live deployment requires root privileges. Please run with sudo.\n")
        return False
    return True

def _clear_update_state() -> None:
    """Clear last notified update state file if present."""
    if os.path.exists(UPDATE_STATE_FILE):
        try:
            os.remove(UPDATE_STATE_FILE)
        except OSError:
            pass

def _is_already_notified(hub_ver: str, cli_ver: str) -> bool:
    """Check if the upstream version combination was already notified to the user."""
    if not os.path.exists(UPDATE_STATE_FILE):
        return False
    try:
        with open(UPDATE_STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
        return (state.get("hub_version") == hub_ver and state.get("cli_version") == cli_ver)
    except Exception:
        return False

def _save_update_state(hub_ver: str, cli_ver: str) -> None:
    """Persist the notified upstream versions to avoid duplicate alerts."""
    try:
        os.makedirs(os.path.dirname(UPDATE_STATE_FILE), exist_ok=True)
        state_data = {
            "hub_version": hub_ver,
            "cli_version": cli_ver,
            "notified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        with open(UPDATE_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state_data, f, indent=2)
    except Exception as e:
        sys.stderr.write(f"Warning: Failed to save update state file: {e}\n")

def _compose_update_message(plan: dict, hub_ver: str, cli_ver: str) -> str:
    """Build Thai localization alert message detailing available components."""
    bullets = []
    if plan.get("hub_up"):
        clean_hub = hub_ver.split("-")[0]
        bullets.append(f"• Desktop Hub: {plan['local_hub']} ➔ {clean_hub}")
    if plan.get("cli_up"):
        bullets.append(f"• CLI Tool: {plan['local_cli']} ➔ {cli_ver}")

    lines = [
        "ตรวจพบการอัปเดตใหม่พร้อมติดตั้ง:",
        *bullets,
        "พร้อมให้อัปเดตแล้ว สามารถเปิด Antigravity Updater เพื่ออัปเดตได้เลย",
    ]
    return "\n".join(lines)

def _notify_available_update(plan: dict, quiet: bool = False) -> None:
    """Send anti-spam desktop/mobile notification when an update is available."""
    hub_ver = plan["upstream_hub"].get("version", "")
    cli_ver = plan["upstream_cli"].get("version", "")

    if _is_already_notified(hub_ver, cli_ver):
        if not quiet:
            print("[i] Update already notified to user (anti-spam suppressed).")
        return

    message = _compose_update_message(plan, hub_ver, cli_ver)
    send_ntfy_alert("🔔 ตรวจพบ Antigravity เวอร์ชันใหม่!", message, tags=["bell", "package"])
    _save_update_state(hub_ver, cli_ver)

def _handle_check_mode(args: argparse.Namespace, plan: dict) -> int:
    """Process check mode with notification dispatch and status reporting."""
    any_up = plan["any_up"]
    if any_up and args.notify:
        _notify_available_update(plan, quiet=args.quiet)
    elif not any_up:
        _clear_update_state()

    if not args.quiet:
        print("[!] Update is available." if any_up else "[+] All Antigravity components are up to date.")
    return 2 if any_up else 0

def _process_updates(args: argparse.Namespace, plan: dict) -> int:
    """Handle check, idle, and deployment actions based on version comparison plan."""
    if args.check:
        return _handle_check_mode(args, plan)

    if not plan["any_up"] and not args.force:
        if not args.dry_run and os.geteuid() == 0:
            _ensure_hub_symlink(DEFAULT_INSTALL_DIR, HUB_SYMLINK_PATH, quiet=args.quiet)
        if not args.quiet:
            print("[+] All Antigravity components are up to date. Nothing to do. (Use --force to reinstall)")
        if args.notify:
            send_ntfy_alert(
                "Antigravity Up to Date",
                f"Hub: {plan['local_hub']}, CLI: {plan['local_cli']} are up to date.",
                tags=["white_check_mark"],
            )
        return 0

    _execute_deployment(args, plan)
    if not args.quiet:
        print("[+] Antigravity update process completed successfully.")
    return 0


def main() -> int:
    """Main execution flow for Google Antigravity Updater."""
    args = _parse_cli_arguments()
    if not _check_privileges(args):
        return 1

    user_info = get_real_user_info()
    local_hub = get_local_hub_info().get("version", "0.0.0")
    local_cli_info = get_local_cli_info(user_info[3])
    if local_cli_info.get("error"):
        sys.stderr.write(f"Error: {local_cli_info['error']}. Aborting check to avoid false update alert.\n")
        return 1
    local_cli = local_cli_info.get("version", "0.0.0")

    upstream_hub = get_upstream_hub_info()
    upstream_cli = get_upstream_cli_info()
    if not upstream_hub or not upstream_cli:
        sys.stderr.write("Error: Failed to discover upstream versions.\n")
        return 1

    hub_up = parse_semver(upstream_hub["version"]) > parse_semver(local_hub)
    cli_up = parse_semver(upstream_cli["version"]) > parse_semver(local_cli)
    plan = {
        "user_info": user_info,
        "local_hub": local_hub,
        "local_cli": local_cli,
        "upstream_hub": upstream_hub,
        "upstream_cli": upstream_cli,
        "hub_up": hub_up,
        "cli_up": cli_up,
        "any_up": hub_up or cli_up,
    }

    if not args.quiet:
        _print_version_status(user_info, plan)

    return _process_updates(args, plan)

if __name__ == '__main__':
    sys.exit(main())
