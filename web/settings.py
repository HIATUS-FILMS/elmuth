# This is the settings manager of elmuth, it reads and writes the config of elmuth and a part of the config of ffplayout

import copy
import datetime
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import flask_login
import requests
from cryptography.fernet import Fernet
from flask import redirect, render_template, request, session

import addon_loader
import addon_settings
import ffplayout
from audio_settings import audio_apply, audio_read_form
from bcolors import console_log
from config import CONFIG_PATH, default_config
from ffplayout import ffheaders, readaddress, readid, readkey

BACKUP_PATH = "settings/ffplayout_config_backup.json"  # the config of ffplayout as it was before elmuth changed it, it contains secrets like the stream keys


def merge_defaults(
    defaults, loaded
):  # adds the missing keys of a config file, without touching what is already set
    merged = copy.deepcopy(defaults)
    for key, value in loaded.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_defaults(merged[key], value)
        else:
            merged[key] = value
    return merged


def config_load():  # loads config.json with every default value, even the ones that were added after its creation
    with open(CONFIG_PATH, "r", encoding="utf-8") as config_file:
        config_loaded = json.load(config_file)

    config_defaults = copy.deepcopy(default_config)
    config_defaults["ffplayout"][
        "day_start"
    ] = ""  # local copy of the day start of ffplayout
    config_defaults["engine"] = {
        **addon_loader.load_selected("playlist").default_config,
        **default_config.get("engine", {}),
    }
    config_defaults["logs"] = {"cleanup": False, "retention_days": 30}
    config_defaults["addons"] = {"playlist": addon_loader.DEFAULT_ADDON}
    config_defaults["addon_settings"] = {}
    config_defaults["addons_enabled"] = {}
    config_defaults["epg"] = {
        "timezone": "",
        "days": 7,
        "channel_id": "elmuth",
        "channel_name": "Elmuth",
        "hls_url": "",
        "mark_new": True,
    }
    return merge_defaults(config_defaults, config_loaded)


def config_write(
    config_data,
):  # writes config.json without ever leaving a half written file
    temp_path = CONFIG_PATH + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as temp_file:
        json.dump(config_data, temp_file, indent=4, ensure_ascii=False)

    for attempt in range(5):  # on windows, the file can be open for a few milliseconds
        try:
            os.replace(temp_path, CONFIG_PATH)
            return
        except PermissionError:
            time.sleep(0.1)
    os.replace(temp_path, CONFIG_PATH)


def normalize_time(
    time_text,
):  # returns HH:MM:SS, an empty text if it is empty, or None if it is not a time
    time_text = (time_text or "").strip()
    if time_text == "":
        return ""
    time_match = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", time_text)
    if not time_match:
        return None
    hours = int(time_match.group(1))
    minutes = int(time_match.group(2))
    seconds = int(time_match.group(3) or 0)
    if hours > 23 or minutes > 59 or seconds > 59:
        return None
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def to_number(
    number_text, minimum=0
):  # returns the number of a text, or None if it is not a number or is too small
    try:
        number = float(str(number_text).strip().replace(",", "."))
    except ValueError:
        return None
    if number < minimum:
        return None
    return number


SETTINGS_TABS = ("elmuth", "playout", "audio", "addons", "graphics")


def current_tab():  # the tab to show : the one of the form after a save, else the one in the address
    tab = request.form.get("settings_tab") or request.args.get("tab") or "elmuth"
    return tab if tab in SETTINGS_TABS else "elmuth"


def settings_validate(form):  # checks the form, returns the errors and the clean values
    errors = []
    cleaned = {}

    server_port = form.get("server_port", "").strip()
    if not server_port.isdigit() or not 1 <= int(server_port) <= 65535:
        errors.append("Elmuth port must be a number between 1 and 65535")
    cleaned["server_port"] = server_port

    ff_base_url = form.get("ff_base_url", "").strip().rstrip("/")
    if not re.match(r"^https?://[^\s/]+(/\S*)?$", ff_base_url):
        errors.append("Server address must start with http:// or https://")
    cleaned["ff_base_url"] = ff_base_url

    ff_user = form.get("ff_user", "").strip()
    if ff_user == "":
        errors.append("Ffplayout user can't be empty")
    cleaned["ff_user"] = ff_user
    cleaned["ff_password"] = form.get("ff_password", "")  # empty means unchanged

    ff_channel_id = form.get("ff_channel_id", "").strip()
    if not ff_channel_id.isdigit() or int(ff_channel_id) < 1:
        errors.append("Channel ID must be a number")
    cleaned["ff_channel_id"] = ff_channel_id

    ff_day_start = normalize_time(form.get("ff_day_start", ""))
    if ff_day_start is None:
        errors.append("Day start must be a time like 00:00:00")
        ff_day_start = ""
    cleaned["ff_day_start"] = ff_day_start

    ff_overlay_preset = form.get("ff_overlay_preset", "").strip()
    if ff_overlay_preset != "" and not ff_overlay_preset.isdigit():
        errors.append("Overlay preset is not valid")
        ff_overlay_preset = ""
    cleaned["ff_overlay_preset"] = (
        int(ff_overlay_preset) if ff_overlay_preset != "" else None
    )

    addons_enabled = {}
    for row in addon_loader.catalog():
        addons_enabled[f"{row['category']}/{row['name']}"] = (
            form.get(f"addon__enabled__{row['category']}__{row['name']}") == "on"
        )
    addons_enabled[f"playlist/{addon_loader.DEFAULT_ADDON}"] = True
    cleaned["addons_enabled"] = addons_enabled
    playlist_choices = [
        row["name"]
        for row in addon_loader.catalog()
        if row["category"] == "playlist" and row["usable"] and addons_enabled.get(f"playlist/{row['name']}")
    ]
    playlist_engine = form.get("playlist_engine", addon_loader.DEFAULT_ADDON)
    if playlist_engine not in playlist_choices:
        errors.append(f"Playlist engine : {playlist_engine} is not available")
        playlist_engine = addon_loader.DEFAULT_ADDON
    cleaned["addons"] = {"playlist": playlist_engine}

    engine_fields, engine_rules = addon_loader.settings_of("playlist", playlist_engine)
    engine_values, engine_errors = addon_settings.read_fields(engine_fields, engine_rules, form)
    errors.extend(engine_errors)
    engine_mode = form.get("engine_mode", "lite")
    engine_values["engine_mode"] = engine_mode if engine_mode in ("lite", "advanced") else "lite"
    cleaned["engine"] = engine_values
    addon_values = {}
    for category, name in [(row["category"], row["name"]) for row in addon_loader.catalog() if row["category"] != "playlist" and row["usable"] and addons_enabled.get(f"{row['category']}/{row['name']}")]:
        fields, rules = addon_loader.settings_of(category, name)
        if fields and not any(f"addon__{category}__{name}__{field['key']}" in form for field in fields):
            continue  # the card was not on the page yet, the addon was just switched on
        values, addon_errors = addon_settings.read_fields(fields, rules, form, prefix=f"addon__{category}__{name}__")
        errors.extend(addon_errors)
        addon_values[f"{category}/{name}"] = values
    cleaned["addon_settings"] = addon_values
    try:
        logs_days = int(form.get("logs_retention_days", "30") or 30)
    except ValueError:
        logs_days = 0
    if logs_days < 1:
        errors.append("Logs : keep the logs for at least 1 day")
        logs_days = 30
    cleaned["logs"] = {"cleanup": form.get("logs_cleanup") == "on", "retention_days": logs_days}
    epg_errors = []
    try:
        epg_days = int(form.get("epg_days", "7") or 7)
    except ValueError:
        epg_days = 0
    if not 1 <= epg_days <= 14:
        epg_errors.append("EPG : the number of days must be between 1 and 14")
        epg_days = 7
    epg_timezone = form.get("epg_timezone", "").strip()
    if epg_timezone:
        try:
            ZoneInfo(epg_timezone)
        except Exception:
            epg_errors.append(f"EPG : unknown timezone {epg_timezone}")
    epg_hls = form.get("epg_hls_url", "").strip()
    if epg_hls and not epg_hls.startswith(("http://", "https://")):
        epg_errors.append("EPG : the HLS address must start with http:// or https://")
    epg_channel_id = form.get("epg_channel_id", "").strip()
    if not epg_channel_id:
        epg_errors.append("EPG : the channel id cannot be empty")
        epg_channel_id = "elmuth"
    errors.extend(epg_errors)
    cleaned["epg"] = {
        "timezone": epg_timezone,
        "days": epg_days,
        "channel_id": epg_channel_id,
        "channel_name": form.get("epg_channel_name", "").strip() or "Elmuth",
        "hls_url": epg_hls,
        "mark_new": form.get("epg_mark_new") == "on",
    }

    return errors, cleaned


