# This manages the graphics data of elmuth: layers, compositions and the logo of ffplayout

import json
import os
import sqlite3
import threading
import time

import flask_login
import requests
from flask import jsonify, make_response, render_template, request, session

from bcolors import console_log
from ffplayout import ffheaders, readaddress, readid
from media import (
    fetch_media,
    get_media_row,
    mark_media_aired,
    media_name,
)
from planifier import get_playing_date, get_playout_state
from toast import with_toast

MAX_LAYERS = 8
DEFAULT_WIDTH = 1920
DEFAULT_HEIGHT = 1080
LOGO_HEIGHT = 120
MEDIA_LIMIT = 50


def to_int(value):
    return int(float(value or 0))


def even_size(value):  # ffplayout only accepts even sizes between 2 and 8192
    return max(2, min(8192, 2 * round(float(value) / 2)))


def parse_size(value):
    value = value.strip()
    try:
        return int(float(value)) if value else None
    except (ValueError, TypeError):
        return None


def parse_opacity(value, default=1.0):
    try:
        return min(1.0, max(0.0, float(value)))
    except (ValueError, TypeError):
        return default


TIMING_LIMIT = 3600.0  # seconds
SOURCE_ENDS = ("hide", "hold_last")


def parse_seconds(value, default=0.0):  # a number of seconds, from 0 to one hour
    try:
        return min(TIMING_LIMIT, max(0.0, round(float(value), 2)))
    except (ValueError, TypeError):
        return default


def read_timing(form):  # (settings, problem) of the timing and transition fields of a layer
    duration = parse_seconds(form.get("duration", "")) or None  # empty means until it is stopped
    if form.get("repeat_forever"):
        repeat = "forever"
    else:
        repeat = max(1, parse_size(form.get("repeat", "")) or 1)
    if repeat != 1 and duration is None:
        return {}, "Repeat needs a duration, or the graphic stays until it is stopped"
    source_repeat = parse_size(form.get("source_repeat", ""))
    source_end = form.get("source_end", "hide")
    return {
        "fade_in": parse_seconds(form.get("fade_in", "")),
        "fade_out": parse_seconds(form.get("fade_out", "")),
        "duration": duration,
        "pause": parse_seconds(form.get("pause", "")),
        "repeat": repeat,
        "source_repeat": max(1, source_repeat) if source_repeat else "forever",
        "source_end": source_end if source_end in SOURCE_ENDS else "hide",
        "high_quality": form.get("high_quality") == "on",
    }, ""


MEDIA_SIZES = {}  # sizes read by ffplayout, so a file is probed once


def get_media_size(source):
    try:
        with sqlite3.connect("databases/medias.db") as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT width, height FROM media WHERE filename = ?",
                (os.path.basename(source),),
            )
            row = cursor.fetchone()
            if row and row[0] > 0 and row[1] > 0:
                return row[0], row[1]
    except Exception as e:
        console_log("ERROR", f"Error while reading media size : {e}")
    if source in MEDIA_SIZES:
        return MEDIA_SIZES[source]
    size = probe_media_size(source)  # a file that is not in the media database yet, a bug that was just added
    if size[0] > 0:
        MEDIA_SIZES[source] = size
    return size


def get_media_list(search=""):  # media of the database, matched on the file name or on the MAM name
    medias_list = []
    try:
        with sqlite3.connect("databases/medias.db") as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            pattern = (
                "%"
                + search.strip()
                .replace("!", "!!")
                .replace("%", "!%")
                .replace("_", "!_")
                + "%"
            )
            cursor.execute(
                """SELECT * FROM media
                   WHERE filename LIKE ? ESCAPE '!' OR COALESCE(medianame, '') LIKE ? ESCAPE '!'
                   ORDER BY filename LIMIT ?""",
                (pattern, pattern, MEDIA_LIMIT),
            )
            medias_list = cursor.fetchall()
    except Exception as e:
        console_log("ERROR", f"Error while reading media database : {e}")
    return medias_list


def get_playout_config():
    url = f"{readaddress()}/api/playout/config/{readid()}"
    try:
        response = requests.get(url, headers=ffheaders(), timeout=5)
        if response.status_code == 200 and isinstance(response.json(), dict):
            return response.json()
    except Exception as e:
        console_log("ERROR", f"Error loading ffplayout config : {e}")
    return None


def get_processing(playout_config):
    if isinstance(playout_config.get("processing"), dict):
        return playout_config["processing"]
    return playout_config


def read_logo_status(processing):
    logo_source = (
        processing.get("logo")
        or processing.get("logo_path")
        or processing.get("logo_image")
        or ""
    )
    return {
        "configured": bool(str(logo_source).strip()),
        "source": str(logo_source).strip(),
        "enabled": bool(processing.get("add_logo", False)),
    }


def get_logo_status():
    playout_config = get_playout_config()
    if playout_config is None:
        return {"configured": False, "source": "", "enabled": False}
    return read_logo_status(get_processing(playout_config))


def parse_logo_position(position_text):
    if not position_text or ":" not in str(position_text):
        return 0, 0
    parts = str(position_text).split(":", 1)
    try:
        pos_x = int(float(parts[0].strip()))
    except (ValueError, TypeError):
        pos_x = 0
    try:
        pos_y = int(float(parts[1].strip()))
    except (ValueError, TypeError):
        pos_y = 0
    return pos_x, pos_y


def parse_logo_width(scale_text, canvas_width=DEFAULT_WIDTH):
    if not scale_text:
        return canvas_width
    width_part = str(scale_text).split(":", 1)[0].strip()
    if width_part.endswith("%"):
        try:
            percent = float(width_part[:-1].strip())
            return max(1, int(round(canvas_width * (percent / 100.0))))
        except (ValueError, TypeError):
            return canvas_width
    try:
        width = int(float(width_part))
        return width if width > 0 else canvas_width
    except (ValueError, TypeError):
        return canvas_width


