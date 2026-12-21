import json
import os

import flask_login
import requests
from flask import (
    Response,
    jsonify,
    make_response,
    render_template,
    request,
    session,
)

from bcolors import console_log
from ffplayout import (
    ffheaders,
    getinfo_current_media,
    getinfo_current_playlist,
    readaddress,
    readid,
    ignored_reason,
    sendinfo_next,
    sendinfo_play,
    sendinfo_prev,
    sendinfo_stop,
)
from media import media_name
from planifier import find_current_index, get_item_length, get_planned_starts
from toast import with_toast


def dashboard_routes_dashboard_page(app):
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
            if media_data.get("ingest"):
                title = "Live input"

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


def dashboard_routes_dashboard_running(app):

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


def dashboard_routes_dashboard_prev(app):

    @app.route("/dashboard/prev")  # action when previous button clicked
    @flask_login.login_required
    def dashboard_prev():
        result = sendinfo_prev()
        if result is None:
            return with_toast("", "ffplayout did not answer"), 204
        reason = ignored_reason(result)
        if reason:
            return with_toast("", f"Ignored, {reason}"), 204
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
        reason = ignored_reason(result)
        if reason:
            return with_toast("", f"Ignored, {reason}"), 204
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



def dashboard_register(app):
    dashboard_routes_dashboard_page(app)
    dashboard_routes_dashboard_running(app)
    dashboard_routes_dashboard_prev(app)