def ffplayout_user():  # the user of ffplayout, it is stored in the database and not in config.json
    try:
        user_row = ffplayout.read_db()
        return user_row[0] if user_row else ""
    except Exception as e:
        console_log("ERROR", f"Error reading the ffplayout user : {e}")
        return ""


def ffplayout_read():  # reads the config, the channel and the presets of ffplayout, returns the data and an error text
    try:
        headers = ffheaders()
        base = readaddress() + "/api"
        config_response = requests.get(
            f"{base}/playout/config/{readid()}", headers=headers, timeout=10
        )
        channel_response = requests.get(
            f"{base}/channel/{readid()}", headers=headers, timeout=10
        )
        presets_response = requests.get(
            f"{base}/presets/{readid()}", headers=headers, timeout=10
        )
    except Exception as e:
        console_log("ERROR", f"ffplayout can't be reached : {e}")
        return None, f"ffplayout can't be reached ({e})"

    for response, name in [
        (config_response, "config"),
        (channel_response, "channel"),
        (presets_response, "presets"),
    ]:
        if response.status_code != 200:
            console_log("ERROR", f"ffplayout refused to give its {name} : {response.status_code}",
            )
            return (
                None,
                f"ffplayout refused to give its {name} (error {response.status_code})",
            )

    try:
        return {
            "config": config_response.json(),
            "channel": channel_response.json(),
            "presets": presets_response.json(),
        }, ""
    except ValueError:
        return None, "ffplayout gave an answer that elmuth can't read"


def settings_build(config, ffplayout_data):  # builds the values shown in the page
    settings = {
        "server_port": config["server"]["port"],
        "ff_base_url": config["ffplayout"]["base_url"],
        "ff_user": ffplayout_user(),
        "ff_channel_id": config["ffplayout"]["channel_id"],
        "ff_day_start": config["ffplayout"].get("day_start", ""),
        "ff_overlay_preset": None,
        "ff_storage": "",
        "presets": [],
        "engine_fields": addon_settings.to_view(
            addon_loader.settings_of("playlist", addon_loader.selected("playlist"))[0],
            config["engine"],
        ),
        "addon_cards": [
            {
                "name": name,
                "prefix": f"addon__{category}__{name}__",
                "fields": addon_settings.to_view(
                    addon_loader.settings_of(category, name)[0],
                    config.get("addon_settings", {}).get(f"{category}/{name}", {}),
                ),
            }
            for category in addon_loader.API_VERSIONS
            if category != "playlist"
            for name in addon_loader.discover(category)
        ],
        "engine_mode": config["engine"].get("engine_mode", "lite"),
        "logs_cleanup": config.get("logs", {}).get("cleanup", False),
        "logs_retention_days": config.get("logs", {}).get("retention_days", 30),
        "epg": config.get("epg", {}),
        "playlist_engines": addon_loader.discover("playlist"),
        "addon_catalog": addon_loader.catalog(),
        "settings_tab": current_tab(),
        "playlist_engine": addon_loader.selected("playlist"),
    }

    if ffplayout_data:  # the values of ffplayout are the ones that count
        day_start = ffplayout_data["config"].get("playlist", {}).get("day_start") or ""
        settings["ff_day_start"] = (
            normalize_time(day_start) or ""
        )  # something that is not a time, like "now", is shown empty
        settings["ff_overlay_preset"] = (
            ffplayout_data["config"].get("text", {}).get("preset_id")
        )
        settings["ff_storage"] = ffplayout_data["channel"].get("storage", "")
        settings["presets"] = ffplayout_data["presets"]
    return settings


def credentials_update(
    auth_path, ff_user, ff_password, private_key
):  # updates the ffplayout user and password in the database
    authdb = sqlite3.connect(auth_path)
    try:
        with authdb:
            if ff_password:  # an empty password means unchanged
                password_encrypted = Fernet(private_key.encode("utf-8")).encrypt(
                    ff_password.encode("utf-8")
                )
                update = authdb.execute(
                    "UPDATE el_ffplayout SET username = ?, password = ?",
                    (ff_user, password_encrypted),
                )
                if update.rowcount == 0:  # nothing was stored yet
                    authdb.execute(
                        "INSERT INTO el_ffplayout (username, password) VALUES (?, ?)",
                        (ff_user, password_encrypted),
                    )
            else:
                authdb.execute("UPDATE el_ffplayout SET username = ?", (ff_user,))
    finally:
        authdb.close()


def forget_ffplayout_token():  # elmuth has to login again after a change of address, user or password
    ffplayout.cached_token = None
    ffplayout.token_expiration_time = None
    ffplayout.login_blocked_until = 0


def ffplayout_write(
    playout_config, changes
):  # sends the complete config of ffplayout, with only the changed values different
    new_config = copy.deepcopy(playout_config)
    if "day_start" in changes:
        new_config.setdefault("playlist", {})["day_start"] = changes["day_start"]
    if "preset_id" in changes:
        new_config.setdefault("text", {})["preset_id"] = changes["preset_id"]

    with open(
        BACKUP_PATH, "w", encoding="utf-8"
    ) as backup_file:  # a copy of what ffplayout had, in case something goes wrong
        json.dump(playout_config, backup_file, indent=4, ensure_ascii=False)

    try:
        response = requests.put(
            f"{readaddress()}/api/playout/config/{readid()}",
            headers=ffheaders(),
            json=new_config,
            timeout=15,
        )
    except Exception as e:
        console_log("ERROR", f"Error while sending the config to ffplayout : {e}"
        )
        return False, f"ffplayout can't be reached ({e})", False

    if response.status_code == 200:
        try:
            requires_restart = bool(response.json().get("requires_restart"))
        except (ValueError, AttributeError):
            requires_restart = False
        return True, "", requires_restart

    console_log("ERROR", f"ffplayout refused the config : {response.status_code} {response.text}",
    )
    if response.status_code == 403:
        return (
            False,
            "your ffplayout user is not allowed to change the config of ffplayout",
            False,
        )
    return False, f"ffplayout refused the change (error {response.status_code})", False


ELMUTH_VERSION = "26.1"
GITHUB_REPO = "HIATUS-FILMS/elmuth"
UPDATE_CHECK_SECONDS = 24 * 3600
UPDATE_CHECKER = {"started": False}
UPDATE_STATE_FILE = "settings/update/update_state.json"
OLD_UPDATE_STATE_FILE = "programs/update_state.json"  # where it was before