def get_logo_config(canvas_width=DEFAULT_WIDTH):
    saved = (
        session.get("logo_settings")
        if isinstance(session.get("logo_settings"), dict)
        else {}
    )

    playout_config = get_playout_config()
    processing = get_processing(playout_config) if playout_config else {}
    status = read_logo_status(processing)

    pos_x, pos_y = parse_logo_position(processing.get("logo_position", "0:0"))
    width = parse_logo_width(processing.get("logo_scale", "10%:-1"), canvas_width)
    opacity = parse_opacity(processing.get("logo_opacity", 1.0), 1.0)
    dim = read_logo_dim()
    if dim is not None:
        opacity = dim["opacity"]
    high_quality = bool(processing.get("logo_high_quality", True))

    final_width = saved.get("width", width)
    final_source = status.get("source", "")
    orig_width, orig_height = get_media_size(final_source) if final_source else (0, 0)
    height = (
        int(round(orig_height * (final_width / orig_width)))
        if orig_width > 0
        else LOGO_HEIGHT
    )

    return {
        "configured": status.get("configured", False),
        "source": final_source,
        "enabled": status.get("enabled", False),
        "position_x": saved.get("position_x", pos_x),
        "position_y": saved.get("position_y", pos_y),
        "width": final_width,
        "height": height,
        "opacity": saved.get("opacity", opacity),
        "high_quality": saved.get("high_quality", high_quality),
    }


def logo_send(pos_x, pos_y, width, opacity):
    playout_config = get_playout_config()
    if playout_config is None:
        return False

    processing = get_processing(playout_config)
    processing["logo_position"] = f"{pos_x}:{pos_y}"
    processing["logo_scale"] = f"{width}:-1"
    dim = read_logo_dim()
    if dim is not None:
        # a logo dimmed by a Remove bug media keeps the wanted opacity for later
        write_logo_dim(opacity)
        opacity = 0
    processing["logo_opacity"] = opacity

    url = f"{readaddress()}/api/playout/config/{readid()}?scope=logo"
    try:
        put_response = requests.put(
            url, headers=ffheaders(), json=playout_config, timeout=5
        )
        if put_response.status_code in (200, 201, 204):
            return True
        console_log(
            "ERROR",
            f"Logo config PUT refused ({put_response.status_code}): {put_response.text}",
        )
    except Exception as e:
        console_log("ERROR", f"Error saving logo config : {e}")
    return False


def build_logo_graphics(logo_data, draft):
    canvas = draft.get("canvas", {"width": DEFAULT_WIDTH, "height": DEFAULT_HEIGHT})
    logo_layer = {
        "layer": "logo",
        "name": (
            logo_data["source"].split("/")[-1]
            if logo_data.get("configured")
            else "Logo"
        ),
        "visible": True,
        "settings": {
            "position_x": logo_data.get("position_x", 0),
            "position_y": logo_data.get("position_y", 0),
            "width": logo_data.get("width", 192),
            "height": logo_data.get("height", LOGO_HEIGHT),
            "opacity": logo_data.get("opacity", 1.0),
            "source": logo_data.get("source", ""),
        },
    }
    return {
        "name": "Logo",
        "is_logo": True,
        "revision": draft.get("revision", 0),
        "running": draft.get("running", False),
        "canvas": canvas,
        "layers": [logo_layer],
        "dirty": False,
    }


def normalize_canvas(canvas):
    if isinstance(canvas, (list, tuple)) and len(canvas) >= 2:
        try:
            return {"width": int(canvas[0]), "height": int(canvas[1])}
        except (ValueError, TypeError):
            pass
    if isinstance(canvas, dict):
        try:
            return {
                "width": int(canvas.get("width") or DEFAULT_WIDTH),
                "height": int(canvas.get("height") or DEFAULT_HEIGHT),
            }
        except (ValueError, TypeError):
            pass
    return {"width": DEFAULT_WIDTH, "height": DEFAULT_HEIGHT}


def normalize_layers(layers):
    normalized = []
    if not isinstance(layers, list):
        return normalized

    for layer in layers:
        if not isinstance(layer, dict):
            continue

        settings = (
            layer.get("settings") if isinstance(layer.get("settings"), dict) else {}
        )
        position = layer.get("position") or settings.get("position") or [0, 0]
        if isinstance(position, (list, tuple)) and len(position) >= 2:
            settings["position_x"] = position[0]
            settings["position_y"] = position[1]
        else:
            settings["position_x"] = 0
            settings["position_y"] = 0

        # ffplayout renders with `size`, the width and height fields can be stale
        size = settings.get("size")
        if isinstance(size, (list, tuple)) and len(size) >= 2:
            settings["width"] = size[0]
            settings["height"] = size[1]

        if "z_index" not in settings:
            settings["z_index"] = layer.get("z_index", 0)
        if "opacity" not in settings:
            settings["opacity"] = layer.get("opacity", 1)

        layer_id = (
            layer.get("layer") if layer.get("layer") is not None else layer.get("id")
        )
        normalized.append(
            {
                "layer": layer_id,
                "name": layer.get("name") or "",
                "settings": settings,
                "visible": layer.get("visible", True),
                "running": layer.get("running", False),
                "active": layer.get("active", False),
                "error": layer.get("error"),
            }
        )
    return normalized


