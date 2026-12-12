# session logs : one file per start (DDMMYYYY_HHMM.log) and latest.log, with an optional cleanup

import datetime
import json
import os
import re
import sys

LOG_DIR = "logs"
LATEST_NAME = "latest.log"
SESSION_PATTERN = re.compile(r"^(\d{8})_(\d{4})\.log$")
ANSI_CODES = re.compile(r"\x1b\[[0-9;]*m")
SETTINGS_PATH = os.path.join("settings", "config.json")


class Tee:  # writes to the console as before, and to the log files without the colours
    def __init__(self, console, files):
        self.console = console
        self.files = files

    def write(self, text):
        self.console.write(text)
        plain = ANSI_CODES.sub("", text)
        for log_file in self.files:
            log_file.write(plain)
            log_file.flush()
        return len(text)

    def flush(self):
        self.console.flush()
        for log_file in self.files:
            log_file.flush()

    def isatty(self):
        return self.console.isatty()

    def __getattr__(self, name):
        return getattr(self.console, name)


def start_session():  # called once at startup, returns the name of the session file
    os.makedirs(LOG_DIR, exist_ok=True)
    session_name = datetime.datetime.now().strftime("%d%m%Y_%H%M") + ".log"
    session_file = open(os.path.join(LOG_DIR, session_name), "a", encoding="utf-8")
    latest_file = open(os.path.join(LOG_DIR, LATEST_NAME), "w", encoding="utf-8")
    sys.stdout = Tee(sys.stdout, [session_file, latest_file])
    sys.stderr = Tee(sys.stderr, [session_file, latest_file])
    return session_name


def log_settings():  # the cleanup choice of Settings, off by default
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as config_file:
            logs = json.load(config_file).get("logs", {})
    except (OSError, ValueError):
        logs = {}
    return bool(logs.get("cleanup", False)), int(logs.get("retention_days", 30))


def cleanup_logs(retention_days, now=None):  # deletes the session logs older than N days, never latest.log
    limit = (now or datetime.datetime.now()) - datetime.timedelta(days=retention_days)
    removed = 0
    for name in os.listdir(LOG_DIR):
        match = SESSION_PATTERN.match(name)
        if not match:
            continue
        started = datetime.datetime.strptime(match.group(1) + match.group(2), "%d%m%Y%H%M")
        if started < limit:
            os.remove(os.path.join(LOG_DIR, name))
            removed += 1
    return removed