def parse_version(text):  # "v26.1" gives (26, 1), a text without numbers gives (0,)
    numbers = re.findall(r"\d+", text or "")
    return tuple(int(number) for number in numbers) if numbers else (0,)

def read_update_state():
    if not os.path.exists(UPDATE_STATE_FILE) and os.path.exists(OLD_UPDATE_STATE_FILE):
        os.makedirs(os.path.dirname(UPDATE_STATE_FILE), exist_ok=True)
        os.replace(OLD_UPDATE_STATE_FILE, UPDATE_STATE_FILE)
    if not os.path.exists(UPDATE_STATE_FILE):
        return {}
    with open(UPDATE_STATE_FILE, "r", encoding="utf-8") as state_file:
        return json.load(state_file)


def write_update_state(state):
    os.makedirs(os.path.dirname(UPDATE_STATE_FILE), exist_ok=True)
    with open(UPDATE_STATE_FILE, "w", encoding="utf-8") as state_file:
        json.dump(state, state_file, indent=4, ensure_ascii=False)


def fetch_latest_release():  # gets the latest release, including pre-releases
    response = requests.get(
        f"https://api.github.com/repos/{GITHUB_REPO}/releases",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"elmuth/{ELMUTH_VERSION}",
        },
        timeout=10,
    )
    response.raise_for_status()
    releases = response.json()
    if not releases:
        raise ValueError("No release found on GitHub")
    return releases[0]


def check_for_update():  # asks GitHub, stores the answer and returns it
    state = {
        "checked_at": datetime.datetime.now().strftime("%d/%m/%Y %H:%M"),
        "checked_ts": time.time(),
        "ok": False,
        "latest": None,
        "url": None,
        "notes": "",
    }
    try:
        release = fetch_latest_release()
        state.update(
            ok=True,
            latest=release.get("tag_name", ""),
            url=release.get("html_url", ""),
            notes=(release.get("body") or "")[:600],
        )
    except Exception as e:
        console_log("ERROR", f"Unable to check for updates : {e}")
    write_update_state(state)
    return state


def update_info():  # status for the card : available, current or unknown
    state = read_update_state()
    if not state.get("ok"):
        status = "unknown"
    elif parse_version(state["latest"]) > parse_version(ELMUTH_VERSION):
        status = "available"
    else:
        status = "current"
    return {
        "status": status,
        "latest": state.get("latest"),
        "url": state.get("url"),
        "notes": state.get("notes", ""),
        "checked_at": state.get("checked_at"),
    }


def update_checker_loop():
    while True:
        state = read_update_state()
        if time.time() - state.get("checked_ts", 0) > UPDATE_CHECK_SECONDS:
            check_for_update()
        time.sleep(3600)


def start_update_checker():  # started once, checks at startup then once a day
    if UPDATE_CHECKER["started"]:
        return
    UPDATE_CHECKER["started"] = True
    threading.Thread(target=update_checker_loop, daemon=True).start()


def update_register(app):
    app.jinja_env.globals["elmuth_version"] = ELMUTH_VERSION
    app.jinja_env.globals["update_info"] = update_info
    start_update_checker()

    @app.route("/settings/update/check", methods=["POST"])
    @flask_login.login_required
    def settings_update_check():
        check_for_update()
        return render_template("modules/settings_update.html")


# --- graphics settings of the playout : animation cache and program logo ---

CACHE_MIN = 32
CACHE_MAX = 1024
CACHE_DEFAULT = 128


def get_playout_config():  # the whole playout config, None if ffplayout does not answer
    try:
        response = requests.get(
            f"{readaddress()}/api/playout/config/{readid()}",
            headers=ffheaders(),
            timeout=5,
        )
        if response.status_code == 200:
            return response.json()
    except Exception as e:
        console_log("ERROR", f"Unable to read the graphics settings : {e}")
    return None


def get_processing(config):  # some versions wrap the processing part, some do not
    if isinstance(config.get("processing"), dict):
        return config["processing"]
    return config


def graphics_state():  # what the graphics card shows
    config = get_playout_config()
    processing = get_processing(config) if config else None
    if processing is None:
        return None
    return {
        "cache": processing.get("graphics_cache_mib", CACHE_DEFAULT),
        "cache_min": CACHE_MIN,
        "cache_max": CACHE_MAX,
        "logo_enabled": bool(processing.get("add_logo", False)),
        "logo_path": processing.get("logo") or processing.get("logo_path") or processing.get("logo_image") or "",
        "logo_high_quality": bool(processing.get("logo_high_quality", True)),
    }


def graphics_read_form(form):  # (payload per scope, errors)
    payload, errors = {}, []

    raw_cache = form.get("graphics_cache_mib", "").strip()
    if raw_cache:
        try:
            cache = int(raw_cache)
            if CACHE_MIN <= cache <= CACHE_MAX:
                payload["graphics_cache"] = {"graphics_cache_mib": cache}
            else:
                errors.append(f"Graphics : animation cache must be between {CACHE_MIN} and {CACHE_MAX} MiB")
        except ValueError:
            errors.append("Graphics : animation cache must be a whole number")

    logo_enabled = form.get("logo_enabled") == "on"
    logo_path = form.get("logo_path", "").strip()
    if logo_enabled and not logo_path:
        errors.append("Graphics : the program logo needs a graphic file")
    else:
        payload["logo"] = {
            "add_logo": logo_enabled,
            "logo": logo_path,
            "logo_high_quality": form.get("logo_high_quality") == "on",
        }
    return payload, errors


def graphics_apply(payload):  # sends each scope to ffplayout, returns the messages to show
    messages = []
    for scope, updates in (("graphics_cache", payload.get("graphics_cache")), ("logo", payload.get("logo"))):
        if not updates:
            continue
        config = get_playout_config()
        if config is None:
            messages.append({"type": "error", "text": "Graphics not saved, ffplayout did not answer"})
            continue
        get_processing(config).update(updates)
        try:
            response = requests.put(
                f"{readaddress()}/api/playout/config/{readid()}?scope={scope}",
                headers=ffheaders(),
                json=config,
                timeout=10,
            )
        except Exception as e:
            messages.append({"type": "error", "text": f"Graphics not saved, ffplayout did not answer : {e}"})
            continue
        if response.status_code not in (200, 201, 204):
            console_log("ERROR", f"Graphics settings refused ({response.status_code}) : {response.text}")
            messages.append({"type": "error", "text": f"Graphics not saved, refused by ffplayout ({response.status_code})"})
    if not messages:
        messages.append({"type": "success", "text": "Graphics saved"})
    return messages


# --- processing and recording of the playout : program format, VTT and recording ---

def get_codecs():  # the codec schema of the channel, None if ffplayout does not answer
    try:
        response = requests.get(
            f"{readaddress()}/api/playout/codecs/{readid()}",
            headers=ffheaders(),
            timeout=5,
        )
        if response.status_code == 200:
            return response.json().get("recording", {})
    except Exception as e:
        console_log("ERROR", f"Unable to read the codecs : {e}")
    return None


def setting_visible(setting, values):  # a setting can depend on another one, as in ffplayout
    condition = setting.get("visible_when")
    if not condition:
        return True
    return str(values.get(condition["key"], "")) == str(condition["value"])


