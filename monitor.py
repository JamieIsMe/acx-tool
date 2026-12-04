
import os
import re
import json
import time
import glob
import urllib.request
import urllib.error
from pathlib import Path
from datetime import datetime

# ============================================================
# CONFIGURATION
# ============================================================

CONFIG_FILE = Path(__file__).parent / "profiles" / "Peter-Laptop" / "webhook_config.json"

def load_config():
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            config = json.load(f)

        required = [
            "discord_webhook",
            "roblox_game_id",
            "discord_user_id"
        ]

        for key in required:
            if not config.get(key):
                raise ValueError(f"Missing configuration value: {key}")

        return config

    except FileNotFoundError:
        raise SystemExit("ERROR: config.json not found!")

    except json.JSONDecodeError as e:
        raise SystemExit(f"ERROR: Invalid config.json: {e}")

config = load_config()

DISCORD_WEBHOOK = config["discord_webhook"].strip()
PLACE_ID = str(config["roblox_game_id"]).strip()
DISCORD_USER_ID = str(config["discord_user_id"]).strip()

CHECK_INTERVAL = 5
CONFIRMATION_DELAY = 15
STARTUP_GRACE_PERIOD = 30

LOG_DIR = Path(os.environ["LOCALAPPDATA"]) / "Roblox" / "logs"

# ============================================================
# DISCORD NOTIFICATIONS
# ============================================================



def send_discord(message):
    payload = json.dumps({
        "content": f"<@{DISCORD_USER_ID}>\n{message}",
        "username": "Roblox AFK Monitor",
        "allowed_mentions": {
            "users": [DISCORD_USER_ID]
        }
    }).encode("utf-8")

    request = urllib.request.Request(
        DISCORD_WEBHOOK,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "RobloxAFKMonitor/1.0"
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            print("Discord notification sent:", response.status)

    except urllib.error.HTTPError as e:
        print("Discord HTTP error:", e.code)
        print("Response:", e.read().decode("utf-8", errors="replace"))

    except Exception as e:
        print("Discord notification failed:", e)




# ============================================================
# ROBLOX LOG MONITORING
# ============================================================

def get_latest_log():
    logs = glob.glob(str(LOG_DIR / "*.log"))

    if not logs:
        return None

    return max(logs, key=os.path.getmtime)


def read_log(log_path, position):
    try:
        with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
            f.seek(position)
            content = f.read()
            return content, f.tell()
    except (OSError, ValueError):
        return "", position


def is_target_game(text):
    # Roblox logs commonly include the place ID in joining messages.
    patterns = [
        rf"(?i)place[^\n]*{PLACE_ID}",
        rf"(?i){PLACE_ID}[^\n]*place",
        rf"(?i)placeId[^\n]*{PLACE_ID}",
        rf"(?i)universeid[^\n]*{PLACE_ID}"
    ]

    return any(re.search(p, text) for p in patterns)


def get_roblox_process():
    # Windows tasklist command; no additional libraries needed.
    import subprocess

    try:
        result = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq RobloxPlayerBeta.exe"],
            capture_output=True,
            text=True,
            creationflags=0x08000000
        )
        return "RobloxPlayerBeta.exe" in result.stdout
    except Exception:
        return False


# ============================================================
# MAIN MONITOR
# ============================================================

def main():
    print("=" * 55)
    print("       ROBLOX AFK MONITOR")
    print("       Anime Champions X")
    print("=" * 55)

    print("Target Place ID:", PLACE_ID)
    print("Log directory:", LOG_DIR)
    print("Check interval:", CHECK_INTERVAL, "seconds")
    print()

    if not LOG_DIR.exists():
        print("ERROR: Roblox log directory not found.")
        return

    active_game = False
    notification_sent = False
    last_seen_target = None
    last_log = None
    log_position = 0
    pending_exit = None
    startup_time = time.time()

    print("Waiting for Roblox activity...")

    while True:
        try:
            current_log = get_latest_log()
            roblox_running = get_roblox_process()

            if current_log != last_log:
                last_log = current_log
                log_position = 0

            new_text = ""

            if current_log:
                new_text, log_position = read_log(
                    current_log, log_position
                )

            now = time.time()

            if new_text and is_target_game(new_text):
                last_seen_target = now
                active_game = True
                pending_exit = None

                if not notification_sent:
                    print("Detected Anime Champions X!")

            # Detect Roblox process closing
            if active_game and not roblox_running:
                if pending_exit is None:
                    pending_exit = now

            # If no evidence of the target game for a while,
            # begin checking whether the session has ended.
            elif active_game and last_seen_target is not None:
                if now - last_seen_target > CONFIRMATION_DELAY:
                    if pending_exit is None:
                        pending_exit = now

            # Confirm the exit after the grace period.
            if pending_exit is not None:
                if now - pending_exit >= CONFIRMATION_DELAY:
                    if not notification_sent:
                        timestamp = datetime.now().strftime(
                            "%d/%m/%Y %H:%M:%S"
                        )

                        send_discord(
                            "⚠️ **Roblox AFK session interrupted!**\n"
                            "**Game:** Anime Champions X\n"
                            "**Place ID:** " + PLACE_ID + "\n"
                            "**Time:** " + timestamp + "\n"
                            "Your account may have been kicked, "
                            "disconnected, or left the game."
                        )

                        notification_sent = True

                    active_game = False
                    pending_exit = None
                    last_seen_target = None

            # Reset when a new session is detected.
            if not active_game and new_text and is_target_game(new_text):
                active_game = True
                notification_sent = False
                last_seen_target = now
                pending_exit = None

            time.sleep(CHECK_INTERVAL)

        except KeyboardInterrupt:
            print("\nMonitor stopped.")
            break

        except Exception as e:
            print("Monitor error:", e)
            time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
