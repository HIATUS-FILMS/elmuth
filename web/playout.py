import datetime
import io
import json
import sqlite3
import tempfile
import uuid

import flask_login
import requests
from flask import (
    Response,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
)

from bcolors import console_log
from ffplayout import (
    ffheaders,
    getinfo_current_media,
    readaddress,
    readid,
)
from media import connect_db, get_media_row, media_agent, set_media_graphics
from planifier import (
    STORAGE_ROOT,
    fetch_api_items,
    get_deleted,
    get_distinct_values,
    length_to_seconds,
    parse_playlist_file,
    prepare_items,
)
from templates import templates_soft
from toast import with_toast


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


def playout_routes_playout_page(app):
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
                        resp.headers["HX-Trigger"] = json.dumps(
                            {
                                "toast": "Upload refused, the host permissions of ffplayout do not allow it"
                                if r.status_code == 403
                                else "Upload failed"
                            }
                        )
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


def playout_routes_playout_playlist_copy(app):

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

    @app.route("/playout/playlist_load", methods=["GET"])
    @flask_login.login_required
    def playlist_load():
        select_date = request.args.get(
            "playlist_date", datetime.date.today().strftime("%Y-%m-%d")
        )
        playlist_items = prepare_items(fetch_api_items(select_date), select_date)

        if request.headers.get("HX-Request"):
            return render_template(
                "modules/playout_editor.html",
                playlist=playlist_items,
                selected_date=select_date,
            )

        return redirect(f"/playout?playlist_date={select_date}")

    @app.route("/playout/playlist_edit", methods=["POST"])
    @flask_login.login_required
    def playlist_edit():
        fetch = request.get_json()

        if not fetch:
            return jsonify({"status": "error", "message": "No data fetched"}), 400

        selected_date = fetch.get("date")
        new_order = fetch.get("order", [])

        if not new_order:  # never rewrites a playlist without a new order
            return jsonify({"status": "error", "message": "No order received"}), 400

        headers = ffheaders()
        url = f"{readaddress()}/api/playlist/{readid()}?date={selected_date}"

        try:
            response = requests.get(url, headers=headers)
            if response.status_code != 200:
                return (
                    jsonify(
                        {
                            "status": "error",
                            "message": "Could not fetch playlist from ffplayout",
                        }
                    ),
                    500,
                )

            data = response.json()
            api_items = data.get("program", [])

            reordered_program = [
                api_items[index] for index in new_order if 0 <= index < len(api_items)
            ]  # by position, so a repeated media keeps its own in and out
            if (
                not reordered_program
            ):  # nothing valid in the new order, so the playlist stays untouched
                return jsonify({"status": "error", "message": "Invalid order"}), 400

            data["program"] = reordered_program

            session.pop("draft_playlist", None)
            session.modified = True

            url_post = f"{readaddress()}/api/playlist/{readid()}"
            save_response = requests.post(url_post, headers=headers, json=data)

            if save_response.status_code in [200, 201]:
                console_log("INFO", f"Playlist reordered for {selected_date}")
                return jsonify({"status": "success", "message": "Order updated"}), 200
            else:
                console_log("ERROR", f"Error response : {save_response.text}")
                return (
                    jsonify(
                        {"status": "error", "message": "Failed to update ffplayout"}
                    ),
                    500,
                )

        except Exception as e:
            console_log(
                "ERROR", f"Error editing the playlist for {selected_date} : {e}"
            )
            return jsonify({"status": "error", "message": str(e)}), 500

    @app.route("/playout/playlist_import", methods=["POST"])
    @flask_login.login_required
    def playlist_import():  # replaces the playlist of the selected day with the uploaded JSON
        selected_date = request.form.get("playlist_date") or request.args.get("date")
        uploaded = request.files.get("file")
        if not selected_date or uploaded is None:
            return jsonify({"error": "Missing date or file"}), 400

        playlist, error = parse_playlist_file(uploaded.read(), selected_date)
        if error:
            response = make_response(
                render_template(
                    "modules/playout_editor.html",
                    playlist=prepare_items(fetch_api_items(selected_date), selected_date),
                    selected_date=selected_date,
                )
            )
            response.headers["HX-Trigger"] = json.dumps({"toast": error})
            return response

        try:
            save_response = requests.post(
                f"{readaddress()}/api/playlist/{readid()}",
                headers=ffheaders(),
                json=playlist,
                timeout=15,
            )
        except Exception as e:
            save_response = None
            error = f"ffplayout did not answer : {e}"

        if save_response is None or save_response.status_code not in (200, 201, 204):
            error = error or f"ffplayout refused the playlist ({save_response.status_code})"
            response = make_response(
                render_template(
                    "modules/playout_editor.html",
                    playlist=prepare_items(fetch_api_items(selected_date), selected_date),
                    selected_date=selected_date,
                )
            )
            response.headers["HX-Trigger"] = json.dumps({"toast": error})
            return response

        # the imported playlist replaces the drafts of the day, as a save does
        session.pop("draft_playlist", None)
        session.pop("draft_deleted", None)
        response = make_response(
            render_template(
                "modules/playout_editor.html",
                playlist=prepare_items(fetch_api_items(selected_date), selected_date),
                selected_date=selected_date,
            )
        )
        response.headers["HX-Trigger"] = json.dumps({"toast": f"Playlist imported for {selected_date}"})
        return response