def build_codec_options(settings, posted, stored, current_values=None):  # (options, errors) for one codec
    posted = posted or {}
    stored = stored or {}
    values = {}
    for setting in settings:
        key = setting["key"]
        raw = posted.get(key, "")
        if raw in (None, ""):
            raw = stored.get(key, setting.get("default"))
        if raw not in (None, ""):
            values[key] = str(raw)

    options, errors = {}, []
    for setting in settings:
        key = setting["key"]
        if key not in values or not setting_visible(setting, values):
            continue
        value = values[key]
        if setting.get("kind") == "select":
            allowed = [choice["value"] for choice in setting.get("choices", [])]
            if allowed and value not in allowed:
                errors.append(f"Recording : {setting.get('label', key)} has an unknown value")
                continue
        else:
            try:
                number = float(value)
            except ValueError:
                errors.append(f"Recording : {setting.get('label', key)} must be a number")
                continue
            if setting.get("minimum") is not None and number < setting["minimum"]:
                errors.append(f"Recording : {setting.get('label', key)} is below {setting['minimum']}")
                continue
            if setting.get("maximum") is not None and number > setting["maximum"]:
                errors.append(f"Recording : {setting.get('label', key)} is above {setting['maximum']}")
                continue
        options[key] = value

    schema_keys = {setting["key"] for setting in settings}
    options.update({key: value for key, value in stored.items() if key not in schema_keys})
    return options, errors


def codec_settings_for(codecs, name):  # the settings of one codec of the schema
    for codec in codecs.get("video", []) + codecs.get("audio", []):
        if codec.get("name") == name:
            return codec.get("settings", [])
    return []


def processing_state():  # what the processing card shows, None if ffplayout does not answer
    config = get_playout_config()
    if config is None:
        return None
    processing = get_processing(config)
    program = config.get("program", {})
    recording = config.get("recording", {})
    codecs = get_codecs()
    stored_video = recording.get("video_options", {}) or {}
    stored_audio = recording.get("audio_options", {}) or {}
    return {
        "width": program.get("width", 1920),
        "height": program.get("height", 1080),
        "fps": program.get("fps", 25),
        "vtt_enable": bool(processing.get("vtt_enable", False)),
        "vtt_dummy": processing.get("vtt_dummy", ""),
        "vtt_name": processing.get("vtt_name", ""),
        "vtt_language": processing.get("vtt_language", ""),
        "vtt_default": bool(processing.get("vtt_default", False)),
        "rec_enable": bool(recording.get("enable", False)),
        "rec_path": recording.get("path", ""),
        "rec_segment": recording.get("segment_duration", 300),
        "rec_retention": recording.get("retention_days", 0),
        "rec_free_space": recording.get("minimum_free_space_gb", 0),
        "rec_video_codec": recording.get("video_codec", ""),
        "rec_audio_codec": recording.get("audio_codec", ""),
        "rec_video_codecs": [(c["name"], c.get("display_name", c["name"])) for c in (codecs or {}).get("video", [])],
        "rec_audio_codecs": [(c["name"], c.get("display_name", c["name"])) for c in (codecs or {}).get("audio", [])],
        "rec_video_settings": [
            dict(setting, value=str(stored_video.get(setting["key"], setting.get("default", ""))))
            for setting in codec_settings_for(codecs or {}, recording.get("video_codec", ""))
            if setting_visible(setting, {k: str(v) for k, v in stored_video.items()} or {})
        ],
        "rec_audio_settings": [
            dict(setting, value=str(stored_audio.get(setting["key"], setting.get("default", ""))))
            for setting in codec_settings_for(codecs or {}, recording.get("audio_codec", ""))
            if setting_visible(setting, {k: str(v) for k, v in stored_audio.items()} or {})
        ],
    }


def processing_read_form(form):  # (changes to apply, errors)
    changes, errors = {}, {}

    def whole(name, label, minimum, maximum=None):
        raw = form.get(name, "").strip()
        if not raw:
            return None
        try:
            value = int(raw)
        except ValueError:
            errors.setdefault("messages", []).append(f"Processing : {label} must be a whole number")
            return None
        if value < minimum or (maximum is not None and value > maximum):
            upper = f" and {maximum}" if maximum is not None else ""
            errors.setdefault("messages", []).append(f"Processing : {label} must be at least {minimum}{upper}")
            return None
        return value

    program = {}
    width = whole("width", "width", 2, 8192)
    height = whole("height", "height", 2, 8192)
    if width is not None: program["width"] = width
    if height is not None: program["height"] = height
    raw_fps = form.get("fps", "").strip()
    if raw_fps:
        try:
            fps = float(raw_fps)
            if 1 <= fps <= 120:
                program["fps"] = fps
            else:
                errors.setdefault("messages", []).append("Processing : frame rate must be between 1 and 120")
        except ValueError:
            errors.setdefault("messages", []).append("Processing : frame rate must be a number")
    if program:
        changes["program"] = program

    changes["processing"] = {
        "vtt_enable": form.get("vtt_enable") == "on",
        "vtt_dummy": form.get("vtt_dummy", "").strip(),
        "vtt_name": form.get("vtt_name", "").strip(),
        "vtt_language": form.get("vtt_language", "").strip(),
        "vtt_default": form.get("vtt_default") == "on",
    }

    recording = {"enable": form.get("rec_enable") == "on", "path": form.get("rec_path", "").strip()}
    segment = whole("rec_segment", "segment duration", 1)
    retention = whole("rec_retention", "retention", 0)
    free_space = whole("rec_free_space", "minimum free space", 0)
    if segment is not None: recording["segment_duration"] = segment
    if retention is not None: recording["retention_days"] = retention
    if free_space is not None: recording["minimum_free_space_gb"] = free_space
    if recording["enable"] and not recording["path"]:
        errors.setdefault("messages", []).append("Recording : a recording path is needed when recording is enabled")

    config = get_playout_config()
    codecs = get_codecs()
    if config is None or codecs is None:
        errors.setdefault("messages", []).append("Recording : ffplayout did not answer, the codecs were not checked")
    else:
        stored = config.get("recording", {})
        for kind, field, options_field in (("video", "rec_video_codec", "video_options"), ("audio", "rec_audio_codec", "audio_options")):
            chosen = form.get(field, "").strip() or stored.get(field.replace("rec_", ""), "")
            names = [c["name"] for c in codecs.get(kind, [])]
            if chosen not in names:
                errors.setdefault("messages", []).append(f"Recording : unknown {kind} codec {chosen}")
                continue
            settings_list = codec_settings_for(codecs, chosen)
            same_codec = chosen == stored.get(field.replace("rec_", ""))
            posted = {}
            for setting in settings_list:
                value = form.get(f"{'vopt' if kind == 'video' else 'aopt'}__{setting['key']}")
                if value is not None:
                    posted[setting["key"]] = value
            base = stored.get(options_field, {}) if same_codec else {}
            options, option_errors = build_codec_options(settings_list, posted, base)
            errors.setdefault("messages", []).extend(option_errors)
            recording[field.replace("rec_", "")] = chosen
            recording[options_field] = options
    changes["recording"] = recording

    return changes, errors.get("messages", [])


def processing_apply(changes):  # the full config is read, the sections are changed and sent back
    config = get_playout_config()
    if config is None:
        return [{"type": "error", "text": "Processing not saved, ffplayout did not answer"}]
    for section, values in changes.items():
        if section == "processing":
            get_processing(config).update(values)
        else:
            config.setdefault(section, {}).update(values)
    try:
        response = requests.put(
            f"{readaddress()}/api/playout/config/{readid()}",
            headers=ffheaders(),
            json=config,
            timeout=15,
        )
    except Exception as e:
        return [{"type": "error", "text": f"Processing not saved, ffplayout did not answer : {e}"}]
    if response.status_code not in (200, 201, 204):
        console_log("ERROR", f"Processing refused ({response.status_code}) : {response.text}")
        return [{"type": "error", "text": f"Processing not saved, refused by ffplayout ({response.status_code})"}]
    data = response.json() if response.content else {}
    if isinstance(data, dict) and data.get("requires_restart"):
        return [{"type": "warning", "text": "Processing saved, a restart of the playout is needed for it to apply"}]
    return [{"type": "success", "text": "Processing saved"}]


