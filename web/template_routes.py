import datetime
import time
import json
from urllib.parse import quote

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
from markupsafe import escape

from bcolors import console_log
import addon_loader
from media import load_medias
from ffplayout import ffheaders, readaddress, readconfig, readid
from planifier import get_distinct_values
from templates import (
    get_media_list_by_family,
    global_engine_mode,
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
from toast import with_toast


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
        "template_engine": addon_loader.load_selected("playlist").resolve_engine_mode(global_engine_mode(), data)[0],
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


def program_templates_routes_templates_page(app):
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
        return with_toast(
            render_template("modules/templates_list.html", templates=template_data),
            "Template created",
        )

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
        return with_toast(templates_render_modules(template_key), "Block added")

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
        return with_toast(templates_render_modules(template_key), "Block saved")

    @app.route("/templates/block_delete", methods=["POST"])
    @flask_login.login_required
    def templates_block_delete():
        template_key = request.args.get("name")
        block_index = int(request.args.get("index", 0))

        template_delete_block(template_key, block_index)
        return with_toast(templates_render_modules(template_key), "Block deleted")


def program_templates_routes_templates_options(app):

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
        check_date = request.args.get("check_date") or datetime.date.today().strftime(
            "%Y-%m-%d"
        )
        template = templates_soft().get(template_key) if template_key else None
        if not template:
            return make_response(
                '<div id="template-check" class="text-[10px] text-amber-400">Select a template in the list first.</div>'
            )
        result = addon_loader.load_selected("playlist").generate_playlist(
            template, check_date, load_medias(), readconfig().get("engine", {})
        )
        total_seconds = sum(
            float(item.get("out", 0)) - float(item.get("in", 0))
            for item in result.get("items", [])
        )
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

        t0 = time.perf_counter()
        result = addon_loader.load_selected("playlist").generate_playlist(
            template, target_date, medias, readconfig().get("engine", {})
        )
        gen_ms = (time.perf_counter() - t0) * 1000

        playlist_items = result.get("items", [])

        if not playlist_items:
            console_log(
                "WARN",
                f"Nothing generated for {target_date} ({gen_ms:.1f} ms), the playlist was not changed",
            )
            return "", 204

        headers = ffheaders()
        base = f"{readaddress()}/api/playlist/{readid()}"
        payload = {"channel": readid(), "date": target_date, "program": playlist_items}
        payload_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        t1 = time.perf_counter()
        try:
            push = requests.post(
                base, headers=headers, data=payload_bytes, timeout=10
            )
            push_ms = (time.perf_counter() - t1) * 1000
            console_log(
                "INFO",
                f"Playlist timing for {target_date}: engine={gen_ms:.1f} ms, push={push_ms:.1f} ms",
            )
            if push.status_code in [200, 201]:
                record_template_generation(template_key, target_date)
                session.pop("draft_playlist", None)
                session.pop("draft_deleted", None)
                console_log(
                    "INFO",
                    f"Playlist for {target_date} successfully generated and pushed to ffplayout!",
                )
            else:
                console_log(
                    "ERROR", f"Failed to push playlist to ffplayout: {push.text}"
                )
                size_kb = len(payload_bytes) // 1024
                return with_toast(
                    "",
                    f"Playlist of {target_date} not sent: {len(playlist_items)} items, "
                    f"{size_kb} KB, ffplayout refused ({push.status_code}). See the console.",
                ), 204
        except Exception as e:
            push_ms = (time.perf_counter() - t1) * 1000
            console_log(
                "ERROR",
                f"Playout communication error ({push_ms:.1f} ms): {e}",
            )
            return "", 204

        resp = Response("", 200)
        resp.headers["HX-Redirect"] = (
            f"/playout?playlist_date={target_date}&toast={quote('Playlist generated')}"
        )
        return resp



def program_templates_register(app):
    program_templates_routes_templates_page(app)
    program_templates_routes_templates_options(app)