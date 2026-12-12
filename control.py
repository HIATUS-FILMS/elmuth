import datetime
import io
import json
import logging
import os
import sqlite3
import tempfile
import uuid
from urllib.parse import quote

import flask_login
import requests
from cryptography.fernet import Fernet
from flask import (
    Flask,
    Response,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
)
from flask_login import LoginManager, UserMixin, login_user
from markupsafe import escape
from werkzeug.security import check_password_hash, generate_password_hash

from bcolors import console_log
from logs import cleanup_logs, log_settings, start_session
from config import config_soft
from databases import db_connect
from engine import generate_playlist, load_medias, resolve_engine_mode
from audio_settings import audio_register
from ffplayout import (
    ffheaders,
    getinfo_current_media,
    getinfo_current_playlist,
    readaddress,
    readconfig,
    readid,
    sendinfo_next,
    sendinfo_play,
    sendinfo_prev,
    sendinfo_stop,
)
from graphics import graphics_register
from media import init_db, media_agent, media_name
from planifier import (
    find_current_index,
    get_distinct_values,
    get_item_length,
    get_planned_starts,
    playlist_register,
    prepare_items,
)
from settings import settings_register
from toast import with_toast
from templates import (
    global_engine_mode,
    get_media_list_by_family,
    record_template_generation,
    template_add_block,
    template_create_new,
    template_delete,
    template_delete_block,
    template_rename,
    template_save_data,
    template_update_block,
    templates_soft,
)


def load_secret_key():
    config = config_soft()

    secret = config.get("server", {}).get("secret_key")
    if secret:
        return secret

    secret = os.urandom(24).hex()

    with open("settings/config.json", "r+", encoding="utf-8") as f:
        data = json.load(f)
        data.setdefault("server", {})["secret_key"] = secret
        f.seek(0)
        json.dump(data, f, indent=4, ensure_ascii=False)
        f.truncate()

    return secret

def get_mam_medias():
    medias_list = []
    try:
        with sqlite3.connect("databases/medias.db") as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM media")
            medias_list = cursor.fetchall()
    except Exception as e:
        console_log("ERROR", f"Error while reading media database : {e}")
    return medias_list

app = Flask(__name__)

app.secret_key = load_secret_key()

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login_page"


class User(UserMixin):
    def __init__(self, username):
        self.id = username


@login_manager.user_loader
def load_user(username):

    with db_connect() as authdb:

        cursor = authdb.cursor()
        cursor.execute(
            "SELECT username FROM el_credentials WHERE username = ?", (username,)
        )
        result = cursor.fetchone()

        if result:
            return User(result["username"])

        return None


def setup_status():
    config = config_soft()
    db_path = config["db"]["auth_path"]

    if (
        not os.path.exists(db_path) or os.path.getsize(db_path) == 0
    ):  # file does not exists or 0b in size
        return False

    try:
        with db_connect() as authdb:
            cursor = authdb.cursor()

            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='el_credentials';"
            )
            if not cursor.fetchone():
                return False

            cursor.execute("SELECT COUNT(*) FROM el_credentials")
            count = cursor.fetchone()[0]

            if count == 0:
                return False

    except Exception:
        return False

    return True


def templates_context(template_key):  # everything the editor and the inspector need
    template_info = templates_soft()
    data = template_info.get(template_key, {})

    last_end = "00:00:00"
    is_full = False
    if data and data.get("blocks"):
        last_end = data["blocks"][-1].get("time_end", "00:00:00")
        if last_end == "00:00:00" and len(data["blocks"]) > 0:
            is_full = True

    try:
        t = datetime.datetime.strptime(last_end, "%H:%M:%S")
        new_t = t + datetime.timedelta(hours=1)
        if last_end >= "23:00:00":
            next_time = "00:00:00"
        else:
            next_time = new_t.strftime("%H:%M:%S")
    except ValueError:
        next_time = "01:00:00"

    return {
        "data": data,
        "current_key": template_key,
        "global_engine": global_engine_mode(),
        "template_engine": resolve_engine_mode(global_engine_mode(), data)[0],
        "last_end": last_end,
        "next_time": next_time,
        "is_full": is_full,
        "families": get_distinct_values("fam"),
        "types": get_distinct_values("type"),
        "intros": get_media_list_by_family("Intro"),
        "outros": get_media_list_by_family("Outro"),
    }


