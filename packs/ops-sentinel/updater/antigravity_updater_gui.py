#!/usr/bin/env python3
"""Google Antigravity Desktop & CLI Updater GUI (GTK3)."""

import os
import sys
import threading
import subprocess
import argparse
import time

SCRIPTS_DIR = os.path.dirname(os.path.realpath(__file__))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, Gdk, GLib, Pango, GdkPixbuf

from update_antigravity import (
    parse_semver,
    get_local_hub_info,
    get_local_cli_info,
    get_upstream_hub_info,
    get_upstream_cli_info,
    get_real_user_info,
)

# Constants
APP_TITLE = "Google Antigravity Updater"
APP_SUBTITLE = "RayLab Automated Update Station"
UPDATE_SCRIPT_PATH = "/usr/local/bin/update-antigravity"
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
NTFY_TOPIC_URL = f"{NTFY_SERVER}/{NTFY_TOPIC}" if NTFY_TOPIC else ""


class AntigravityUpdaterWindow(Gtk.ApplicationWindow):
    """Main window for Google Antigravity Desktop and CLI Updater."""

    def __init__(self, auto_check=True, **kwargs):
        """Initialize window geometry, UI components, and state."""
        super().__init__(**kwargs)
        self.set_title(APP_TITLE)
        self.set_default_size(620, 560)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_icon_name("antigravity")

        self.pulse_timer_id = None
        self.is_running = False

        self._setup_css()
        self._build_ui()

        if auto_check:
            GLib.idle_add(self._on_check_clicked, None)

    def _setup_css(self):
        """Register custom CSS styles for cards, status badges, and terminal view."""
        css_provider = Gtk.CssProvider()
        css_provider.load_from_data(b"""
            .card {
                border-radius: 8px;
                padding: 12px;
                margin: 4px;
                background: alpha(@theme_base_color, 0.8);
                border: 1px solid alpha(@theme_fg_color, 0.15);
            }
            .badge-green {
                background-color: #2e7d32;
                color: #ffffff;
                border-radius: 6px;
                padding: 2px 8px;
                font-weight: bold;
            }
            .badge-orange {
                background-color: #e65100;
                color: #ffffff;
                border-radius: 6px;
                padding: 2px 8px;
                font-weight: bold;
            }
            .badge-gray {
                background-color: #616161;
                color: #ffffff;
                border-radius: 6px;
                padding: 2px 8px;
            }
            .log-view {
                background-color: #1e1e1e;
                color: #00ff66;
                font-family: monospace;
            }
        """)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            css_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _build_ui(self):
        """Construct the main window layout hierarchy."""
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        main_box.set_border_width(12)
        self.add(main_box)

        header = self._create_header()
        main_box.pack_start(header, False, False, 0)

        status_card = self._create_status_card()
        main_box.pack_start(status_card, False, False, 4)

        actions_bar = self._create_actions_bar()
        main_box.pack_start(actions_bar, False, False, 4)

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_show_text(True)
        self.progress_bar.set_text("พร้อมทำงาน (Ready)")
        main_box.pack_start(self.progress_bar, False, False, 2)

        log_area = self._create_log_area()
        main_box.pack_start(log_area, True, True, 4)

    def _create_header(self):
        """Create header with application logo, title, and subtitle."""
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_bottom(6)

        icon = None
        icon_path = "/usr/share/icons/hicolor/512x512/apps/antigravity.png"
        if os.path.exists(icon_path):
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(icon_path, 48, 48, True)
                icon = Gtk.Image.new_from_pixbuf(pixbuf)
            except Exception:
                pass
        if icon is None:
            icon = Gtk.Image.new_from_icon_name("system-software-update", Gtk.IconSize.DIALOG)

        box.pack_start(icon, False, False, 0)

        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_label = Gtk.Label(xalign=0.0)
        title_label.set_markup(f"<span size='x-large' weight='bold'>{APP_TITLE}</span>")
        subtitle_label = Gtk.Label(xalign=0.0)
        subtitle_label.set_markup(f"<span size='small' foreground='#888888'>{APP_SUBTITLE}</span>")

        title_box.pack_start(title_label, False, False, 0)
        title_box.pack_start(subtitle_label, False, False, 0)
        box.pack_start(title_box, True, True, 0)

        return box

    def _create_status_card(self):
        """Build status card displaying Desktop Hub and CLI version indicators."""
        frame = Gtk.Frame()
        frame.get_style_context().add_class("card")

        grid = Gtk.Grid()
        grid.set_column_spacing(12)
        grid.set_row_spacing(8)
        grid.set_border_width(8)
        frame.add(grid)

        hub_title = Gtk.Label(xalign=0.0)
        hub_title.set_markup("<b>🖥️ Desktop Hub:</b>")
        grid.attach(hub_title, 0, 0, 1, 1)

        self.hub_version_label = Gtk.Label(xalign=0.0)
        self.hub_version_label.set_text("กำลังตรวจสอบ... (Checking...)")
        self.hub_version_label.set_hexpand(True)
        grid.attach(self.hub_version_label, 1, 0, 1, 1)

        self.hub_status_badge = Gtk.Label(label="กำลังโหลด...")
        self.hub_status_badge.get_style_context().add_class("badge-gray")
        grid.attach(self.hub_status_badge, 2, 0, 1, 1)

        cli_title = Gtk.Label(xalign=0.0)
        cli_title.set_markup("<b>⚡ CLI Tool (agy):</b>")
        grid.attach(cli_title, 0, 1, 1, 1)

        self.cli_version_label = Gtk.Label(xalign=0.0)
        self.cli_version_label.set_text("กำลังตรวจสอบ... (Checking...)")
        self.cli_version_label.set_hexpand(True)
        grid.attach(self.cli_version_label, 1, 1, 1, 1)

        self.cli_status_badge = Gtk.Label(label="กำลังโหลด...")
        self.cli_status_badge.get_style_context().add_class("badge-gray")
        grid.attach(self.cli_status_badge, 2, 1, 1, 1)

        return frame

    def _create_actions_bar(self):
        """Create action controls including Check, Update buttons, and notification toggle."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)

        self.check_button = Gtk.Button(label="🔍 ตรวจสอบเวอร์ชัน (Check Updates)")
        self.check_button.connect("clicked", self._on_check_clicked)
        btn_box.pack_start(self.check_button, True, True, 0)

        self.update_button = Gtk.Button(label="🚀 อัปเดตทันที (Update Now)")
        self.update_button.get_style_context().add_class("suggested-action")
        self.update_button.connect("clicked", self._on_update_clicked)
        btn_box.pack_start(self.update_button, True, True, 0)

        box.pack_start(btn_box, False, False, 0)

        notify_label = (
            f"📱 ส่งแจ้งเตือนเข้ามือถือ (NTFY_TOPIC={NTFY_TOPIC})"
            if NTFY_TOPIC
            else "📱 ส่งแจ้งเตือนเข้ามือถือ (ยังไม่ตั้งค่า NTFY_TOPIC)"
        )
        self.notify_check = Gtk.CheckButton(label=notify_label)
        self.notify_check.set_active(bool(NTFY_TOPIC))
        box.pack_start(self.notify_check, False, False, 0)

        return box

    def _create_log_area(self):
        """Create scrolled window containing monospace dark log viewer."""
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_hexpand(True)
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)

        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_cursor_visible(False)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_view.set_monospace(True)
        self.log_view.get_style_context().add_class("log-view")
        self.log_buffer = self.log_view.get_buffer()

        scrolled.add(self.log_view)
        return scrolled

    def _log(self, text):
        """Append log message thread-safely and auto-scroll to the bottom."""
        def _append():
            iter_end = self.log_buffer.get_end_iter()
            clean_text = text if text.endswith("\n") else f"{text}\n"
            self.log_buffer.insert(iter_end, clean_text)
            self.log_view.scroll_to_iter(self.log_buffer.get_end_iter(), 0.0, True, 0.0, 1.0)
            return False

        GLib.idle_add(_append)

    def _pulse_progress(self):
        """Pulse the progress bar while a background task is running."""
        if self.is_running:
            self.progress_bar.pulse()
            return True
        return False

    def _start_task(self, status_msg):
        """Set UI to busy state and start pulsing progress."""
        self.is_running = True
        self.check_button.set_sensitive(False)
        self.update_button.set_sensitive(False)
        self.progress_bar.set_text(status_msg)
        if self.pulse_timer_id is None:
            self.pulse_timer_id = GLib.timeout_add(100, self._pulse_progress)

    def _finish_task(self, status_msg, fraction=1.0):
        """Reset UI from busy state to idle state."""
        self.is_running = False
        if self.pulse_timer_id is not None:
            GLib.source_remove(self.pulse_timer_id)
            self.pulse_timer_id = None
        self.progress_bar.set_fraction(fraction)
        self.progress_bar.set_text(status_msg)
        self.check_button.set_sensitive(True)
        self.update_button.set_sensitive(True)

    def _on_check_clicked(self, widget=None):
        """Initiate non-blocking background version discovery."""
        if self.is_running:
            return
        self._start_task("กำลังตรวจสอบเวอร์ชัน... (Checking...)")
        self._log("[*] กำลังตรวจสอบเวอร์ชัน Antigravity Desktop & CLI...")
        threading.Thread(target=self._run_check_thread, daemon=True).start()

    def _run_check_thread(self):
        """Fetch local and upstream version information in a worker thread."""
        try:
            user_info = get_real_user_info()
            local_hub = get_local_hub_info().get("version", "0.0.0")
            local_cli = get_local_cli_info(user_info[3]).get("version", "0.0.0")

            upstream_hub = get_upstream_hub_info()
            upstream_cli = get_upstream_cli_info()

            hub_up_ver = upstream_hub.get("version", "0.0.0") if upstream_hub else "0.0.0"
            cli_up_ver = upstream_cli.get("version", "0.0.0") if upstream_cli else "0.0.0"

            hub_needs_update = parse_semver(hub_up_ver) > parse_semver(local_hub)
            cli_needs_update = parse_semver(cli_up_ver) > parse_semver(local_cli)

            plan = {
                "local_hub": local_hub,
                "upstream_hub_ver": hub_up_ver,
                "hub_up": hub_needs_update,
                "local_cli": local_cli,
                "upstream_cli_ver": cli_up_ver,
                "cli_up": cli_needs_update,
                "any_up": hub_needs_update or cli_needs_update,
            }

            def _apply():
                self._update_status_ui(plan)
                status_text = "มีอัปเดตใหม่พร้อมติดตั้ง!" if plan["any_up"] else "ระบบเป็นเวอร์ชันล่าสุดแล้ว"
                self._finish_task(status_text, 1.0)
                self._log(f"[+] ตรวจสอบสำเร็จ: Hub={local_hub} (Upstream={hub_up_ver}), CLI={local_cli} (Upstream={cli_up_ver})")
                return False

            GLib.idle_add(_apply)

        except Exception as exc:
            err_msg = str(exc)
            def _apply_err():
                self._finish_task(f"เกิดข้อผิดพลาดในการตรวจสอบ: {err_msg}", 0.0)
                self._log(f"[!] เกิดข้อผิดพลาดในการตรวจสอบ: {err_msg}")
                return False
            GLib.idle_add(_apply_err)

    def _update_status_ui(self, plan):
        """Update GTK status badges and version labels."""
        local_hub = plan["local_hub"]
        up_hub = plan["upstream_hub_ver"]
        self.hub_version_label.set_text(f"ติดตั้งแล้ว: {local_hub} | ต้นทาง: {up_hub}")

        ctx_hub = self.hub_status_badge.get_style_context()
        ctx_hub.remove_class("badge-gray")
        ctx_hub.remove_class("badge-green")
        ctx_hub.remove_class("badge-orange")
        if plan["hub_up"]:
            self.hub_status_badge.set_text("มีอัปเดตใหม่!")
            ctx_hub.add_class("badge-orange")
        else:
            self.hub_status_badge.set_text("ล่าสุดแล้ว")
            ctx_hub.add_class("badge-green")

        local_cli = plan["local_cli"]
        up_cli = plan["upstream_cli_ver"]
        self.cli_version_label.set_text(f"ติดตั้งแล้ว: {local_cli} | ต้นทาง: {up_cli}")

        ctx_cli = self.cli_status_badge.get_style_context()
        ctx_cli.remove_class("badge-gray")
        ctx_cli.remove_class("badge-green")
        ctx_cli.remove_class("badge-orange")
        if plan["cli_up"]:
            self.cli_status_badge.set_text("มีอัปเดตใหม่!")
            ctx_cli.add_class("badge-orange")
        else:
            self.cli_status_badge.set_text("ล่าสุดแล้ว")
            ctx_cli.add_class("badge-green")

    def _on_update_clicked(self, widget):
        """Trigger update deployment process via pkexec in background thread."""
        if self.is_running:
            return
        send_notify = self.notify_check.get_active()
        self._start_task("กำลังดำเนินการอัปเดต... (Updating...)")
        self._log("\n" + "=" * 50)
        self._log("[🚀] เริ่มต้นกระบวนการอัปเดตผ่าน pkexec...")
        threading.Thread(target=self._run_update_thread, args=(send_notify,), daemon=True).start()

    def _run_update_thread(self, send_notify):
        """Execute update-antigravity script with elevated permissions and stream output."""
        script_target = UPDATE_SCRIPT_PATH if os.path.exists(UPDATE_SCRIPT_PATH) else os.path.join(SCRIPTS_DIR, "update_antigravity.py")
        if os.geteuid() == 0:
            cmd = [script_target]
        else:
            can_sudo_nopasswd = False
            try:
                res = subprocess.run(["sudo", "-n", "true"], capture_output=True, timeout=2)
                if res.returncode == 0:
                    can_sudo_nopasswd = True
            except Exception:
                pass

            if can_sudo_nopasswd:
                cmd = ["sudo", "-n", script_target]
            else:
                cmd = ["pkexec", script_target]

        if send_notify:
            cmd.append("--notify")

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )

            for line in proc.stdout:
                self._log(line.rstrip())

            proc.wait()
            rc = proc.returncode

            def _on_complete():
                if rc == 0:
                    self._finish_task("อัปเดตสำเร็จเรียบร้อย (Completed)", 1.0)
                    self._log("[🎉] กระบวนการอัปเดตเสร็จสมบูรณ์เรียบร้อย!")
                    self._on_check_clicked(None)
                else:
                    self._finish_task(f"การอัปเดตล้มเหลว (Exit code {rc})", 0.0)
                    self._log(f"[❌] การอัปเดตล้มเหลวด้วยรหัสข้อผิดพลาด: {rc}")
                return False

            GLib.idle_add(_on_complete)

        except Exception as exc:
            err_msg = str(exc)
            def _on_fail():
                self._finish_task(f"เกิดข้อผิดพลาด: {err_msg}", 0.0)
                self._log(f"[❌] Exception ขณะรันคำสั่งอัปเดต: {err_msg}")
                return False
            GLib.idle_add(_on_fail)

def parse_args():
    """Parse command line arguments for the GTK3 updater application."""
    parser = argparse.ArgumentParser(description=APP_TITLE)
    parser.add_argument(
        "--test-init",
        action="store_true",
        help="Initialize GTK and build UI for automated verification without entering main loop",
    )
    return parser.parse_args()

def main():
    """Main entry point for Google Antigravity Updater GUI."""
    args = parse_args()

    if args.test_init:
        win = AntigravityUpdaterWindow(auto_check=False)
        print("[+] Test initialization successful: UI built and validated.")
        return 0

    app = Gtk.Application(application_id="com.google.antigravity.updater")

    def _on_activate(application):
        win = AntigravityUpdaterWindow(application=application)
        win.show_all()

    app.connect("activate", _on_activate)
    return app.run(sys.argv)

if __name__ == "__main__":
    sys.exit(main())