def graphics_load():
    url = f"{readaddress()}/api/graphics/{readid()}"
    default = {
        "revision": 0,
        "running": False,
        "canvas": {"width": DEFAULT_WIDTH, "height": DEFAULT_HEIGHT},
        "layers": [],
    }
    try:
        response = requests.get(url, headers=ffheaders(), timeout=5)
        if response.status_code == 200 and isinstance(response.json(), dict):
            data = response.json()
            return {
                "revision": data.get("revision", 0),
                "running": data.get("running", False),
                "canvas": normalize_canvas(data.get("canvas")),
                "layers": normalize_layers(data.get("layers")),
            }
    except Exception as e:
        console_log("ERROR", f"Error loading graphics : {e}")
    return default


def get_live_layer_ids():  # ids of the layers stored in ffplayout, None if it does not answer
    url = f"{readaddress()}/api/graphics/{readid()}"
    try:
        response = requests.get(url, headers=ffheaders(), timeout=5)
        if response.status_code == 200 and isinstance(response.json(), dict):
            layers = response.json().get("layers", [])
            return {
                str(layer.get("layer"))
                for layer in layers
                if isinstance(layer, dict)
            }
    except Exception as e:
        console_log("ERROR", f"Unable to read the graphics : {e}")
    return None


def clear_layers(layer_ids):  # clears the layers that ffplayout stores, True if all of them are cleared
    live_ids = get_live_layer_ids()
    if live_ids is None:
        return False

    all_cleared = True
    for layer_id in layer_ids:
        if str(layer_id) in live_ids:
            all_cleared = graphics_send("clear", layer_id) and all_cleared
    return all_cleared


def graphics_send(action, layer_id=None, name="", settings=None):
    headers = ffheaders()
    url = f"{readaddress()}/api/graphics/{readid()}"

    revision = 0
    existing_layer = None
    try:
        get_response = requests.get(url, headers=headers, timeout=5)
        if get_response.status_code == 200:
            data = get_response.json()
            revision = data.get("revision", 0)
            if layer_id is not None and isinstance(data.get("layers"), list):
                for live_layer in data["layers"]:
                    live_id = (
                        live_layer.get("layer")
                        if live_layer.get("layer") is not None
                        else live_layer.get("id")
                    )
                    if str(live_id) == str(layer_id):
                        existing_layer = live_layer
                        break
    except Exception as e:
        console_log("WARN", f"Unable to read graphics revision : {e}")

    payload = {"action": action, "revision": revision}
    if layer_id is not None and str(layer_id) != "":
        payload["layer"] = int(layer_id)

    if action in ("save", "take", "update"):
        merged_settings = {}
        if existing_layer and isinstance(existing_layer.get("settings"), dict):
            merged_settings.update(existing_layer["settings"])
        if isinstance(settings, dict):
            settings = dict(settings)
            if "width" in settings and "height" in settings:
                settings["size"] = [
                    even_size(settings["width"]),
                    even_size(settings["height"]),
                ]
            merged_settings.update(settings)

        payload["name"] = (
            name
            or (existing_layer.get("name") if existing_layer else "")
            or f"Layer {layer_id}"
        )
        payload["settings"] = merged_settings

    try:
        send_response = requests.post(url, headers=headers, json=payload, timeout=5)
    except Exception as e:
        console_log(
            "ERROR",
            f"Graphics action '{action}' (layer {layer_id}) failed : {e}",
        )
        return False

    if send_response.status_code == 409:
        console_log("WARN", "Graphics revision out of date")
        return False
    if send_response.status_code not in (200, 201, 204):
        console_log(
            "ERROR",
            f"Graphics action '{action}' refused ({send_response.status_code}): {send_response.text}",
        )
        return False
    return True


def get_draft_graphics():
    if "draft_graphics" not in session or not isinstance(
        session.get("draft_graphics"), dict
    ):
        live = graphics_load()
        session["draft_graphics"] = {
            "revision": live.get("revision", 0),
            "running": live.get("running", False),
            "canvas": live.get(
                "canvas", {"width": DEFAULT_WIDTH, "height": DEFAULT_HEIGHT}
            ),
            "layers": live.get("layers", []),
            "dirty": False,
        }
        session.modified = True
    return session["draft_graphics"]


COMPOSITIONS_FILE = "programs/graphics_compositions.json"


def load_compositions():  # compositions saved in programs, None if there is no file yet
    if not os.path.exists(COMPOSITIONS_FILE):
        return None
    with open(COMPOSITIONS_FILE, "r", encoding="utf-8") as comp_file:
        return json.load(comp_file)


def save_compositions(compositions):  # compositions are shared by every browser, so they live in a file
    os.makedirs("programs", exist_ok=True)
    with open(COMPOSITIONS_FILE, "w", encoding="utf-8") as comp_file:
        json.dump(compositions, comp_file, indent=4, ensure_ascii=False)


def get_compositions():
    compositions = load_compositions()
    if not compositions:
        live = graphics_load()
        compositions = [
            {
                "id": "comp-1",
                "name": "Comp 1",
                "subtitle": "Current graphics session",
                "revision": live.get("revision", 0),
                "running": live.get("running", False),
                "canvas": live.get(
                    "canvas", {"width": DEFAULT_WIDTH, "height": DEFAULT_HEIGHT}
                ),
                "layers": live.get("layers", []),
                "dirty": False,
            }
        ]
        save_compositions(compositions)

    seen = set()
    changed = False
    for comp in compositions:
        if comp.get("id") in seen:
            comp["id"] = new_comp_id(compositions)
            changed = True
        seen.add(comp.get("id"))
    if changed:
        save_compositions(compositions)
    return compositions


def new_comp_id(compositions):  # first comp-N not used yet, deleting a comp does not reuse an id
    used = {comp.get("id") for comp in compositions}
    num = len(compositions) + 1
    while f"comp-{num}" in used:
        num += 1
    return f"comp-{num}"


def get_active_comp():
    compositions = get_compositions()
    active_id = session.get("active_comp_id")
    for comp in compositions:
        if comp.get("id") == active_id:
            return comp
    session["active_comp_id"] = compositions[0]["id"]
    session.modified = True
    return compositions[0]