def playout_routes_playlist_draft_add(app):

    @app.route("/playout/playlist_draft_add", methods=["POST"])
    @flask_login.login_required
    def playlist_draft_add():
        media_source = request.args.get("source")
        if not media_source:
            return "", 400

        if "draft_playlist" not in session:
            session["draft_playlist"] = []

        row = get_media_row(media_source)
        if row is None:
            return "", 404

        duration = row["duration"] or length_to_seconds(row["length"] or "00:00")
        folder = row["filepath"]
        full_path = (
            f"{STORAGE_ROOT}/{folder}/{media_source}"
            if folder
            else f"{STORAGE_ROOT}/{media_source}"
        )

        session["draft_playlist"].append(
            {
                "source": full_path,
                "title": media_source,
                "in": 0,
                "out": duration,
                "duration": duration,
            }
        )
        session.modified = True

        selected_date = (
            request.form.get("playlist_date")
            or request.args.get("date")
            or datetime.date.today().strftime("%Y-%m-%d")
        )

        return with_toast(render_template(
            "modules/playout_editor.html",
            playlist=prepare_items(fetch_api_items(selected_date), selected_date),
            selected_date=selected_date,
        ), 'Added to the playlist')

    @app.route("/playout/playlist_save_all", methods=["POST"])
    @flask_login.login_required
    def playlist_save_all():
        selected_date = request.form.get("playlist_date") or request.args.get("date")
        if not selected_date:
            return jsonify({"error": "Missing date"}), 400

        headers = ffheaders()
        url_get = f"{readaddress()}/api/playlist/{readid()}?date={selected_date}"

        try:
            response = requests.get(url_get, headers=headers)
            playlist_data = (
                response.json()
                if response.status_code == 200
                else {"date": selected_date, "program": []}
            )

            if "program" not in playlist_data:
                playlist_data["program"] = []

            deleted = get_deleted(selected_date)
            kept = [
                item
                for i, item in enumerate(playlist_data["program"])
                if i not in deleted
            ]
            playlist_data["program"] = kept + session.get("draft_playlist", [])

            url_post = f"{readaddress()}/api/playlist/{readid()}"
            save_response = requests.post(url_post, headers=headers, json=playlist_data)

            if save_response.status_code in [200, 201]:
                session.pop("draft_playlist", None)
                session.pop("draft_deleted", None)
                console_log("INFO", f"Playlist saved for {selected_date}")
                return with_toast("", "Playlist saved"), 204
            else:
                return jsonify({"error": "Failed to save"}), 500

        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route("/playout/inspect", methods=["GET"])
    @flask_login.login_required
    def playout_inspect():
        name = request.args.get("name", "")
        media = None
        if name:
            with connect_db() as db:
                media = db.execute(
                    "SELECT * FROM media WHERE filename = ?", (name,)
                ).fetchone()

        return render_template(
            "modules/playout_inspector.html",
            media=media,
            types=get_distinct_values("type"),
            families=get_distinct_values("fam"),
        )

    @app.route("/playout/playlist_draft_delete", methods=["POST"])
    @flask_login.login_required
    def playlist_draft_delete():

        selected_date = request.form.get("playlist_date")
        selected = request.form.get("selected", "")

        # checking if we detele a playlist item properly
        if not selected.startswith("playlist:"):
            return "", 204

        # split the string to get index number
        split_select = selected.split(":")
        index = int(split_select[1])

        # fetching items from ffplayout api first
        api_items = []
        headers = ffheaders()
        url = f"{readaddress()}/api/playlist/{readid()}?date={selected_date}"
        response = requests.get(url, headers=headers)
        if response.status_code == 200:
            api_items = response.json().get("program", [])

        # get session drafts
        drafts = session.get("draft_playlist", [])

        # if index is bigger than api items length,it is in the session draft
        if index >= len(api_items):
            draft_index = index - len(api_items)
            if 0 <= draft_index < len(drafts):
                drafts.pop(draft_index)
                session["draft_playlist"] = drafts
                session.modified = True
        else:
            # else, it is in the real api playlist, and we remove it there
            api_items.pop(index)
            playlist_data = {"date": selected_date, "program": api_items}
            url_post = f"{readaddress()}/api/playlist/{readid()}"
            requests.post(url_post, headers=headers, json=playlist_data)

        # mergeing everything
        full_items = api_items + session.get("draft_playlist", [])

        # recalculata durations like everywhere else
        for item in full_items:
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

        return with_toast(render_template(
            "modules/playout_editor.html",
            playlist=prepare_items(api_items, selected_date),
            selected_date=selected_date,
        ), 'Item removed')