# --- live ingest : the listeners of the channel, saved with PUT ?scope=ingest ---

INGEST_BACKENDS = ("rtmp", "srt", "ndi", "decklink")
INGEST_PRIORITY_MAX = 100


def ingest_state():  # the listeners as the card shows them, None if ffplayout does not answer
    config = get_playout_config()
    if config is None:
        return None
    listeners = (config.get("ingest") or {}).get("listeners", []) or []
    return [
        {
            "id": listener.get("id"),
            "enabled": bool(listener.get("enabled", False)),
            "name": listener.get("name", ""),
            "backend": listener.get("backend", "rtmp"),
            "identifier": listener.get("identifier", ""),
            "priority": listener.get("priority", 100),
            "idle_seconds": int(listener.get("idle_timeout_ms", 2000)) // 1000,
            "auto_takeover": bool(listener.get("auto_takeover", True)),
            "options": map_to_text(listener.get("options") or {}),
            "demuxer_options": map_to_text(listener.get("demuxer_options") or {}),
        }
        for listener in listeners
    ]


def map_to_text(values):  # {"a": "1"} -> "a=1"
    return "\n".join(f"{key}={value}" for key, value in values.items())


def text_to_map(text):  # "a=1" lines -> {"a": "1"}, raises ValueError on a line without "="
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if "=" not in line:
            raise ValueError(f"'{line}' is not a key=value line")
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def ingest_port(identifier, backend):  # the TCP port of a network listener, None otherwise
    if backend not in ("rtmp", "srt"):
        return None
    try:
        return urlsplit(identifier).port
    except ValueError:
        return None


def new_prefixes(form, base):  # prefixes of the cards added with "+", each with a unique id
    found = []
    for key in form.keys():
        match = re.match(rf"^({re.escape(base)}[0-9a-f]+_)", key)
        if match and match.group(1) not in found:
            found.append(match.group(1))
    return found


def ingest_read_form(form, current):  # (listeners to save or None, risky changes, errors)
    errors, risky = [], []
    before = {listener["id"]: listener for listener in (current or [])}
    result = []
    next_id = max([listener["id"] for listener in (current or [])] + [0]) + 1

    rows = []
    for listener_id in before:
        rows.append((listener_id, f"ing_{listener_id}_"))
    for prefix in new_prefixes(form, "ing_new_"):
        if form.get(f"{prefix}identifier", "").strip() or form.get(f"{prefix}enabled") == "on" or form.get(f"{prefix}name", "").strip():
            rows.append((None, prefix))

    for listener_id, prefix in rows:
        if listener_id is not None and form.get(f"{prefix}remove") == "on":
            if before[listener_id]["enabled"]:
                risky.append(f"listener {before[listener_id]['name'] or listener_id} is removed while enabled")
            continue
        backend = form.get(f"{prefix}backend", "rtmp")
        identifier = form.get(f"{prefix}identifier", "").strip()
        name = form.get(f"{prefix}name", "").strip()
        enabled = form.get(f"{prefix}enabled") == "on"
        label = name or identifier or str(listener_id or "new")
        if backend not in INGEST_BACKENDS:
            errors.append(f"Ingest {label} : unknown backend {backend}")
            continue
        if enabled and not identifier:
            errors.append(f"Ingest {label} : an enabled listener needs an identifier")
            continue
        try:
            priority = int(form.get(f"{prefix}priority", "100") or 100)
            idle = int(form.get(f"{prefix}idle_seconds", "2") or 2)
        except ValueError:
            errors.append(f"Ingest {label} : priority and idle timeout must be whole numbers")
            continue
        if not 0 <= priority <= INGEST_PRIORITY_MAX:
            errors.append(f"Ingest {label} : priority must be between 0 and {INGEST_PRIORITY_MAX}")
            continue
        if idle < 1:
            errors.append(f"Ingest {label} : idle timeout must be at least 1 second")
            continue
        try:
            options = text_to_map(form.get(f"{prefix}options", ""))
            demuxer_options = text_to_map(form.get(f"{prefix}demuxer_options", ""))
        except ValueError as e:
            errors.append(f"Ingest {label} : {e}")
            continue

        new_id = listener_id if listener_id is not None else next_id
        if listener_id is None:
            next_id += 1
        listener = {
            "id": new_id,
            "enabled": enabled,
            "name": name,
            "backend": backend,
            "identifier": identifier,
            "priority": priority,
            "idle_timeout_ms": idle * 1000,
            "auto_takeover": form.get(f"{prefix}auto_takeover") == "on",
            "options": options,
            "demuxer_options": demuxer_options,
        }
        result.append(listener)

        old = before.get(listener_id)
        if old and old["enabled"]:
            for field, value in (("identifier", identifier), ("backend", backend)):
                if old[field] != value:
                    risky.append(f"listener {label}: {field} changes, the listener is reopened")
            if old["options"] != map_to_text(options) or old["demuxer_options"] != map_to_text(demuxer_options):
                risky.append(f"listener {label}: options change, the listener is reopened")

    ports = {}
    for listener in result:
        if not listener["enabled"]:
            continue
        port = ingest_port(listener["identifier"], listener["backend"])
        if port is None:
            continue
        key = (listener["backend"], port)
        if key in ports:
            errors.append(f"Ingest : {listener['backend']} port {port} is used twice")
        ports[key] = listener["id"]

    if len(result) > 8:
        errors.append("Ingest : a channel accepts up to eight live inputs")
    if errors:
        return None, risky, errors
    return result, risky, errors


def ingest_apply(listeners):  # sends the listeners only, the rest of the config is untouched
    config = get_playout_config()
    if config is None:
        return [{"type": "error", "text": "Ingest not saved, ffplayout did not answer"}]
    config.setdefault("ingest", {})["listeners"] = listeners
    try:
        response = requests.put(
            f"{readaddress()}/api/playout/config/{readid()}?scope=ingest",
            headers=ffheaders(),
            json=config,
            timeout=15,
        )
    except Exception as e:
        return [{"type": "error", "text": f"Ingest not saved, ffplayout did not answer : {e}"}]
    if response.status_code not in (200, 201, 204):
        console_log("ERROR", f"Ingest refused ({response.status_code}) : {response.text}")
        return [{"type": "error", "text": f"Ingest not saved, refused by ffplayout ({response.status_code})"}]
    return [{"type": "success", "text": "Ingest saved"}]


# --- outputs : the main output (config.output) and up to eight others (config.outputs), saved with the full PUT ---

OUTPUT_MODES = ("stream", "hls", "moq", "desktop")
OUTPUT_TYPES = ("rtmp", "srt", "udp", "custom")
OUTPUT_FORWARD_MODES = ("auto", "copy", "transcode")
OUTPUT_MAX = 8


def get_codec_families():  # the codec schema of every output family, None if ffplayout does not answer
    try:
        response = requests.get(
            f"{readaddress()}/api/playout/codecs/{readid()}",
            headers=ffheaders(),
            timeout=5,
        )
        if response.status_code == 200:
            return response.json()
    except Exception as e:
        console_log("ERROR", f"Unable to read the codecs : {e}")
    return None


def output_family(output):  # which codec list an output uses
    if output.get("mode") in ("hls", "moq"):
        return output["mode"]
    return output.get("stream_type") or "rtmp"