def probe_media_size(source):  # width and height read by ffplayout, 0, 0 if unknown
    url = f"{readaddress()}/api/file/{readid()}/media-info"
    try:
        response = requests.post(
            url, headers=ffheaders(), json={"source": source}, timeout=10
        )
        if response.status_code == 200:
            data = response.json()
            if data.get("width") and data.get("height"):
                return int(data["width"]), int(data["height"])
    except Exception as e:
        console_log("WARN", f"Unable to read the size of {source} : {e}")
    return 0, 0


def get_left_tab():
    active_tab = request.args.get("tab", "comps")
    return active_tab if active_tab in ("assets", "comps") else "comps"


def render_comps_tab(logo, compositions, active_comp_id):
    return render_template(
        "modules/graphics_assets.html",
        active_left_tab="comps",
        medias=[],
        logo=logo,
        compositions=compositions,
        active_comp_id=active_comp_id,
    )


def canvas_oob(graphics_data):
    return (
        '<div id="graphics-canvas-panel" hx-swap-oob="innerHTML" class="flex flex-col h-full min-h-0">'
        + render_template("modules/graphics_canvas.html", graphics=graphics_data)
        + "</div>"
    )


def layers_oob(layers_html):
    return (
        '<div id="graphics-layers-panel" hx-swap-oob="innerHTML" class="overflow-y-auto flex-1">'
        + layers_html
        + "</div>"
    )


def layers_response(draft):
    return render_template("modules/graphics_layers.html", graphics=draft) + canvas_oob(
        draft
    )


def save_draft_and_comp(draft, dirty=True, running=None):
    for layer in draft.get("layers", []):
        settings = layer.get("settings") or {}
        if "width" in settings and "height" in settings:
            settings["width"] = even_size(settings["width"])
            settings["height"] = even_size(settings["height"])

    draft["dirty"] = dirty
    session["draft_graphics"] = draft

    compositions = get_compositions()
    active_id = session.get("active_comp_id")
    for comp in compositions:
        if comp.get("id") == active_id:
            comp["layers"] = draft.get("layers", [])
            comp["dirty"] = dirty
            if running is not None:
                comp["running"] = running
            break
    save_compositions(compositions)
    session.modified = True


def load_comp_into_draft(comp):
    session["draft_graphics"] = {
        "name": comp.get("name", "Comp 1"),
        "revision": comp.get("revision", 0),
        "running": comp.get("running", False),
        "canvas": comp.get(
            "canvas", {"width": DEFAULT_WIDTH, "height": DEFAULT_HEIGHT}
        ),
        "layers": comp.get("layers", []),
        "dirty": comp.get("dirty", False),
    }
    session.modified = True
    return session["draft_graphics"]


LOGO_DIM_FILE = "programs/logo_dim.json"  # opacity wanted for the logo, kept while it is dimmed
LOGO_WATCH_INTERVAL = 0.5  # seconds between two checks of the playout
LOGO_LEAD_SECONDS = 1.0  # the logo is hidden this long before a Remove bug media starts


def read_logo_dim():  # {"opacity": x} while the logo is dimmed, None otherwise
    if not os.path.exists(LOGO_DIM_FILE):
        return None
    with open(LOGO_DIM_FILE, "r", encoding="utf-8") as dim_file:
        return json.load(dim_file)


def write_logo_dim(opacity):
    os.makedirs("programs", exist_ok=True)
    with open(LOGO_DIM_FILE, "w", encoding="utf-8") as dim_file:
        json.dump({"opacity": opacity}, dim_file)


def clear_logo_dim():
    if os.path.exists(LOGO_DIM_FILE):
        os.remove(LOGO_DIM_FILE)


def put_logo_opacity(opacity):  # changes only the logo opacity, the rest of the config is kept
    playout_config = get_playout_config()
    if playout_config is None:
        return False
    get_processing(playout_config)["logo_opacity"] = opacity
    url = f"{readaddress()}/api/playout/config/{readid()}?scope=logo"
    try:
        response = requests.put(url, headers=ffheaders(), json=playout_config, timeout=5)
        return response.status_code in (200, 201, 204)
    except Exception as e:
        console_log("ERROR", f"Error changing the logo opacity : {e}")
    return False


def restore_logo_opacity():  # gives the wanted opacity back, the state is cleared only once ffplayout has it
    dim = read_logo_dim()
    if dim is None:
        return
    if put_logo_opacity(dim["opacity"]):
        clear_logo_dim()
        console_log("INFO", f"Logo opacity restored to {dim['opacity']}")


def is_remove_bug(source):  # the Remove bug flag of a media, from its file name
    if not source:
        return False
    row = get_media_row(os.path.basename(source))
    return bool(row and row["ad"])


def logo_apply(state):  # hidden during a Remove bug media and in the last second before one
    current_bug = is_remove_bug(state["current"])
    next_bug = is_remove_bug(state["next"])
    hide = current_bug or (next_bug and state["remaining"] <= LOGO_LEAD_SECONDS)
    dim = read_logo_dim()

    if hide and dim is None:
        playout_config = get_playout_config()
        if playout_config is None:
            return
        processing = get_processing(playout_config)
        if not processing.get("add_logo"):
            return
        wanted = parse_opacity(processing.get("logo_opacity", 1.0), 1.0)
        write_logo_dim(wanted)
        if put_logo_opacity(0):
            console_log("INFO", "Logo hidden for a Remove bug media")
        else:
            clear_logo_dim()
    elif not hide and dim is not None:
        restore_logo_opacity()