def templates_render_modules(template_key):  # editor and inspector, swapped by htmx
    context = templates_context(template_key)

    editor_html = render_template(
        "modules/templates_editor.html", data=context["data"], current_key=template_key
    )

    inspector_module = render_template(
        "modules/templates_inspector.html",
        block=None,
        block_index=None,
        oob=True,
        **context,
    )

    return editor_html + inspector_module


def templates_block_form(template_key, block_index=None):  # the block form, empty to add or filled to edit
    context = templates_context(template_key)
    block = None
    if block_index is not None:
        blocks = context["data"].get("blocks", [])
        if 0 <= block_index < len(blocks):
            block = blocks[block_index]
        else:
            block_index = None
    return render_template(
        "modules/templates_block_form.html",
        block=block,
        block_index=block_index,
        **context,
    )


def webserver():

    session_log = start_session()
    cleanup_enabled, retention_days = log_settings()
    if cleanup_enabled:
        removed = cleanup_logs(retention_days)
        console_log("INFO", f"Log cleanup : {removed} log files older than {retention_days} days removed")
    console_log("INFO", f"Logs of this session : logs/{session_log}")

    if setup_status():
        init_db()
        media_agent()

    playlist_register(app)

    settings_register(app)

    graphics_register(app)

    audio_register(app)

    @app.route("/setup", methods=["GET", "POST"])
    def setup_page():
        if setup_status():
            return redirect("/login", code=302)

        if request.method == "POST":
            ffuser = request.form["ffuser"]
            ffkey = Fernet.generate_key().decode("utf-8")
            cipher_suite = Fernet(ffkey.encode("utf-8"))
            ffpassword_plain = request.form["ffpassword"]
            ffpassword_hashed = cipher_suite.encrypt(ffpassword_plain.encode("utf-8"))
            ffaddress = request.form["ffaddress"]
            eluser = request.form["eluser"]
            elpassword_plain = request.form["elpassword"]
            elpassword_hashed = generate_password_hash(
                elpassword_plain, method="pbkdf2:sha256"
            )

            def write_db():
                try:
                    with db_connect() as authdb:
                        cursor_auth = authdb.cursor()
                        cursor_auth.execute(
                            "INSERT INTO el_ffplayout (username, password) values (?, ?)",
                            (ffuser, ffpassword_hashed),
                        )
                        cursor_auth.execute(
                            "INSERT INTO el_credentials (username, password) values (?, ?)",
                            (eluser, elpassword_hashed),
                        )
                        console_log("INFO", "Database entries successfully written")
                except Exception as e:
                    console_log("ERROR", f"An error occurred while writing to db: {e}")

            write_db()
            with open("settings/config.json", "r+", encoding="utf-8") as f:
                data = json.load(f)
                data["ffplayout"]["base_url"] = ffaddress
                data["ffplayout"]["private_key"] = ffkey
                f.seek(0)
                json.dump(data, f, indent=4, ensure_ascii=False)
                f.truncate()
            return redirect("/login", code=302)
        return render_template("setup.html")

    @app.route("/login", methods=["GET", "POST"])
    def login_page():
        if request.method == "POST":
            loginuser = request.form["loginuser"]
            loginpassword = request.form["loginpassword"]

            def read_db():
                try:
                    with db_connect() as authdb:
                        cursor_auth = authdb.cursor()
                        cursor_auth.execute(
                            "SELECT password FROM el_credentials WHERE username = ?",
                            (loginuser,),
                        )
                        result = cursor_auth.fetchone()

                    if result is None:
                        return False

                    password_hash = (
                        result["password"]
                        if isinstance(result, sqlite3.Row)
                        else result[0]
                    )
                    return check_password_hash(password_hash, loginpassword)

                except Exception as e:
                    console_log("ERROR", f"Login error: {e}")
                    return False

            check_pass = read_db()
            if check_pass:
                user_obj = User(loginuser)
                login_user(user_obj)
                return redirect("/dashboard", code=302)
        return render_template("login.html")

    @app.route("/")
    @app.route("/dashboard", methods=["GET", "POST"])
    @flask_login.login_required
    def dashboard_page():
        # a new page starts with a fresh queue, so it scrolls to the item on air at its first load
        session.pop("queue_current", None)
        return render_template("dashboard.html", media=getinfo_current_media())

    @app.route("/dashboard/status")
    @flask_login.login_required
    def dashboard_status():
        media_data = getinfo_current_media()
        if media_data:
            if "media" in media_data and "source" in media_data["media"]:
                file_path = media_data["media"]["source"]
                file_name = os.path.splitext(os.path.basename(file_path))[0]
                media_data["media"]["title"] = file_name
                return jsonify(media_data)
        return jsonify({"error": "Unable to fetch your data"}), 500

    @app.route("/dashboard/status/current_media")
    @flask_login.login_required
    def dashboard_status_curmed():
        media_data = getinfo_current_media()

        title = "Nothing is playing"

        if media_data:
            if "media" in media_data and "source" in media_data["media"]:
                file_path = media_data["media"]["source"]
                file_name = os.path.splitext(os.path.basename(file_path))[0]
                title = media_name(file_path) or file_name

        return title

    @app.route("/dashboard/status/current_elapsed")
    @flask_login.login_required
    def dashboard_status_curelap():
        media_data = getinfo_current_media()
        elapsed = 0.0

        if media_data:
            try:
                elapsed = float(media_data.get("elapsed", 0))
            except (ValueError, TypeError):
                elapsed = 0.0

        total_seconds = int(elapsed)
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        seconds = total_seconds % 60

        if hours > 0:
            return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
        else:
            return f"{minutes:02d}:{seconds:02d}"

    @app.route("/dashboard/status/current_remaining")
    @flask_login.login_required
    def dashboard_status_currem():
        media_data = getinfo_current_media()
        remaining = 0.0

        if media_data:
            try:
                duration = float(media_data.get("media", {}).get("duration", 0))
                elapsed = float(media_data.get("elapsed", 0))
                remaining = max(0, duration - elapsed)
            except (ValueError, TypeError):
                pass

        total_seconds = int(remaining)
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        seconds = total_seconds % 60

        if hours > 0:
            return f"Remaining time : {hours:02d}:{minutes:02d}:{seconds:02d}"
        else:
            return f"Remaining time : {minutes:02d}:{seconds:02d}"

    @app.route("/dashboard/status/current_duration")
    @flask_login.login_required
    def dashboard_status_curdur():
        media_data = getinfo_current_media()
        duration = 0.0

        if media_data:
            try:
                duration = float(media_data.get("media", {}).get("duration", 0))
            except (ValueError, TypeError):
                duration = 0.0

        minutes = int(duration // 60)
        seconds = int(duration % 60)
        return f"{minutes:02d}:{seconds:02d}"

    @app.route("/dashboard/status/progress")
    @flask_login.login_required
    def dashboard_status_progress():
        media_data = getinfo_current_media()

        duration = 0
        elapsed = 0

        if media_data:
            if "media" in media_data and "duration" in media_data["media"]:
                duration = media_data["media"]["duration"]
            if media_data and "elapsed" in media_data:
                elapsed = media_data["elapsed"]

        if duration > 0:
            progress = int((elapsed / duration) * 100)
        else:
            progress = 0
        return f'<div class="bg-blue-500 h-full transition-all duration-450" style="width: {progress}%;" hx-get="/dashboard/status/progress" hx-trigger="every 0.5s" hx-swap="outerHTML"></div>'

    @app.route("/dashboard/status/playlist_remaining")
    @flask_login.login_required
    def playlist_remaining():
        try:
            playlist_data = getinfo_current_playlist()
            current_media = getinfo_current_media()

            if not playlist_data or "program" not in playlist_data:
                return jsonify({"remaining": "00:00:00:000"})

            items = playlist_data.get("program", [])
            if not items:
                return jsonify({"remaining": "00:00:00:000"})

            current_index = None
            if current_media:
                current_index = find_current_index(
                    items, current_media, get_planned_starts(items)
                )

            if current_index is None:
                remaining_sec = sum(max(0.0, float(get_item_length(item))) for item in items)
            else:
                current_item = items[current_index]
                current_len = max(0.0, float(get_item_length(current_item)))
                elapsed_sec = 0.0
                if current_media and current_media.get("elapsed") is not None:
                    elapsed_sec = max(0.0, float(current_media["elapsed"]))
                current_rem = max(0.0, current_len - elapsed_sec)
                upcoming_rem = sum(
                    max(0.0, float(get_item_length(item)))
                    for item in items[current_index + 1 :]
                )
                remaining_sec = current_rem + upcoming_rem

            total_milliseconds = int(round(remaining_sec * 1000))
            hours = total_milliseconds // 3600000
            minutes = (total_milliseconds % 3600000) // 60000
            seconds = (total_milliseconds % 60000) // 1000
            milliseconds = total_milliseconds % 1000

            formatted_remaining = (
                f"{hours:02d}:{minutes:02d}:{seconds:02d}:{milliseconds:03d}"
            )

            return jsonify({"remaining": formatted_remaining})

        except Exception as e:
            console_log("ERROR", f"Error calculating playlist remaining time : {e}")
            return jsonify({"remaining": "00:00:00:000"})

    @app.route("/dashboard/running")
    @flask_login.login_required
    def dashboard_running():
        playlist_data = getinfo_current_playlist()

        if playlist_data:
            items = playlist_data.get("program", [])
            current_media = getinfo_current_media()
            current_index = None
            if current_media:
                current_index = find_current_index(
                    items, current_media, get_planned_starts(items)
                )

            next_index = current_index + 1 if current_index is not None else None

            for item_position, item in enumerate(items):
                if "source" in item:
                    item["is_current"] = item_position == current_index
                    item["is_next"] = item_position == next_index

                    file_path = item["source"]
                    file_name = os.path.splitext(os.path.basename(file_path))[0]
                    item["title"] = file_name

                    total_seconds = int(round(get_item_length(item)))
                    hours = total_seconds // 3600
                    minutes = (total_seconds % 3600) // 60
                    seconds = total_seconds % 60

                    if hours > 0:
                        item["formatted_duration"] = (
                            f"{hours:02d}:{minutes:02d}:{seconds:02d}"
                        )
                    else:
                        item["formatted_duration"] = f"{minutes:02d}:{seconds:02d}"

            response = make_response(render_template("modules/playlist.html", playlist=items))
            if current_index is not None and session.get("queue_current") != current_index:
                # the item on air changed for this browser, htmx scrolls to it after the swap
                response.headers["HX-Reswap"] = "innerHTML show:#queue-current:top"
                session["queue_current"] = current_index
            return response

        return jsonify({"error": "Unable to fetch your data"}), 500

    @app.route("/stream/<path:filename>")
    def proxy_stream(filename):
        target_url = f"{readaddress()}/{filename}"

        try:
            req = requests.get(target_url, stream=True, timeout=10)
        except Exception as e:
            return Response(f"Error connecting to ffplayout: {e}", status=502)

        if filename.endswith(".m3u8"):
            content = req.text
            content = content.replace(readaddress(), "/stream")

            lines = content.splitlines()
            new_lines = []
            segments_count = 0

            for line in lines:
                if line.endswith(".ts"):
                    segments_count += 1

            kept_segments = 0
            for line in lines:
                if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
                    old_seq = int(line.split(":")[1])
                    new_seq = old_seq + max(0, segments_count - 5)
                    new_lines.append(f"#EXT-X-MEDIA-SEQUENCE:{new_seq}")
                elif line.endswith(".ts"):
                    kept_segments += 1
                    if kept_segments > segments_count - 5:
                        new_lines.append(line)
                elif not line.startswith("#EXTINF") and not line.endswith(".ts"):
                    if (
                        line.startswith("#EXTM3U")
                        or line.startswith("#EXT-X-VERSION")
                        or line.startswith("#EXT-X-TARGETDURATION")
                        or line.startswith("#EXT-X-DISCONTINUITY")
                    ):
                        new_lines.append(line)
                elif line.startswith("#EXTINF") and kept_segments >= segments_count - 5:
                    new_lines.append(line)

            content = "\n".join(new_lines) + "\n"

            response = Response(
                content,
                status=req.status_code,
                content_type="application/vnd.apple.mpegurl",
            )
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
            return response

        return Response(
            req.iter_content(chunk_size=65536),
            status=req.status_code,
            content_type=req.headers.get("content-type"),
        )

    @app.route("/dashboard/sse")
    @flask_login.login_required
    def dashboard_sse():
        url = f"{readaddress()}/api/generate-uuid"
        try:
            resp = requests.post(url, headers=ffheaders(), timeout=5)
            if resp.status_code != 200:
                return "UUID Error", 500
            uuid = resp.json().get("uuid")
        except Exception:
            return "ffplayout connection error", 500

        sse_url = f"{readaddress()}/data/event/{readid()}?endpoint=playout&uuid={uuid}&audio_meter=true"

        def generate():
            try:
                req = requests.get(sse_url, stream=True, timeout=60)
                for line in req.iter_lines():
                    if line:
                        line_str = line.decode("utf-8")
                        if line_str.startswith("data: {"):
                            try:
                                data = json.loads(line_str[6:])
                                audio_data = data.get("audio")
                                if audio_data:
                                    peak_db = float(audio_data.get("peak_db", -60.0))
                                    pct = max(
                                        0, min(100, int((peak_db + 60) / 60 * 100))
                                    )

                                    if pct < 70:
                                        color = "bg-emerald-500"
                                    elif pct < 90:
                                        color = "bg-yellow-400"
                                    else:
                                        color = "bg-red-500"

                                    html = f'<div class="w-4 h-full bg-zinc-950 border border-zinc-800 rounded-lg relative overflow-hidden flex items-end shadow-inner"><div class="w-full {color} transition-all duration-75" style="height: {pct}%"></div></div>'

                                    yield f"event: vumeter\ndata: {html}\n\n"
                            except Exception as e:
                                console_log("ERROR", f"SSE parsing error: {e}")
            except Exception as e:
                console_log("ERROR", f"SSE connection error: {e}")

        return Response(generate(), content_type="text/event-stream")

    @app.route("/dashboard/prev")  # action when previous button clicked
    @flask_login.login_required
    def dashboard_prev():
        result = sendinfo_prev()
        if result is None:
            return with_toast("", "ffplayout did not answer"), 204
        return with_toast("", 'Previous item'), 204

    @app.route("/dashboard/play")  # action when play button clicked
    @flask_login.login_required
    def dashboard_play():
        result = sendinfo_play()
        if result is None:
            return with_toast("", "ffplayout did not answer"), 204
        return with_toast("", 'Playout started'), 204

    @app.route("/dashboard/stop")  # action when stop button clicked
    @flask_login.login_required
    def dashboard_stop():
        result = sendinfo_stop()
        if result is None:
            return with_toast("", "ffplayout did not answer"), 204
        return with_toast("", 'Playout stopped'), 204

    @app.route("/dashboard/next")  # action when next button clicked
    @flask_login.login_required
    def dashboard_next():
        result = sendinfo_next()
        if result is None:
            return with_toast("", "ffplayout did not answer"), 204
        return with_toast("", 'Next item'), 204

    @app.route("/dashboard/text", methods=["GET", "POST"])  # ffplayout message data
    @flask_login.login_required
    def dashboard_form():

        headers = ffheaders()

        if request.method == "POST":
            message = request.form.get("message", "")
            font = request.form.get("font", "Font 1")
            font_size = request.form.get("font_size", "24")
            x_axis = request.form.get("x_axis", "center")
            y_axis = request.form.get("y_axis", "end:72")
            scroll = request.form.get("scroll", "Right to left")
            speed = request.form.get("speed", "100")
            txt_color = request.form.get("txt_color", "#ffffff")
            txt_opacity = request.form.get("txt_opacity", "1")
            bg_color = request.form.get("bg_color", "#000000")
            bg_opacity = request.form.get("bg_opacity", "0.8")
            border = request.form.get("border", "4")
            spacing = request.form.get("spacing", "4")
            repeat = request.form.get("repeat", "-1")

            background = request.form.get("background")
            bg_enabled = True if background else False

            data = {
                "text": message,
                "font_family": font,
                "font_size": int(font_size) if font_size.isdigit() else 24,
                "position_x": x_axis,
                "position_y": y_axis,
                "scroll_direction": scroll,
                "scroll_speed": int(speed) if speed.isdigit() else 100,
                "text_color": txt_color,
                "text_opacity": float(txt_opacity) if txt_opacity else 1.0,
                "background_color": bg_color,
                "background_opacity": float(bg_opacity) if bg_opacity else 0.8,
                "background_padding": int(border) if border.isdigit() else 4,
                "line_spacing": int(spacing) if spacing.isdigit() else 4,
                "scroll_repeat": int(repeat) if repeat.lstrip("-").isdigit() else -1,
                "background_enabled": bg_enabled,
            }

            url = readaddress() + "/api/control/" + readid() + "/text"

            sendinfo = requests.post(url, headers=headers, json=data, timeout=5)
            if sendinfo.status_code == 200:
                try:
                    payload = sendinfo.json()
                    resp = make_response(jsonify(payload), 200)
                except ValueError:
                    resp = make_response("", 204)
                resp.headers["HX-Trigger"] = json.dumps({"toast": "Message sent"})
                return resp

            resp = make_response("", sendinfo.status_code)
            resp.headers["HX-Trigger"] = json.dumps({"toast": "Failed to send message"})
            return resp

        return render_template("dashboard.html")

    @app.route("/playout", methods=["GET", "POST"])
    @flask_login.login_required
    def playout_page():
        selected_date = request.args.get(
            "playlist_date", datetime.date.today().strftime("%Y-%m-%d")
        )

        headers = ffheaders()
        url = f"{readaddress()}/api/playlist/{readid()}?date={selected_date}"

        playlist_items = []
        try:
            response = requests.get(url, headers=headers, timeout=5)
            if response.status_code == 200:
                data = response.json()
                playlist_items = data.get("program", [])

            for item in playlist_items:
                if "duration" in item:
                    total_seconds = int(item["duration"])
                    hours = total_seconds // 3600
                    minutes = (total_seconds % 3600) // 60
                    seconds = total_seconds % 60
                    if hours > 0:
                        item["formatted_duration"] = (
                            f"{hours:02d}:{minutes:02d}:{seconds:02d}"
                        )
                    else:
                        item["formatted_duration"] = f"{minutes:02d}:{seconds:02d}"
        except Exception as e:
            console_log(
                "ERROR", f"Error retrieving the playlist for {selected_date} : {e}"
            )

        playlist_items = prepare_items(playlist_items, selected_date)
        medias_list = []
        try:
            with sqlite3.connect("databases/medias.db") as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute("SELECT * FROM media")
                medias_list = cursor.fetchall()
        except Exception as e:
            console_log("ERROR", f"Error while reading media database : {e}")

        return render_template(
            "playout.html",
            media=getinfo_current_media(),
            medias=medias_list,
            playlist=playlist_items,
            selected_date=selected_date,
            templates=templates_soft(),
        )

    @app.route("/media/scan", methods=["POST"])
    @flask_login.login_required
    def scan_media():
        try:
            media_agent()
            return jsonify(
                {"success": True, "message": "Media database successfully loaded"}
            )
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route("/playout/filter")
    @flask_login.login_required
    def playout_filter():
        name_q = request.args.get("search_name", "").strip()
        season_q = request.args.get("search_season", "").strip()
        type_q = request.args.get("search_type", "").strip()
        family_q = request.args.get("search_family", "").strip()

        query = "SELECT * FROM media WHERE 1=1"
        params = []

        if name_q:
            pattern = "%" + name_q.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
            query += " AND (filename LIKE ? ESCAPE '!' OR COALESCE(medianame, '') LIKE ? ESCAPE '!')"
            params.extend([pattern, pattern])
        if season_q:
            query += " AND season LIKE ?"
            params.append(f"%{season_q}%")
        if type_q:
            query += " AND type LIKE ?"
            params.append(f"%{type_q}%")
        if family_q:
            query += " AND fam LIKE ?"
            params.append(f"%{family_q}%")

        medias_list = []
        try:
            with sqlite3.connect("databases/medias.db") as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute(query, params)
                medias_list = cursor.fetchall()
        except Exception as e:
            console_log("ERROR", f"Error while filtering media database : {e}")

        return render_template("modules/mam_items.html", medias=medias_list)

    @app.route("/playout/mam/upload", methods=["POST"])
    @flask_login.login_required
    def playout_mam_upload():
        uploaded = request.files.get("file")
        if not uploaded or not uploaded.filename:
            resp = make_response(
                render_template("modules/mam_items.html", medias=get_mam_medias()),
                200,
            )
            resp.headers["HX-Trigger"] = json.dumps({"toast": "No file selected"})
            return resp

        file_name = uploaded.filename
        batch_id = str(uuid.uuid4())
        chunk_size = 1024 * 1024  # 1 Mo

        url = f"{readaddress()}/api/file/{readid()}/upload"
        headers = dict(ffheaders())
        headers.pop("Content-Type", None)

        # kept in a temp file, so a big video is not held in memory
        with tempfile.TemporaryFile() as tmp:
            uploaded.save(tmp)
            total_size = tmp.tell()
            tmp.seek(0)

            try:
                for start in range(0, total_size, chunk_size):
                    end = min(start + chunk_size, total_size)
                    chunk_io = io.BytesIO(tmp.read(end - start))

                    files = {
                        "chunk": (
                            file_name,
                            chunk_io,
                            uploaded.mimetype or "application/octet-stream",
                        )
                    }
                    data = {
                        "fileName": file_name,
                        "start": str(start),
                        "end": str(end),
                        "size": str(total_size),
                        "batch_id": batch_id,
                    }

                    r = requests.put(
                        url, headers=headers, data=data, files=files, timeout=30
                    )
                    if r.status_code not in (200, 201, 204):
                        console_log(
                            "ERROR",
                            f"MAM upload failed ({r.status_code}) for {file_name}: {r.text}",
                        )
                        resp = make_response(
                            render_template(
                                "modules/mam_items.html", medias=get_mam_medias()
                            ),
                            200,
                        )
                        resp.headers["HX-Trigger"] = json.dumps({"toast": "Upload failed"})
                        return resp
            except requests.RequestException as e:
                console_log("ERROR", f"MAM upload error for {file_name}: {e}")
                resp = make_response(
                    render_template("modules/mam_items.html", medias=get_mam_medias()),
                    200,
                )
                resp.headers["HX-Trigger"] = json.dumps({"toast": "Upload failed"})
                return resp

        try:
            media_agent()
        except Exception as e:
            console_log("WARN", f"Upload succeeded but media_agent scan failed: {e}")

        resp = make_response(
            render_template("modules/mam_items.html", medias=get_mam_medias()), 200
        )
        resp.headers["HX-Trigger"] = json.dumps({"toast": "File uploaded"})
        return resp

    @app.route("/playout/playlist_copy", methods=["POST"])
    @flask_login.login_required
    def playout_playlist_copy():
        source_date = request.form.get("copy_date")
        target_date = request.form.get("playlist_date")

        if not source_date or not target_date or source_date == target_date:
            return "", 204

        headers = ffheaders()
        base = f"{readaddress()}/api/playlist/{readid()}"

        try:
            r = requests.get(f"{base}?date={source_date}", headers=headers, timeout=5)
            program = r.json().get("program", []) if r.status_code == 200 else []
            if not program:
                return "", 204

            payload = {"channel": readid(), "date": target_date, "program": program}
            requests.post(base, headers=headers, json=payload, timeout=10)
        except Exception as e:
            console_log("ERROR", f"Copy {source_date} -> {target_date} : {e}")
            return "", 204

        resp = Response("", 200)
        resp.headers["HX-Redirect"] = f"/playout?playlist_date={target_date}"
        return resp

    @app.route("/templates", methods=["GET", "POST"])
    @flask_login.login_required
    def templates_page():

        template_info = templates_soft()

        families_list = get_distinct_values("fam")
        types_list = get_distinct_values("type")

        return render_template(
            "templates.html",
            templates=template_info,
            families=families_list,
            types=types_list,
        )

    @app.route("/templates/create", methods=["POST"])
    @flask_login.login_required
    def templates_create():
        template_data = template_create_new()
        return with_toast(render_template("modules/templates_list.html", templates=template_data), 'Template created')

    @app.route("/templates/select", methods=["GET"])
    @flask_login.login_required
    def templates_select():
        return templates_render_modules(request.args.get("name"))

    @app.route("/templates/save", methods=["POST"])
    @flask_login.login_required
    def templates_save():
        template_key = request.form.get("template_key")
        template_save_data(request.form, template_key)
        return redirect("/templates")

    @app.route("/templates/rename", methods=["POST"])
    @flask_login.login_required
    def templates_rename():
        template_key = request.form.get("template_key")
        new_name = request.form.get("template_name", "").strip()

        if template_key and new_name:
            templates = template_rename(template_key, new_name)
            data = templates.get(template_key, {})

            editor_html = render_template(
                "modules/templates_editor.html", data=data, current_key=template_key
            )

            list_html = (
                '<div id="templates-list-panel" hx-swap-oob="innerHTML">'
                + render_template("modules/templates_list.html", templates=templates)
                + "</div>"
            )

            return with_toast(editor_html + list_html, "Template renamed")

        return redirect("/templates")

    @app.route("/templates/delete", methods=["POST"])
    @flask_login.login_required
    def templates_delete():
        template_key = request.form.get("template_key")
        selected_key = request.form.get("selected_template")
        templates = template_delete(template_key)

        if not request.headers.get("HX-Request"):
            # the delete button of the inspector is a plain form, it goes back to the page
            return redirect("/templates")

        list_html = render_template("modules/templates_list.html", templates=templates)
        if selected_key == template_key:
            # the template on screen was deleted, the editor goes back to its placeholder
            editor_html = render_template(
                "modules/templates_editor.html", data=None, current_key=None
            ).replace(
                'id="template-editor-container"',
                'id="template-editor-container" hx-swap-oob="outerHTML"',
                1,
            )
            return with_toast(list_html + editor_html, "Template deleted")
        return with_toast(list_html, "Template deleted")

    @app.route("/templates/block_add", methods=["POST"])
    @flask_login.login_required
    def templates_block_add():
        template_key = request.form.get("template_key")
        template_add_block(template_key, request.form)
        return with_toast(templates_render_modules(template_key), 'Block added')

    @app.route("/templates/block/new", methods=["GET"])
    @flask_login.login_required
    def templates_block_new():
        return templates_block_form(request.args.get("name"))

    @app.route("/templates/block/edit", methods=["GET"])
    @flask_login.login_required
    def templates_block_edit():
        return templates_block_form(
            request.args.get("name"), int(request.args.get("index", 0))
        )

    @app.route("/templates/block_update", methods=["POST"])
    @flask_login.login_required
    def templates_block_update():
        template_key = request.form.get("template_key")
        block_index = int(request.form.get("block_index", 0))
        template_update_block(template_key, block_index, request.form)
        return with_toast(templates_render_modules(template_key), 'Block saved')

    @app.route("/templates/block_delete", methods=["POST"])
    @flask_login.login_required
    def templates_block_delete():
        template_key = request.args.get("name")
        block_index = int(request.args.get("index", 0))

        template_delete_block(template_key, block_index)
        return with_toast(templates_render_modules(template_key), 'Block deleted')

    @app.route("/templates/options")
    @flask_login.login_required
    def templates_options():
        opt_type = request.args.get("type")
        if opt_type == "family":
            items = get_distinct_values("fam")
        else:
            items = get_distinct_values("type")

        return "".join(
            [
                f'<option value="{escape(item)}">{escape(item)}</option>'
                for item in items
            ]
        )

    @app.route("/templates/check", methods=["GET"])
    @flask_login.login_required
    def templates_check():  # dry run of one day : generates without sending anything to ffplayout
        template_key = request.args.get("selected_template") or request.args.get("name")
        check_date = request.args.get("check_date") or datetime.date.today().strftime("%Y-%m-%d")
        template = templates_soft().get(template_key) if template_key else None
        if not template:
            return make_response(
                '<div id="template-check" class="text-[10px] text-amber-400">Select a template in the list first.</div>'
            )
        result = generate_playlist(template, check_date, load_medias(), readconfig().get("engine", {}))
        total_seconds = sum(float(item.get("out", 0)) - float(item.get("in", 0)) for item in result.get("items", []))
        return render_template(
            "modules/templates_check.html",
            result=result,
            check_date=check_date,
            total_seconds=int(total_seconds),
        )

    @app.route("/templates/generate", methods=["POST"])
    @flask_login.login_required
    def templates_generate():
        template_key = request.form.get("template_key")
        target_date = request.form.get(
            "playlist_date", datetime.date.today().strftime("%Y-%m-%d")
        )

        templates = templates_soft()
        template = templates.get(template_key)

        if not template:
            return jsonify({"error": "Template not found"}), 404

        medias = load_medias()

        result = generate_playlist(
            template, target_date, medias, readconfig().get("engine", {})
        )

        playlist_items = result.get("items", [])

        if (
            not playlist_items
        ):  # nothing was generated, so the current playlist stays untouched
            console_log(
                "WARN",
                f"Nothing generated for {target_date}, the playlist was not changed",
            )
            return "", 204

        headers = ffheaders()
        base = f"{readaddress()}/api/playlist/{readid()}"
        payload = {"channel": readid(), "date": target_date, "program": playlist_items}

        try:
            push = requests.post(base, headers=headers, json=payload, timeout=10)
            if push.status_code in [200, 201]:
                record_template_generation(template_key, target_date)
                session.pop(
                    "draft_playlist", None
                )  # the drafts belonged to the old playlist
                session.pop("draft_deleted", None)
                console_log(
                    "INFO",
                    f"Playlist for {target_date} successfully generated and pushed to ffplayout!",
                )
            else:
                console_log(
                    "ERROR", f"Failed to push playlist to ffplayout: {push.text}"
                )
                size_kb = len(json.dumps(payload).encode("utf-8")) // 1024
                return with_toast(
                    "",
                    f"Playlist of {target_date} not sent: {len(playlist_items)} items, "
                    f"{size_kb} KB, ffplayout refused ({push.status_code}). See the console.",
                ), 204
        except Exception as e:
            console_log("ERROR", f"Playout communication error: {e}")
            return "", 204

        resp = Response("", 200)
        resp.headers["HX-Redirect"] = (
            f"/playout?playlist_date={target_date}&toast={quote('Playlist generated')}"
        )
        return resp

    server_config = readconfig().get("server", {})
    debug = str(server_config.get("debug", "false")).lower() == "true"

    console_log("INFO", f"The webserver was successfully loaded (debug={debug})")
    if not debug:  # no access line per request, only errors from the development server
        logging.getLogger("werkzeug").setLevel(logging.ERROR)
    app.run(debug=debug, port=int(server_config.get("port", 5000)))


if __name__ == "__main__":
    webserver()