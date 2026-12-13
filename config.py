# This manages the config.json file

import json
import os

from bcolors import console_log

default_config = {
    "server": {
        "port": "8080",
        "debug": "false",
    },
    "ffplayout": {
        "base_url": "http://192.168.1.X:8787",  # Change this with your server IP
        "channel_id": "1",
        "overlay_id": "3",
        "private_key": "GENERATED_WHEN_SETUP",
    },
    "media": {
        "assets_dir": "/var/lib/ffplayout/tv-media/00-assets",
    },
    "db": {
        "auth_path": "databases/auth.db",
    },
    "engine": {
        "filler_type": "Filler",
        "jingle_type": "Jingle",
        "stretch_families": ["Still"],
        "intro_family": "Intro",
        "outro_family": "Outro",
    },
}

CONFIG_PATH = "settings/config.json"
config_loaded_logged = False


def config_soft():  # verifies if config.json exists, and generates it if not
    global config_loaded_logged

    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    file_missing = not os.path.exists(CONFIG_PATH)
    file_empty = not file_missing and os.path.getsize(CONFIG_PATH) == 0

    if file_missing or file_empty:
        console_log("ERROR", "The configuration file does not exist")
        console_log("WARN", "Creating the configuration file...")
        print(json.dumps(default_config, indent=4))

        with open(CONFIG_PATH, "w", encoding="utf-8") as fichier:
            json.dump(default_config, fichier, indent=4, ensure_ascii=False)

        console_log("INFO", "The configuration was successfully created")

    with open(CONFIG_PATH, "r", encoding="utf-8") as config_load:
        config_loaded = json.load(config_load)

    if not config_loaded_logged:
        console_log("INFO", "The configuration was successfully loaded")
        config_loaded_logged = True

    return config_loaded