def set_composition_running(comp_id, running):  # takes or stops the layers of a saved composition
    compositions = get_compositions()
    comp = next((c for c in compositions if c.get("id") == comp_id), None)
    if comp is None:
        return False

    all_ok = True
    for layer in comp.get("layers", []):
        layer_id = layer.get("layer")
        if running:
            if layer.get("visible") is False:
                continue
            settings = dict(layer.get("settings") or {})
            pos_x = to_int(settings.get("position_x", 0))
            pos_y = to_int(settings.get("position_y", 0))
            settings["position"] = [pos_x, pos_y]
            settings["position_x"] = pos_x
            settings["position_y"] = pos_y
            ok = graphics_send(
                "take", layer_id, layer.get("name") or f"Layer {layer_id}", settings
            )
            if ok:
                layer["running"] = True
                layer["active"] = True
        else:
            if not layer.get("running"):
                continue
            ok = graphics_send("stop", layer_id)
            if ok:
                layer["running"] = False
                layer["active"] = False
        all_ok = all_ok and ok

    comp["running"] = any(layer.get("running") for layer in comp.get("layers", []))
    save_compositions(compositions)
    if not all_ok:
        console_log(
            "WARN", f"Some layers of {comp.get('name')} were refused by ffplayout"
        )
    return all_ok


LAST_ON_AIR = {"source": None}


def composition_apply(state):  # takes the composition linked to a media when it goes on air
    source = state["current"]
    if source == LAST_ON_AIR["source"]:
        return
    previous = LAST_ON_AIR["source"]
    LAST_ON_AIR["source"] = source

    previous_row = get_media_row(os.path.basename(previous)) if previous else None
    previous_comp = previous_row["composition_id"] if previous_row else None
    row = get_media_row(os.path.basename(source))
    comp_id = row["composition_id"] if row else None

    if previous_comp and previous_comp != comp_id:
        console_log(
            "INFO", f"Stopping composition {previous_comp}, its media left the air"
        )
        set_composition_running(previous_comp, False)
    if comp_id:
        console_log(
            "INFO", f"Taking composition {comp_id} for {os.path.basename(source)}"
        )
        set_composition_running(comp_id, True)


AIR_RESTART_TOLERANCE = 1.0  # seconds, elapsed going back by more than this means a new airing
LAST_AIRED = {"source": None, "elapsed": 0.0}


def air_apply(state):  # the first and last airing dates of the media on air
    source = state["current"]
    previous = dict(LAST_AIRED)
    LAST_AIRED.update(source=source, elapsed=state["elapsed"])

    same_media = source == previous["source"]
    restarted = state["elapsed"] < previous["elapsed"] - AIR_RESTART_TOLERANCE
    if same_media and not restarted:
        return
    mark_media_aired(os.path.basename(source), get_playing_date())


def watch_once():  # one check of the playout, shared by the logo, the compositions and the airings
    state = get_playout_state()
    if state is None:
        return  # ffplayout did not answer, nothing changes this time
    if state.get("live"):
        return  # a live input is on air, the clip of the playlist is not what the viewers see
    air_apply(state)
    logo_apply(state)
    composition_apply(state)


WATCH_ERROR = {"text": "", "time": 0.0}
WATCH_ERROR_SECONDS = 60  # the same error is logged once a minute, not twice a second


def log_watch_error(text):
    if text == WATCH_ERROR["text"] and time.time() - WATCH_ERROR["time"] < WATCH_ERROR_SECONDS:
        return
    WATCH_ERROR.update(text=text, time=time.time())
    console_log("ERROR", f"Playout watch : {text}")


def logo_watch_loop():
    from web.auth import setup_status

    while True:
        try:
            if setup_status():  # nothing to watch before the first setup
                watch_once()
        except Exception as e:
            log_watch_error(str(e))
        time.sleep(LOGO_WATCH_INTERVAL)


WATCHER = {"started": False}


def start_logo_watcher():  # started once, restores a logo left dimmed by a restart
    if WATCHER["started"]:
        return
    WATCHER["started"] = True
    restore_logo_opacity()
    threading.Thread(target=logo_watch_loop, daemon=True).start()
    console_log("INFO", "Playout watcher started")