def output_codec_names(families, family, kind):
    return [codec["name"] for codec in (families or {}).get(family, {}).get(kind, [])]


def effective_options(settings, options):  # the values in use: stored value, or the default of the codec
    values = {setting["key"]: str(options.get(setting["key"], setting.get("default", ""))) for setting in settings}
    values.update({key: str(value) for key, value in options.items() if key not in values})
    return values


def output_row(key, output, families):  # one output as the card shows it
    family = output_family(output)
    family_schema = families.get(family, {})
    stored_video = output.get("video_options") or {}
    row = {
        "id": key,
        "real_id": output.get("id"),
        "main": key == "main",
        "label": output.get("label", ""),
        "enabled": bool(output.get("enabled", False)),
        "mode": output.get("mode", "stream"),
        "stream_type": output.get("stream_type") or "rtmp",
        "url_set": bool(output.get("stream_url")),
        "inherit_resolution": bool(output.get("inherit_resolution", True)),
        "width": output.get("width", 0),
        "height": output.get("height", 0),
        "fps": output.get("fps", 0),
        "video_codec": output.get("video_codec", ""),
        "audio_codec": output.get("audio_codec", ""),
        "audio_bitrate": output.get("audio_bitrate", 128),
        "video_settings": [
            dict(setting, value=str(stored_video.get(setting["key"], setting.get("default", ""))))
            for setting in codec_settings_for(family_schema, output.get("video_codec", ""))
            if setting_visible(setting, {k: str(v) for k, v in stored_video.items()})
        ],
        "video_names": output_codec_names(families, family, "video"),
        "audio_names": output_codec_names(families, family, "audio"),
        "forward_mode": output.get("forward_mode", "auto"),
        "forward_listener_id": output.get("forward_listener_id"),
        "encoding_source_id": output.get("encoding_source_id"),
        "hls_playlist_name": output.get("hls_playlist_name", ""),
        "hls_segment_duration": output.get("hls_segment_duration", 6),
        "hls_list_size": output.get("hls_list_size", 5),
        "protocol_options": map_to_text(output.get("protocol_options") or {}),
        "muxer_options": map_to_text(output.get("muxer_options") or {}),
    }
    row["video_pairs"] = [(name, name) for name in row["video_names"]]
    row["audio_pairs"] = [(name, name) for name in row["audio_names"]]
    for setting in row["video_settings"]:
        setting["choice_pairs"] = [(choice["value"], choice["label"]) for choice in setting.get("choices", [])]
    return row


def outputs_state():  # the main output first, then the others, None if ffplayout does not answer
    config = get_playout_config()
    families = get_codec_families()
    if config is None or families is None:
        return None
    stored = []
    if config.get("output"):
        stored.append(("main", config["output"]))
    stored += [(output.get("id"), output) for output in config.get("outputs", []) or []]
    rows = [output_row(key, output, families) for key, output in stored]
    for row in rows:
        row["encoding_pairs"] = [("", "Own encoding")] + [
            (str(other["real_id"]), other["label"]) for other in rows if other["real_id"] != row["real_id"]
        ]
    rtmp = families.get("rtmp", {})
    new_row = {
        "id": None, "real_id": None, "main": False, "label": "", "enabled": False, "mode": "stream", "stream_type": "rtmp", "url_set": False,
        "inherit_resolution": True, "width": 0, "height": 0, "fps": 0,
        "video_codec": (rtmp.get("video") or [{}])[0].get("name", ""),
        "audio_codec": (rtmp.get("audio") or [{}])[0].get("name", ""),
        "audio_bitrate": 128, "video_settings": [], "forward_mode": "auto", "forward_listener_id": None,
        "encoding_source_id": None, "hls_playlist_name": "", "hls_segment_duration": 6, "hls_list_size": 5,
        "protocol_options": "", "muxer_options": "",
        "video_names": [c["name"] for c in rtmp.get("video", [])],
        "audio_names": [c["name"] for c in rtmp.get("audio", [])],
        "encoding_pairs": [("", "Own encoding")] + [(str(r["real_id"]), r["label"]) for r in rows],
        "video_pairs": [(c["name"], c["name"]) for c in rtmp.get("video", [])],
        "audio_pairs": [(c["name"], c["name"]) for c in rtmp.get("audio", [])],
    }
    listener_ids = [listener.get("id") for listener in ((config.get("ingest") or {}).get("listeners") or [])]
    listener_pairs = [("", "Playout program")] + [(str(i), str(i)) for i in listener_ids]
    return {"rows": rows, "new_row": new_row, "listener_pairs": listener_pairs, "listener_ids": listener_ids, "families": families}


def output_rows(form, stored_main, stored_by_id):  # the rows of the form : (key, prefix, stored output)
    rows = []
    if stored_main:
        rows.append(("main", "out_main_", stored_main))
    rows += [(output_id, f"out_{output_id}_", stored_by_id[output_id]) for output_id in stored_by_id]
    for prefix in new_prefixes(form, "out_new_"):
        if form.get(f"{prefix}label", "").strip() or form.get(f"{prefix}stream_url", "").strip():
            rows.append((None, prefix, {}))
    return rows