def playout_routes_playlist_clear(app):

    @app.route("/playout/playlist_clear", methods=["POST"])
    @flask_login.login_required
    def playlist_clear():
        selected_date = request.form.get("playlist_date") or request.args.get("date")
        if not selected_date:
            return jsonify({"error": "Missing date"}), 400

        api_items = fetch_api_items(selected_date)

        session.pop("draft_playlist", None)
        session["draft_deleted"] = {
            "date": selected_date,
            "indices": list(range(len(api_items))),
        }
        session.modified = True

        return with_toast(render_template(
            "modules/playout_editor.html",
            playlist=prepare_items(api_items, selected_date),
            selected_date=selected_date,
        ), 'Playlist cleared')

    @app.route("/playout/playlist_download", methods=["GET"])
    @flask_login.login_required
    def playlist_download():
        selected_date = request.args.get(
            "playlist_date", datetime.date.today().strftime("%Y-%m-%d")
        )

        headers = ffheaders()
        url = f"{readaddress()}/api/playlist/{readid()}?date={selected_date}"

        try:
            response = requests.get(url, headers=headers)
            playlist_data = (
                response.json()
                if response.status_code == 200
                else {"date": selected_date, "program": []}
            )

            drafts = session.get("draft_playlist", [])
            if "program" in playlist_data:
                playlist_data["program"].extend(drafts)
            else:
                playlist_data["program"] = drafts

            json_str = json.dumps(playlist_data, indent=4, ensure_ascii=False)

            return Response(
                json_str,
                mimetype="application/json",
                headers={
                    "Content-Disposition": f"attachment;filename=playlist_{selected_date}.json"
                },
            )
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route("/playout/edit", methods=["GET", "POST"])  # metadata editor
    @flask_login.login_required
    def edit_form():
        target_filename = request.args.get("filename") or request.form.get("filename")

        if request.method == "POST":
            name = request.form.get("name", "") or None
            type = request.form.get("type", "")
            family = request.form.get("family", "")
            description = request.form.get("description", "")
            first = request.form.get("first", "") or None
            last = request.form.get("last", "") or None
            season = request.form.get("season", "")
            episode = request.form.get("episode", "")

            try:
                with connect_db() as authdb:
                    cursor_auth = authdb.cursor()
                    cursor_auth.execute(
                        """UPDATE media 
                        SET medianame = ?, type = ?, fam = ?, season = ?, episode = ?, description = ?, firstaired = ?, lastaired = ? 
                        WHERE filename = ?""",
                        (
                            name,
                            type,
                            family,
                            season,
                            episode,
                            description,
                            first,
                            last,
                            target_filename,
                        ),
                    )
                    authdb.commit()
            except Exception as e:
                console_log("ERROR", f"An error occurred while updating the media: {e}")

        return redirect("/playout")

    @app.route("/playout/media/graphics", methods=["POST"])
    @flask_login.login_required
    def playout_media_graphics():
        filename = request.form.get("filename", "")
        comp_id = request.form.get("composition", "")
        from web.graphics import get_compositions

        valid_ids = {comp["id"] for comp in get_compositions()}
        set_media_graphics(
            filename,
            comp_id if comp_id in valid_ids else None,
            request.form.get("ad") == "on",
        )
        return render_template(
            "modules/playout_graphics_settings.html", media=get_media_row(filename)
        )



def playout_register(app):
    playout_routes_playout_page(app)
    playout_routes_playout_playlist_copy(app)
    playout_routes_playlist_draft_add(app)
    playout_routes_playlist_clear(app)