def graphics_routes_graphics_page(app):
    start_logo_watcher()
    app.jinja_env.globals["max_layers"] = MAX_LAYERS
    app.jinja_env.globals["graphics_compositions"] = get_compositions
    app.jinja_env.globals["media_name"] = media_name

    @app.route("/graphics", methods=["GET"])
    @flask_login.login_required
    def graphics_page():
        if request.args.get("reset") == "1":
            session.pop("draft_graphics", None)
            session.modified = True

        return render_template(
            "graphics.html",
            graphics=get_draft_graphics(),
            medias=get_media_list(),
            logo=get_logo_status(),
            compositions=get_compositions(),
            active_left_tab=get_left_tab(),
            active_comp_id=get_active_comp().get("id"),
        )

    @app.route("/graphics/layers", methods=["GET"])
    @flask_login.login_required
    def graphics_layers_reload():
        return render_template(
            "modules/graphics_layers.html", graphics=get_draft_graphics()
        )

    @app.route("/graphics/action", methods=["POST"])
    @flask_login.login_required
    def graphics_action():
        draft = get_draft_graphics()
        draft.pop("error", None)
        layers = draft.setdefault("layers", [])
        canvas = draft.get("canvas", {"width": DEFAULT_WIDTH, "height": DEFAULT_HEIGHT})

        action = request.form.get("action", "update")
        layer_id_raw = request.form.get("layer", "")
        name = request.form.get("name", "")
        is_duplicate = request.form.get("duplicate") == "true"

        if action == "clear_all":
            if clear_layers([layer.get("layer") for layer in layers]):
                draft["layers"] = []
                save_draft_and_comp(draft, True)
            else:
                draft["error"] = "Could not clear the layers on ffplayout"
                session.modified = True
            return layers_response(draft)

        layer_index = None
        if layer_id_raw:
            for idx, item in enumerate(layers):
                if str(item.get("layer")) == str(layer_id_raw):
                    layer_index = idx
                    break

        layer_ids = [
            item.get("layer") for item in layers if isinstance(item.get("layer"), int)
        ]

        if is_duplicate and layer_index is not None:
            new_id = max(layer_ids + [0]) + 1
            if new_id <= MAX_LAYERS:
                source_layer = layers[layer_index]
                new_settings = dict(source_layer.get("settings") or {})
                pos_x = to_int(new_settings.get("position_x", 0)) + 20
                pos_y = to_int(new_settings.get("position_y", 0)) + 20
                new_settings["position_x"] = pos_x
                new_settings["position_y"] = pos_y
                new_settings["position"] = [pos_x, pos_y]

                layers.append(
                    {
                        "layer": new_id,
                        "name": (source_layer.get("name") or f"Layer {layer_id_raw}")
                        + " copy",
                        "settings": new_settings,
                        "visible": source_layer.get("visible", True),
                        "running": True,
                        "active": False,
                        "error": None,
                    }
                )
                save_draft_and_comp(draft, True)
            else:
                draft["error"] = f"Maximum of {MAX_LAYERS} layers reached"
            return layers_response(draft)

        if action == "clear" and layer_index is not None:
            if clear_layers([layers[layer_index].get("layer")]):
                layers.pop(layer_index)
                save_draft_and_comp(draft, True)
            else:
                draft["error"] = "Could not clear the layer on ffplayout"
                session.modified = True
            return layers_response(draft)

        if action == "visibility" and layer_index is not None:
            layers[layer_index]["visible"] = not layers[layer_index].get("visible", True)
            save_draft_and_comp(draft, True)
            return layers_response(draft)

        try:
            pos_x = to_int(request.form.get("position_x", 0))
            pos_y = to_int(request.form.get("position_y", 0))
            z_index = to_int(request.form.get("z_index", 1) or 1)
        except (ValueError, TypeError):
            pos_x, pos_y, z_index = 0, 0, 1

        opacity = parse_opacity(request.form.get("opacity", 1), 1.0)
        width_num = parse_size(request.form.get("width", ""))
        height_num = parse_size(request.form.get("height", ""))
        source = request.form.get("source", "")

        if layer_index is not None:
            layer = layers[layer_index]
            layer_settings = dict(layer.get("settings") or {})
            layer_settings["position_x"] = pos_x
            layer_settings["position_y"] = pos_y
            layer_settings["position"] = [pos_x, pos_y]
            layer_settings["opacity"] = opacity
            layer_settings["z_index"] = z_index
            if request.form.get("timing"):  # the timing fields are on the page
                timing, problem = read_timing(request.form)
                if problem:
                    draft["error"] = problem
                else:
                    layer_settings.update(timing)
            old_width = layer_settings.get("width") or 0
            old_height = layer_settings.get("height") or 0
            if width_num is not None:
                layer_settings["width"] = width_num
                if old_width > 0 and old_height > 0:
                    # the ratio is locked, so the height comes from the width
                    height_num = max(1, round(width_num * old_height / old_width))
            elif "width" not in layer_settings:
                layer_settings["width"] = canvas.get("width", DEFAULT_WIDTH)
            if height_num is not None:
                layer_settings["height"] = height_num
            elif "height" not in layer_settings:
                layer_settings["height"] = canvas.get("height", DEFAULT_HEIGHT)

            layer["name"] = name or layer.get("name") or f"Layer {layer.get('layer')}"
            layer["settings"] = layer_settings
            layers[layer_index] = layer
        else:
            try:
                new_id = int(layer_id_raw) if layer_id_raw else max(layer_ids + [0]) + 1
            except ValueError:
                new_id = 1

            if 1 <= new_id <= MAX_LAYERS and len(layers) < MAX_LAYERS:
                real_width, real_height = get_media_size(source) if source else (0, 0)
                if source and not real_width:
                    real_width, real_height = probe_media_size(source)
                if real_width:
                    # the ratio of the file is locked, the height follows the width
                    width_num = width_num or real_width
                    height_num = max(1, round(width_num * real_height / real_width))
                layers.append(
                    {
                        "layer": new_id,
                        "name": name or f"Layer {new_id}",
                        "settings": {
                            "position_x": pos_x,
                            "position_y": pos_y,
                            "position": [pos_x, pos_y],
                            "width": width_num
                            or real_width
                            or canvas.get("width", DEFAULT_WIDTH),
                            "height": height_num
                            or real_height
                            or canvas.get("height", DEFAULT_HEIGHT),
                            "opacity": opacity,
                            "z_index": z_index,
                            "source": source,
                        },
                        "visible": True,
                        "running": False,
                        "active": False,
                        "error": None,
                    }
                )
            else:
                draft["error"] = "Cannot add layer (limit reached or ID already in use)"

        save_draft_and_comp(draft, True)
        return layers_response(draft)