def read_output_fields(form, prefix, stored, real_id, label, families, listener_ids, errors):  # the values of one output, None when it is not valid
    enabled = form.get(f"{prefix}enabled") == "on"
    mode = form.get(f"{prefix}mode", "stream")
    stream_type = form.get(f"{prefix}stream_type", "rtmp")
    if mode not in OUTPUT_MODES:
        errors.append(f"Output {label} : unknown mode {mode}")
        return None
    if mode == "stream" and stream_type not in OUTPUT_TYPES:
        errors.append(f"Output {label} : unknown stream type {stream_type}")
        return None

    stream_url = form.get(f"{prefix}stream_url", "").strip() or stored.get("stream_url", "")
    if mode == "stream" and enabled and not stream_url:
        errors.append(f"Output {label} : an enabled stream needs a target URL")
        return None
    if mode == "stream" and stream_type in ("rtmp", "srt", "udp") and stream_url and not stream_url.startswith(f"{stream_type}://"):
        errors.append(f"Output {label} : the target must start with {stream_type}://")
        return None

    family = mode if mode in ("hls", "moq") else stream_type
    family_schema = families.get(family, {})
    video_codec = form.get(f"{prefix}video_codec", "") or stored.get("video_codec", "")
    audio_codec = form.get(f"{prefix}audio_codec", "") or stored.get("audio_codec", "")
    if mode != "desktop":
        if video_codec not in output_codec_names(families, family, "video"):
            errors.append(f"Output {label} : unknown video codec {video_codec}")
            return None
        if audio_codec not in output_codec_names(families, family, "audio"):
            errors.append(f"Output {label} : unknown audio codec {audio_codec}")
            return None

    try:
        inherit = form.get(f"{prefix}inherit_resolution") == "on"
        width = int(form.get(f"{prefix}width", "0") or 0)
        height = int(form.get(f"{prefix}height", "0") or 0)
        fps = float(form.get(f"{prefix}fps", "0") or 0)
        audio_bitrate = int(form.get(f"{prefix}audio_bitrate", "128") or 128)
        segment = int(form.get(f"{prefix}hls_segment_duration", "6") or 6)
        list_size = int(form.get(f"{prefix}hls_list_size", "5") or 5)
    except ValueError:
        errors.append(f"Output {label} : sizes, rates and bitrates must be numbers")
        return None
    if not inherit and not (2 <= width <= 8192 and 2 <= height <= 8192 and width % 2 == 0 and height % 2 == 0):
        errors.append(f"Output {label} : width and height must be even numbers between 2 and 8192")
        return None
    if fps < 0 or fps > 120 or audio_bitrate < 0 or segment < 1 or list_size < 1:
        errors.append(f"Output {label} : frame rate, bitrate, segment and list size are out of range")
        return None
    hls_name = form.get(f"{prefix}hls_playlist_name", "").strip()
    if mode == "hls" and not hls_name:
        errors.append(f"Output {label} : an HLS output needs a playlist name")
        return None

    encoding_source = form.get(f"{prefix}encoding_source_id", "").strip()
    encoding_source_id = int(encoding_source) if encoding_source.isdigit() else None
    if encoding_source_id is not None and encoding_source_id == real_id:
        errors.append(f"Output {label} : an output cannot use its own encoding")
        return None
    listener_raw = form.get(f"{prefix}forward_listener_id", "").strip()
    forward_listener = int(listener_raw) if listener_raw.isdigit() else None
    if forward_listener is not None and forward_listener not in listener_ids:
        errors.append(f"Output {label} : unknown ingest listener {forward_listener}")
        return None
    forward_mode = form.get(f"{prefix}forward_mode", "auto")
    if forward_mode not in OUTPUT_FORWARD_MODES:
        errors.append(f"Output {label} : unknown forward mode {forward_mode}")
        return None

    try:
        protocol_options = text_to_map(form.get(f"{prefix}protocol_options", ""))
        muxer_options = text_to_map(form.get(f"{prefix}muxer_options", ""))
    except ValueError as e:
        errors.append(f"Output {label} : {e}")
        return None

    video_posted = {}
    for setting in codec_settings_for(family_schema, video_codec):
        value = form.get(f"vopt__{prefix}{setting['key']}")
        if value is not None:
            video_posted[setting["key"]] = value
    same_video = video_codec == stored.get("video_codec")
    video_options, video_errors = build_codec_options(
        codec_settings_for(family_schema, video_codec), video_posted,
        stored.get("video_options", {}) if same_video else {},
    )
    errors.extend(f"Output {label} : {e}" for e in video_errors)

    fields = {
        "label": label,
        "enabled": enabled,
        "mode": mode,
        "stream_type": stream_type,
        "stream_url": stream_url,
        "inherit_resolution": inherit,
        "width": stored.get("width", 0) if inherit else width,
        "height": stored.get("height", 0) if inherit else height,
        "fps": fps,
        "video_codec": video_codec,
        "video_options": video_options,
        "audio_codec": audio_codec,
        "audio_options": stored.get("audio_options", {}) if audio_codec == stored.get("audio_codec") else {},
        "audio_bitrate": audio_bitrate,
        "forward_mode": forward_mode,
        "forward_listener_id": forward_listener,
        "encoding_source_id": encoding_source_id,
        "hls_playlist_name": hls_name,
        "hls_segment_duration": segment,
        "hls_list_size": list_size,
        "protocol_options": protocol_options,
        "muxer_options": muxer_options,
    }
    return fields, family_schema


def used_size(item):  # an output that inherits the program size does not use its stored size
    return None if item.get("inherit_resolution") else (item.get("width"), item.get("height"))


def restart_risks(stored, output, family_schema, risky):  # the changes that restart an enabled output
    label = output["label"]
    for field in ("mode", "stream_type", "stream_url", "video_codec", "audio_codec"):
        if stored.get(field) != output.get(field):
            risky.append(f"output {label}: {field} changes, the output is restarted")
    if used_size(stored) != used_size(output):
        risky.append(f"output {label}: size changes, the output is restarted")
    if effective_options(codec_settings_for(family_schema, stored.get("video_codec", "")), stored.get("video_options", {})) != effective_options(codec_settings_for(family_schema, output["video_codec"]), output["video_options"]):
        risky.append(f"output {label}: encoder options change, the output is restarted")
    if not output["enabled"]:
        risky.append(f"output {label} is disabled")


def outputs_read_form(form, current):  # (main output, other outputs or None, risky changes, errors)
    errors, risky = [], []
    families = get_codec_families()
    config = get_playout_config()
    if families is None or config is None:
        return None, None, [], ["Outputs : ffplayout did not answer, the outputs were not saved"]
    stored_main = config.get("output") or {}
    stored_by_id = {output.get("id"): output for output in config.get("outputs", []) or []}
    listener_ids = {listener.get("id") for listener in ((config.get("ingest") or {}).get("listeners") or [])}
    next_id = max([output.get("id") or 0 for output in [stored_main] + list(stored_by_id.values())] + [0]) + 1

    main_output, others = None, []
    for key, prefix, stored in output_rows(form, stored_main, stored_by_id):
        if key is not None and key != "main" and form.get(f"{prefix}remove") == "on":
            if stored.get("enabled"):
                risky.append(f"output {stored.get('label') or key} is removed while enabled")
            continue
        real_id = stored.get("id") if key is not None else None
        label = form.get(f"{prefix}label", "").strip() or f"Output {real_id or 'new'}"
        parsed = read_output_fields(form, prefix, stored, real_id, label, families, listener_ids, errors)
        if parsed is None:
            continue
        fields, family_schema = parsed

        new_id = real_id if real_id is not None else next_id
        if real_id is None:
            next_id += 1
        output = dict(stored)
        output.update(dict(fields, id=new_id))
        if key == "main":
            main_output = output
        else:
            others.append(output)

        if real_id is not None and stored.get("enabled"):
            restart_risks(stored, output, family_schema, risky)

    if len(others) > OUTPUT_MAX - 1:
        errors.append(f"Outputs : a channel accepts up to {OUTPUT_MAX} outputs, the main one included")
    if errors:
        return None, None, risky, errors
    return (main_output if main_output is not None else (stored_main or None)), others, risky, errors


def outputs_apply(main_output, others):  # the full config is read, the main output and the list are written back
    config = get_playout_config()
    if config is None:
        return [{"type": "error", "text": "Outputs not saved, ffplayout did not answer"}]
    if main_output is not None:
        config["output"] = main_output
    config["outputs"] = others if others is not None else config.get("outputs", [])
    try:
        response = requests.put(
            f"{readaddress()}/api/playout/config/{readid()}",
            headers=ffheaders(),
            json=config,
            timeout=20,
        )
    except Exception as e:
        return [{"type": "error", "text": f"Outputs not saved, ffplayout did not answer : {e}"}]
    if response.status_code not in (200, 201, 204):
        console_log("ERROR", f"Outputs refused ({response.status_code}) : {response.text}")
        return [{"type": "error", "text": f"Outputs not saved, refused by ffplayout ({response.status_code})"}]
    data = response.json() if response.content else {}
    if isinstance(data, dict) and data.get("requires_restart"):
        return [{"type": "warning", "text": "Outputs saved, a restart of the channel is needed for them to apply"}]
    return [{"type": "success", "text": "Outputs saved"}]


