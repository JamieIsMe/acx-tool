import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path


CHECK_INTERVAL = 5
CONFIRMATION_DELAY = 15
ROBLOX_PROCESS = "RobloxPlayerBeta.exe"


def log_dir():
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return None
    return Path(local_app_data) / "Roblox" / "logs"


def get_latest_log(directory=None):
    directory = directory or log_dir()
    if directory is None or not directory.is_dir():
        return None
    logs = list(directory.glob("*.log"))
    if not logs:
        return None
    return max(logs, key=lambda path: path.stat().st_mtime)


def read_log(log_path, position):
    try:
        with open(log_path, "r", encoding="utf-8", errors="ignore") as handle:
            handle.seek(position)
            content = handle.read()
            return content, handle.tell()
    except (OSError, ValueError):
        return "", position


def is_target_game(text, place_id):
    place_id = str(place_id or "").strip()
    if not place_id:
        return False
    escaped = re.escape(place_id)
    patterns = (
        rf"(?i)place[^\n]*{escaped}",
        rf"(?i){escaped}[^\n]*place",
        rf"(?i)placeId[^\n]*{escaped}",
        rf"(?i)universeid[^\n]*{escaped}",
    )
    return any(re.search(pattern, text) for pattern in patterns)


def is_game_join_event(line):
    return "[FLog::GameJoinLoadTime]" in line


def is_game_leave_event(line):
    return (
        any(tag in line for tag in (
            "[FLog::SingleSurfaceApp]",
            "[FLog::UgcExperienceController]",
        ))
        and re.search(r"\bleav\w*\b|\bleft\b", line, re.IGNORECASE)
    )


def is_game_disconnect_event(line):
    return (
        "[DFLog::NetworkClient]" in line
        and re.search(
            r"\bClient:Disconnect\b.*\bdisconnect reason\b",
            line,
            re.IGNORECASE,
        )
    )


def is_game_teleport_event(line):
    return (
        any(tag in line for tag in (
            "[FLog::UgcExperienceController]",
            "[FLog::SessionTransitionFSM]",
        ))
        and re.search(r"\bteleport\w*\b", line, re.IGNORECASE)
    )


def current_target_game_state(text, place_id):
    active_game = False
    teleport_pending = False
    for line in text.splitlines():
        if is_game_join_event(line):
            if is_target_game(line, place_id):
                active_game = True
            elif active_game and not teleport_pending:
                active_game = False
            teleport_pending = False
        elif is_game_leave_event(line):
            active_game = False
            teleport_pending = False
        elif is_game_teleport_event(line):
            teleport_pending = True
    return active_game


def get_roblox_process():
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {ROBLOX_PROCESS}"],
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return ROBLOX_PROCESS.lower() in result.stdout.lower()
    except (OSError, subprocess.SubprocessError):
        return False


def send_discord(webhook_url, discord_user_id, message, username="Roblox AFK Monitor"):
    webhook_url = str(webhook_url or "").strip()
    discord_user_id = str(discord_user_id or "").strip()
    if not webhook_url or not discord_user_id:
        raise ValueError("Discord webhook URL and user ID are required")
    payload = json.dumps({
        "content": f"<@{discord_user_id}>\n{message}",
        "username": username,
        "allowed_mentions": {"users": [discord_user_id]},
    }).encode("utf-8")
    request = urllib.request.Request(
        webhook_url,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "RobloxAFKMonitor/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.status


class RobloxMonitor:
    def __init__(self, settings, log_callback=None, stop_event=None):
        self.settings = settings or {}
        self.log_callback = log_callback
        self.stop_event = stop_event or threading.Event()

    def log(self, message, tag=None):
        if self.log_callback:
            self.log_callback(message, tag)

    def run(self):
        place_id = str(self.settings.get("roblox_game_id", "")).strip()
        webhook_url = str(self.settings.get("discord_webhook", "")).strip()
        discord_user_id = str(self.settings.get("discord_user_id", "")).strip()
        if not place_id:
            self.log("Game monitor stopped: enter a Roblox Game ID in Settings.", "bad")
            return
        if not webhook_url or not discord_user_id:
            self.log("Game monitor stopped: enter both Discord settings in Settings.", "bad")
            return

        directory = log_dir()
        if directory is None or not directory.is_dir():
            self.log("Game monitor stopped: Roblox log directory was not found.", "bad")
            return

        active_game = False
        notification_sent = False
        last_log = get_latest_log(directory)
        log_position = 0
        pending_exit = None
        teleport_pending = False
        self.log(f"Game monitor on: watching for Roblox Game ID {place_id}.", "good")

        if last_log is not None:
            startup_text, log_position = read_log(last_log, 0)
            active_game = (
                get_roblox_process()
                and current_target_game_state(startup_text, place_id)
            )
            if active_game:
                self.log("Game monitor detected Anime Champions X.", "good")

        while not self.stop_event.is_set():
            try:
                current_log = get_latest_log(directory)
                roblox_running = get_roblox_process()

                if current_log != last_log:
                    last_log = current_log
                    log_position = 0

                new_text = ""
                if current_log:
                    new_text, log_position = read_log(current_log, log_position)

                now = time.monotonic()
                for line in new_text.splitlines():
                    if is_game_join_event(line):
                        if is_target_game(line, place_id):
                            if not active_game:
                                notification_sent = False
                                self.log("Game monitor detected Anime Champions X.", "good")
                            active_game = True
                            pending_exit = None
                        elif active_game and not teleport_pending and pending_exit is None:
                            pending_exit = now
                        teleport_pending = False
                    elif is_game_leave_event(line) and active_game and pending_exit is None:
                        pending_exit = now
                        teleport_pending = False
                    elif (
                        is_game_disconnect_event(line)
                        and active_game
                        and not teleport_pending
                        and pending_exit is None
                    ):
                        pending_exit = now
                    elif is_game_teleport_event(line):
                        teleport_pending = True

                if active_game and not roblox_running:
                    if pending_exit is None:
                        pending_exit = now

                if pending_exit is not None and now - pending_exit >= CONFIRMATION_DELAY:
                    if not notification_sent:
                        timestamp = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
                        message = (
                            "⚠️ **Roblox AFK session interrupted!**\n"
                            "**Game:** Anime Champions X\n"
                            f"**Place ID:** {place_id}\n"
                            f"**Time:** {timestamp}\n"
                            "Your account may have been kicked, disconnected, or left the game."
                        )
                        try:
                            send_discord(webhook_url, discord_user_id, message)
                            self.log("Game monitor sent an interruption notification.", "good")
                        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                            self.log(f"Game monitor couldn't send Discord notification: {exc}", "bad")
                        notification_sent = True
                    active_game = False
                    pending_exit = None
            except Exception as exc:
                self.log(f"Game monitor error: {type(exc).__name__}: {exc}", "bad")

            if self.stop_event.wait(CHECK_INTERVAL):
                break

        self.log("Game monitor stopped.")