def graphics_routes_graphics_save(app):

    @app.route("/graphics/save", methods=["POST"])
    @flask_login.login_required
    def graphics_save():
        draft = get_draft_graphics()
        layers = draft.get("layers", [])

        all_saved = True
        for layer in layers:
            layer_id = layer.get("layer")
            layer_name = layer.get("name") or f"Layer {layer_id}"
            layer_settings = dict(layer.get("settings") or {})
            pos_x = to_int(layer_settings.get("position_x", 0))
            pos_y = to_int(layer_settings.get("position_y", 0))
            layer_settings["position"] = [pos_x, pos_y]
            layer_settings["position_x"] = pos_x
            layer_settings["position_y"] = pos_y

            if not graphics_send("save", layer_id, layer_name, layer_settings):
                all_saved = False
            if layer.get("visible") is False:
                graphics_send("visibility", layer_id, layer_name)

        if all_saved:
            compositions = get_compositions()
            active_id = session.get("active_comp_id")
            for comp in compositions:
                if comp.get("id") == active_id:
                    comp["layers"] = layers
                    comp["dirty"] = False
                    break
            save_compositions(compositions)
            session.pop("draft_graphics", None)
            session.modified = True
            return "", 204

        return jsonify({"error": "Failed to save"}), 500

    @app.route("/graphics/assets/filter", methods=["GET"])
    @flask_login.login_required
    def graphics_assets_filter():
        return render_template(
            "modules/graphics_assets_items.html",
            medias=get_media_list(request.args.get("search", "")),
            active_comp_id=(
                "logo"
                if session.get("active_comp_id") == "logo"
                else get_active_comp().get("id")
            ),
        )

    @app.route("/graphics/left_tab", methods=["GET"])
    @flask_login.login_required
    def graphics_left_tab():
        active_tab = get_left_tab()
        medias_list = get_media_list() if active_tab == "assets" else []
        active_id = (
            "logo"
            if session.get("active_comp_id") == "logo"
            else get_active_comp().get("id")
        )
        return render_template(
            "modules/graphics_assets.html",
            active_left_tab=active_tab,
            medias=medias_list,
            logo=get_logo_status(),
            compositions=get_compositions(),
            active_comp_id=active_id,
        )

    @app.route("/graphics/compositions/create", methods=["POST"])
    @flask_login.login_required
    def graphics_composition_create():
        compositions = get_compositions()
        active_comp = get_active_comp()
        next_num = len(compositions) + 1
        new_id = new_comp_id(compositions)

        new_comp = {
            "id": new_id,
            "name": f"Comp {next_num}",
            "subtitle": "Draft composition",
            "revision": active_comp.get("revision", 0),
            "running": active_comp.get("running", False),
            "canvas": dict(
                active_comp.get("canvas")
                or {"width": DEFAULT_WIDTH, "height": DEFAULT_HEIGHT}
            ),
            "layers": [],
            "dirty": True,
        }
        compositions.append(new_comp)
        save_compositions(compositions)
        session["active_comp_id"] = new_id
        session.modified = True

        graphics_data = load_comp_into_draft(new_comp)
        return with_toast(
            (
                render_comps_tab(get_logo_status(), compositions, new_id)
                + canvas_oob(graphics_data)
                + layers_oob(
                    render_template("modules/graphics_layers.html", graphics=graphics_data)
                )
            ),
            "Composition created",
        )

    @app.route("/graphics/compositions/play", methods=["POST"])
    @flask_login.login_required
    def graphics_composition_play():
        comp_id = request.form.get("comp_id", "")
        compositions = get_compositions()
        comp = next((c for c in compositions if c.get("id") == comp_id), None)
        if comp is None:
            return "", 404

        active_id = session.get("active_comp_id")
        is_active = comp_id == active_id

        # the active comp is played from the draft, the others from their saved layers
        draft = get_draft_graphics() if is_active else None
        draft_layers = draft.get("layers", []) if is_active else comp.get("layers", [])

        # a composition on air is stopped, otherwise it is taken
        stopping = comp.get("running", False)
        all_ok = True
        for layer in draft_layers:
            layer_id = layer.get("layer")
            if stopping:
                if not layer.get("running"):
                    continue
                ok = graphics_send("stop", layer_id)
                if ok:
                    layer["running"] = False
                    layer["active"] = False
            else:
                if layer.get("visible") is False:
                    continue

                layer_name = layer.get("name") or f"Layer {layer_id}"
                layer_settings = dict(layer.get("settings") or {})
                pos_x = to_int(layer_settings.get("position_x", 0))
                pos_y = to_int(layer_settings.get("position_y", 0))
                layer_settings["position"] = [pos_x, pos_y]
                layer_settings["position_x"] = pos_x
                layer_settings["position_y"] = pos_y

                ok = graphics_send("take", layer_id, layer_name, layer_settings)
                if ok:
                    layer["running"] = True
                    layer["active"] = True
            all_ok = all_ok and ok

        comp["running"] = any(layer.get("running") for layer in draft_layers)

        if is_active:
            draft.pop("error", None)
            draft["running"] = comp["running"]
            if not all_ok:
                draft["error"] = (
                    "Some layers could not be stopped"
                    if stopping
                    else "Some layers could not be played"
                )
            save_draft_and_comp(draft, dirty=not all_ok, running=comp["running"])
        else:
            save_compositions(compositions)
            session.modified = True

        response = render_comps_tab(get_logo_status(), compositions, active_id)
        if is_active:
            response += canvas_oob(draft) + layers_oob(
                render_template("modules/graphics_layers.html", graphics=draft)
            )
        return with_toast(
            response, "Composition on air" if comp["running"] else "Composition stopped"
        )