def settings_register(app):
    update_register(app)
    app.jinja_env.globals["graphics_state"] = graphics_state
    app.jinja_env.globals["processing_state"] = processing_state
    app.jinja_env.globals["ingest_state"] = ingest_state
    app.jinja_env.globals["outputs_state"] = outputs_state

    @app.route("/settings/ingest/row", methods=["GET"])
    @flask_login.login_required
    def settings_ingest_row():  # an empty listener card, added with "+"
        return render_template("modules/settings_ingest.html", new_prefix=f"ing_new_{uuid.uuid4().hex[:8]}_")

    @app.route("/settings/outputs/row", methods=["GET"])
    @flask_login.login_required
    def settings_outputs_row():  # an empty output card, added with "+"
        state = outputs_state()
        if state is None:
            return "ffplayout did not answer", 503
        return render_template("modules/settings_outputs.html", new_prefix=f"out_new_{uuid.uuid4().hex[:8]}_", state=state)

    @app.route("/settings", methods=["GET"])
    @flask_login.login_required
    def settings_page():
        config = config_load()
        ffplayout_data, ffplayout_error = ffplayout_read()

        messages = session.pop("settings_messages", [])
        if ffplayout_error:
            messages.append(
                {
                    "type": "error",
                    "text": f"{ffplayout_error}. The settings of ffplayout can't be shown or saved.",
                }
            )

        return render_template(
            "settings.html",
            settings=settings_build(config, ffplayout_data),
            messages=messages,
        )

    @app.route("/settings/save", methods=["POST"])
    @flask_login.login_required
    def settings_save():
        config = config_load()
        errors, cleaned = settings_validate(request.form)
        audio_payload, audio_errors = audio_read_form(request.form)
        errors += audio_errors
        graphics_payload, graphics_errors = graphics_read_form(request.form)
        errors += graphics_errors
        processing_changes, processing_errors = processing_read_form(request.form)
        errors += processing_errors
        outputs_current = outputs_state()
        if outputs_current is None:
            errors.append("Outputs : ffplayout did not answer, the outputs were not saved")
            outputs_main, outputs_list, outputs_risky = None, None, []
        else:
            outputs_main, outputs_list, outputs_risky, outputs_errors = outputs_read_form(request.form, outputs_current)
            errors += outputs_errors
            if outputs_risky and request.form.get("out_confirm") != "on":
                errors.append("Outputs : " + "; ".join(outputs_risky) + ". Tick the confirmation to apply these changes")
        ingest_current = ingest_state()
        if ingest_current is None:
            # the listeners are unknown, they must not be sent back empty
            errors.append("Ingest : ffplayout did not answer, the listeners were not saved")
            ingest_listeners, ingest_risky = None, []
        else:
            ingest_listeners, ingest_risky, ingest_errors = ingest_read_form(request.form, ingest_current)
            errors += ingest_errors
            if ingest_risky and request.form.get("ing_confirm") != "on":
                errors.append("Ingest : " + "; ".join(ingest_risky) + ". Tick the confirmation to apply these changes")

        if errors:  # nothing is saved, and the page is shown again with what was typed
            ffplayout_data, ffplayout_error = ffplayout_read()
            settings = settings_build(config, ffplayout_data)
            for form_key in request.form:
                if form_key in settings and form_key not in (
                    "ff_overlay_preset",
                    "presets",
                ):
                    settings[form_key] = request.form[form_key]
            messages = [{"type": "error", "text": error} for error in errors]
            return render_template(
                "settings.html", settings=settings, messages=messages
            )

        messages = []
        current_user = ffplayout_user()
        link_changed = (
            cleaned["ff_base_url"] != config["ffplayout"]["base_url"]
            or cleaned["ff_channel_id"] != str(config["ffplayout"]["channel_id"])
            or cleaned["ff_user"] != current_user
            or cleaned["ff_password"] != ""
        )

        # the config of elmuth
        new_config = copy.deepcopy(config)
        port_changed = cleaned["server_port"] != str(config["server"]["port"])
        new_config["server"]["port"] = cleaned["server_port"]
        new_config["ffplayout"]["base_url"] = cleaned["ff_base_url"]
        new_config["ffplayout"]["channel_id"] = cleaned["ff_channel_id"]
        new_config["engine"].update(cleaned["engine"])
        new_config["logs"] = cleaned["logs"]
        new_config["epg"] = cleaned["epg"]
        new_config["addons"] = cleaned["addons"]
        new_config["addon_settings"] = {**new_config.get("addon_settings", {}), **cleaned["addon_settings"]}
        new_config["addons_enabled"] = cleaned["addons_enabled"]
        config_write(new_config)
        messages.append({"type": "success", "text": "Elmuth settings saved"})
        if port_changed:
            messages.append(
                {
                    "type": "warning",
                    "text": "The new port is used after a restart of elmuth",
                }
            )

        # the user and the password of ffplayout
        if cleaned["ff_user"] != current_user or cleaned["ff_password"] != "":
            try:
                credentials_update(
                    new_config["db"]["auth_path"],
                    cleaned["ff_user"],
                    cleaned["ff_password"],
                    readkey(),
                )
                messages.append(
                    {"type": "success", "text": "Ffplayout user and password saved"}
                )
            except Exception as e:
                console_log("ERROR", f"Error while saving the ffplayout user : {e}",
                )
                messages.append(
                    {
                        "type": "error",
                        "text": "The ffplayout user could not be saved, see the console",
                    }
                )
        if link_changed:
            forget_ffplayout_token()

        # the settings that are stored in ffplayout
        ffplayout_data, ffplayout_error = ffplayout_read()
        if ffplayout_error:
            messages.append(
                {
                    "type": "error",
                    "text": f"{ffplayout_error}. The settings of ffplayout were not saved.",
                }
            )
        else:
            messages += audio_apply(audio_payload, request.form.get("restart_if_running") == "on")
            messages += graphics_apply(graphics_payload)
            messages += processing_apply(processing_changes)
            if ingest_listeners is not None:
                messages += ingest_apply(ingest_listeners)
            if outputs_list is not None or outputs_main is not None:
                messages += outputs_apply(outputs_main, outputs_list)
            playout_config = ffplayout_data["config"]
            current_day_start = (
                normalize_time(
                    playout_config.get("playlist", {}).get("day_start") or ""
                )
                or ""
            )  # "now" counts as empty
            current_preset = playout_config.get("text", {}).get("preset_id")
            preset_ids = [preset.get("id") for preset in ffplayout_data["presets"]]

            changes = {}
            if cleaned["ff_day_start"] != current_day_start:
                changes["day_start"] = cleaned["ff_day_start"]
            if cleaned["ff_overlay_preset"] != current_preset:
                if (
                    cleaned["ff_overlay_preset"] is not None
                    and cleaned["ff_overlay_preset"] not in preset_ids
                ):
                    messages.append(
                        {
                            "type": "error",
                            "text": "This overlay preset does not exist in ffplayout",
                        }
                    )
                else:
                    changes["preset_id"] = cleaned["ff_overlay_preset"]

            effective_day_start = current_day_start
            if changes:
                saved, error_text, requires_restart = ffplayout_write(
                    playout_config, changes
                )
                if saved:
                    messages.append(
                        {"type": "success", "text": "Ffplayout settings saved"}
                    )
                    if requires_restart:
                        messages.append(
                            {
                                "type": "warning",
                                "text": "Ffplayout has to be restarted to use them. A restart interrupts the broadcast, do it when you can",
                            }
                        )
                    effective_day_start = changes.get("day_start", current_day_start)
                else:
                    messages.append(
                        {
                            "type": "error",
                            "text": f"Ffplayout settings were not saved : {error_text}",
                        }
                    )

            if effective_day_start not in ("", "00:00:00"):
                messages.append(
                    {
                        "type": "warning",
                        "text": "The playlist engine only plans blocks correctly when the day starts at 00:00:00",
                    }
                )

            if (
                new_config["ffplayout"].get("day_start", "") != effective_day_start
            ):  # keeps the local copy, used for the airing times
                new_config["ffplayout"]["day_start"] = effective_day_start
                config_write(new_config)

        session["settings_messages"] = messages
        tab = request.form.get("settings_tab", "elmuth")
        return redirect(f"/settings?tab={tab if tab in SETTINGS_TABS else 'elmuth'}")