def graphics_routes_graphics_preview(app):

    @app.route("/graphics/preview", methods=["GET"])
    @flask_login.login_required
    def graphics_preview():
        source = request.args.get("source", "")
        ext = os.path.splitext(source.lower())[1]
        mimetypes = {".png": "image/png", ".gif": "image/gif", ".avif": "image/avif"}
        if ext not in mimetypes or ".." in source:
            return "", 404

        content = fetch_media(source)
        if content is None:
            return "", 404

        response = make_response(content)
        response.headers["Content-Type"] = mimetypes[ext]
        response.headers["Cache-Control"] = "private, max-age=300"
        return response

    @app.route("/graphics/compositions/select", methods=["GET"])
    @flask_login.login_required
    def graphics_composition_select():
        comp_id = request.args.get("comp_id", "")
        compositions = get_compositions()
        selected = compositions[0]
        for comp in compositions:
            if comp.get("id") == comp_id:
                selected = comp
                session["active_comp_id"] = comp_id
                session.modified = True
                break

        graphics_data = load_comp_into_draft(selected)
        return (
            render_comps_tab(get_logo_status(), compositions, selected["id"])
            + canvas_oob(graphics_data)
            + layers_oob(
                render_template("modules/graphics_layers.html", graphics=graphics_data)
            )
        )

    @app.route("/graphics/compositions/delete", methods=["POST"])
    @flask_login.login_required
    def graphics_composition_delete():
        comp_id = request.form.get("comp_id", "")
        compositions = get_compositions()
        active_id = session.get("active_comp_id")

        new_comps = [c for c in compositions if c.get("id") != comp_id]
        if len(new_comps) == len(compositions) or len(new_comps) == 0:
            return render_comps_tab(get_logo_status(), compositions, active_id)

        # layer ids are shared between compositions, so an id still on air
        # for another composition is kept
        removed = next(c for c in compositions if c.get("id") == comp_id)
        on_air_ids = {
            str(layer.get("layer"))
            for comp in new_comps
            if comp.get("running")
            for layer in comp.get("layers", [])
            if layer.get("running")
        }
        to_clear = [
            layer.get("layer")
            for layer in removed.get("layers", [])
            if str(layer.get("layer")) not in on_air_ids
        ]
        if not clear_layers(to_clear):
            response = make_response(
                render_comps_tab(get_logo_status(), compositions, active_id)
            )
            response.headers["HX-Trigger"] = json.dumps(
                {"toast": "Could not clear the layers on ffplayout"}
            )
            return response

        save_compositions(new_comps)
        if active_id == comp_id:
            new_active = new_comps[0]
            session["active_comp_id"] = new_active["id"]
            session.modified = True
            graphics_data = load_comp_into_draft(new_active)
            return (
                render_comps_tab(get_logo_status(), new_comps, new_active["id"])
                + canvas_oob(graphics_data)
                + layers_oob(
                    render_template(
                        "modules/graphics_layers.html", graphics=graphics_data
                    )
                )
            )

        session.modified = True
        return with_toast(
            render_comps_tab(get_logo_status(), new_comps, active_id),
            "Composition deleted",
        )

    @app.route("/graphics/logo/select", methods=["GET"])
    @flask_login.login_required
    def graphics_logo_select():
        session["active_comp_id"] = "logo"
        session.modified = True

        draft = get_draft_graphics()
        canvas = draft.get("canvas", {"width": DEFAULT_WIDTH, "height": DEFAULT_HEIGHT})
        logo_data = get_logo_config(canvas.get("width", DEFAULT_WIDTH))
        logo_graphics = build_logo_graphics(logo_data, draft)

        return (
            render_comps_tab(logo_data, get_compositions(), "logo")
            + canvas_oob(logo_graphics)
            + layers_oob(
                render_template(
                    "modules/graphics_logo.html",
                    logo=logo_data,
                    graphics=logo_graphics,
                    logo_saved=False,
                )
            )
        )


def graphics_routes_graphics_logo_save(app):

    @app.route("/graphics/logo/save", methods=["POST"])
    @flask_login.login_required
    def graphics_logo_save():
        draft = get_draft_graphics()
        canvas = draft.get("canvas", {"width": DEFAULT_WIDTH, "height": DEFAULT_HEIGHT})
        current = get_logo_config(canvas.get("width", DEFAULT_WIDTH))

        try:
            pos_x = max(
                0, to_int(request.form.get("position_x", current["position_x"]))
            )
            pos_y = max(
                0, to_int(request.form.get("position_y", current["position_y"]))
            )
            width = max(1, to_int(request.form.get("width") or current["width"]))
        except (ValueError, TypeError):
            pos_x, pos_y = current["position_x"], current["position_y"]
            width = current["width"]
        opacity = parse_opacity(
            request.form.get("opacity", current["opacity"]), current["opacity"]
        )

        session["logo_settings"] = {
            "position_x": pos_x,
            "position_y": pos_y,
            "width": width,
            "height": current.get("height", LOGO_HEIGHT),
            "opacity": opacity,
            "high_quality": current.get("high_quality", True),
        }
        session.modified = True

        logo_saved = logo_send(pos_x, pos_y, width, opacity)
        if logo_saved:
            session.pop("logo_settings", None)
            session.modified = True

        updated_logo = get_logo_config(canvas.get("width", DEFAULT_WIDTH))
        logo_graphics = build_logo_graphics(updated_logo, draft)

        response = make_response(
            render_template(
                "modules/graphics_logo.html",
                logo=updated_logo,
                graphics=logo_graphics,
                logo_saved=logo_saved,
            )
            + canvas_oob(logo_graphics)
        )
        if logo_saved:
            response.headers["HX-Trigger"] = '{"toast": "Logo settings saved"}'
        return response

    @app.route("/graphics/compositions/rename", methods=["POST"])
    @flask_login.login_required
    def graphics_composition_rename():
        new_name = request.form.get("name", "").strip()
        active_id = session.get("active_comp_id")

        if not new_name or active_id == "logo":
            return "", 204

        comps = get_compositions()
        for comp in comps:
            if comp.get("id") == active_id:
                comp["name"] = new_name
                break
        save_compositions(comps)

        draft = get_draft_graphics()
        draft["name"] = new_name
        session["draft_graphics"] = draft
        session.modified = True

        return with_toast(
            render_comps_tab(get_logo_status(), comps, active_id),
            "Composition renamed",
        )



def graphics_routes_register(app):
    graphics_routes_graphics_page(app)
    graphics_routes_graphics_save(app)
    graphics_routes_graphics_preview(app)
    graphics_routes_graphics_logo_save(app)