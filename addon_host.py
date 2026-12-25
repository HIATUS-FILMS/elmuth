# the API an addon receives instead of importing the core : everything an addon may use is here

import functools
import io
import os
import threading
import time
import uuid

import flask_login
from flask import abort, render_template_string

import addon_loader
from bcolors import console_log

JOBS = []  # the periodic jobs of the addons, run by one thread
JOBS_STARTED = []


def needs(
    capability, neutral
):  # the method answers with a neutral value (neutral() or None) when the driver lacks the capability
    def decorator(method):
        @functools.wraps(method)
        def guarded(self, *args, **kwargs):
            if capability not in addon_loader.driver_capabilities():
                self.last_error = f"unsupported: {capability}"
                return neutral() if neutral else None
            return method(self, *args, **kwargs)

        return guarded

    return decorator


class Host:
    def __init__(self, app, category, name):
        self.app = app
        self.category = category
        self.name = name
        self.key = f"{category}/{name}"
        self.dir = os.path.abspath(
            os.path.join(addon_loader.ADDONS_DIR, category, name)
        )
        self.last_error = ""  # why ffplayout refused the last file or logo operation
        self.data_dir = os.path.join(
            self.dir, "data"
        )  # everything the addon keeps, kept out of git
        os.makedirs(self.data_dir, exist_ok=True)

    def capabilities(self):  # what the playout driver can do, sorted
        return sorted(addon_loader.driver_capabilities())

    def has(self, capability):  # True when the playout driver has it
        return capability in addon_loader.driver_capabilities()

    def log(self, level, text):  # a line of the Elmuth logs, with the name of the addon
        console_log(level, f"{self.name} : {text}")

    def enabled(self):  # False when the addon is switched off in Settings
        return addon_loader.enabled(self.category, self.name)

    def settings(
        self,
    ):  # the values of the card of the addon in Settings, with the defaults of its manifest
        from web.settings import config_load

        defaults = {
            field["key"]: field["default"]
            for field in addon_loader.settings_of(self.category, self.name)[0]
            if "default" in field
        }
        return {**defaults, **config_load().get("addon_settings", {}).get(self.key, {})}

    def use(
        self, key
    ):  # the services of another addon ("tools/webhooks"), None when it is off, missing or has none
        return addon_loader.use(key)

    def route(
        self, rule, login=True, **options
    ):  # a page or an action, 404 while the addon is switched off
        def decorator(function):
            @functools.wraps(function)
            def guarded(*args, **kwargs):
                if not self.enabled():
                    abort(404)
                return function(*args, **kwargs)

            view = flask_login.login_required(guarded) if login else guarded
            self.app.add_url_rule(
                rule,
                endpoint=f"addon_{self.category}_{self.name}_{function.__name__}",
                view_func=view,
                **options,
            )
            return function

        return decorator

    @property
    def request(
        self,
    ):  # the request of the route : .method, .args, .form, .files (get, getlist, in), an upload has .filename and .read()
        from flask import request

        return request

    def abort(self, status):  # ends the route with an HTTP status, 404 for example
        from flask import abort

        abort(status)

    def send_bytes(
        self, content, mimetype, download_name="", as_attachment=False
    ):  # answers with a file : the bytes, the type and a name when it is downloaded
        from flask import send_file

        return send_file(
            io.BytesIO(content),
            mimetype=mimetype,
            download_name=download_name or None,
            as_attachment=as_attachment,
        )

    def render(
        self, template, **context
    ):  # a template of the folder templates/ of the addon, it can extend base.html
        with open(
            os.path.join(self.dir, "templates", template), "r", encoding="utf-8"
        ) as template_file:
            return render_template_string(template_file.read(), **context)

    def page(
        self, template, section="", **context
    ):  # a whole page of Elmuth around the template of the addon, which is only what goes inside
        from flask import render_template, request

        if (
            section == "graphics"
        ):  # the tabs of the Graphics page, the active one is the page being shown
            tabs = [
                {"label": "Compositions", "url": "/graphics?tab=comps"},
                {"label": "Assets", "url": "/graphics?tab=assets"},
            ]
            tabs += [
                {"label": item["label"], "url": item["url"]}
                for item in addon_loader.ui_items("graphics_tab")
            ]
            for tab in tabs:
                tab["active"] = tab["url"] == request.path
            context["tabs"] = tabs
        body = self.render(template, **context)
        return render_template(
            "addon_page.html", body=body, clocks=section == "graphics"
        )

    def toast(self, html, message):  # the page with a message shown on top of it
        from toast import with_toast

        return with_toast(html, message)

    def every(
        self, seconds, function
    ):  # runs function() every x seconds while the addon is on, errors are logged
        JOBS.append(
            {
                "host": self,
                "seconds": seconds,
                "function": function,
                "last": time.time(),
            }
        )

    @needs("playlist", list)
    def playlist(
        self, date
    ):  # the items of the playlist of a day ("YYYY-MM-DD"), [] when there is none
        from media import connect_db
        from planifier import (
            add_media_info,
            fetch_api_items,
            get_item_length,
            get_planned_starts,
        )

        items = fetch_api_items(date)
        add_media_info(items)
        connect = connect_db()
        try:
            known = {
                row["filename"]: row
                for row in connect.execute(
                    "SELECT filename, medianame, firstaired FROM media"
                ).fetchall()
            }
        finally:
            connect.close()
        result = []
        for item, start in zip(items, get_planned_starts(items)):
            filename = os.path.basename(item.get("source", ""))
            row = known.get(filename)
            result.append(
                {
                    "title": (row["medianame"] if row and row["medianame"] else "")
                    or os.path.splitext(filename)[0],
                    "start": start,  # seconds
                    "end": start + get_item_length(item),
                    "type": item.get("type") or "",
                    "family": item.get("fam") or "",
                    "ad": bool(item.get("ad")),  # jingles, fillers
                    "first_aired": (
                        row["firstaired"] if row and row["firstaired"] else ""
                    ),  # empty when it never aired
                }
            )
        return result

    @needs("logo", None)
    def channel_logo(
        self,
    ):  # the bytes of the channel bug of ffplayout, None when there is none
        from web.graphics import fetch_media, get_logo_status

        return fetch_media(get_logo_status().get("source", "")) or None

    def answered(
        self, response, accepted=(200,)
    ):  # True when ffplayout accepted, the reason is kept in last_error when it did not
        if response.status_code in accepted:
            self.last_error = ""
        elif response.status_code == 403:
            self.last_error = "the host permissions of ffplayout do not allow this"
        else:
            self.last_error = f"ffplayout answered {response.status_code}"
        return response.status_code in accepted

    @needs("storage", dict)
    def permissions(
        self,
    ):  # what the host configuration of ffplayout allows, {} when it does not say
        import requests

        from ffplayout import ffheaders, readaddress

        try:
            response = requests.get(
                f"{readaddress()}/api/permissions", headers=ffheaders(), timeout=5
            )
            return response.json() if response.status_code == 200 else {}
        except (requests.RequestException, ValueError):
            return {}

    @needs("storage", None)
    def fetch_file(
        self, path
    ):  # the bytes of a file of the channel storage ("00-assets/logo.png"), None when ffplayout does not give it
        from media import fetch_media

        return fetch_media(path) or None

    @needs("playlist", None)
    def now_playing(
        self,
    ):  # the media on air : {"source", "title", "type", "family", "remaining"}, None when unknown
        from media import get_media_row, media_name
        from planifier import get_playout_state

        state = get_playout_state()
        if state and state.get(
            "live"
        ):  # a live input is on air, the clip of the playlist is only under it
            return {
                "source": "",
                "title": "Live input",
                "type": "LIVE",
                "family": "",
                "remaining": None,
                "live": True,
            }
        if not state or not state.get("current"):
            return None
        filename = os.path.basename(state["current"])
        row = get_media_row(filename)
        return {
            "source": state["current"],
            "title": media_name(state["current"]) or os.path.splitext(filename)[0],
            "type": row["type"] if row and row["type"] else "",
            "family": row["fam"] if row and row["fam"] else "",
            "remaining": state.get("remaining"),
            "live": False,
        }

    def media_values(
        self,
    ):  # {"types": [...], "families": [...]} used in the media of Elmuth
        from media import connect_db

        connect = connect_db()
        try:
            rows = connect.execute("SELECT DISTINCT type, fam FROM media").fetchall()
        finally:
            connect.close()
        return {
            "types": sorted({row["type"] for row in rows if row["type"]}),
            "families": sorted({row["fam"] for row in rows if row["fam"]}),
        }

    @needs("logo", str)
    def get_logo(
        self,
    ):  # the file of the channel bug in the configuration of ffplayout, "" when there is none
        from web.graphics import get_logo_status

        return get_logo_status().get("source", "") or ""

    @needs("logo", dict)
    def logo_layout(
        self,
    ):  # where the bug sits on the program : {"x", "y", "width", "opacity", "canvas": {"width", "height"}}
        from web.graphics import (
            DEFAULT_HEIGHT,
            DEFAULT_WIDTH,
            get_logo_config,
            graphics_load,
        )

        canvas = graphics_load().get("canvas") or {
            "width": DEFAULT_WIDTH,
            "height": DEFAULT_HEIGHT,
        }
        config = get_logo_config(canvas["width"])
        return {
            "x": config["position_x"],
            "y": config["position_y"],
            "width": config["width"],
            "opacity": config["opacity"],
            "canvas": canvas,
        }

    @needs("logo", bool)
    def set_logo(
        self, path
    ):  # True when ffplayout takes another file as channel bug, no restart needed
        import requests

        from ffplayout import ffheaders, readaddress, readid
        from web.graphics import get_playout_config, get_processing

        config = get_playout_config()
        if not config:
            return False
        processing = get_processing(config)
        processing[
            next(
                (
                    key
                    for key in ("logo", "logo_path", "logo_image")
                    if key in processing
                ),
                "logo",
            )
        ] = path
        try:
            response = requests.put(
                f"{readaddress()}/api/playout/config/{readid()}?scope=logo",
                headers=ffheaders(),
                json=config,
                timeout=10,
            )
        except requests.RequestException as e:
            self.log("ERROR", f"the channel bug could not be changed : {e}")
            return False
        if response.status_code != 200:
            self.log(
                "ERROR",
                f"ffplayout refused the channel bug {path} ({response.status_code})",
            )
        return self.answered(response)

    @needs("storage", bool)
    def upload_file(
        self, folder, filename, content
    ):  # True when ffplayout kept the file in a folder of its storage
        import requests

        from ffplayout import ffheaders, readaddress, readid

        headers = {
            key: value
            for key, value in ffheaders().items()
            if key.lower() != "content-type"
        }
        fields = {
            "fileName": filename,
            "start": "0",
            "end": str(len(content)),
            "size": str(len(content)),
            "batch_id": uuid.uuid4().hex,
        }
        try:
            response = requests.put(
                f"{readaddress()}/api/file/{readid()}/upload",
                params={"path": folder},
                headers=headers,
                data=fields,
                files={"chunk": (filename, content)},
                timeout=30,
            )
        except requests.RequestException as e:
            self.log("ERROR", f"the upload of {filename} failed : {e}")
            return False
        if response.status_code not in (200, 201, 204):
            self.log(
                "ERROR",
                f"ffplayout refused the upload of {filename} ({response.status_code})",
            )
        return self.answered(response, (200, 201, 204))

    @needs("storage", bool)
    def delete_file(
        self, path
    ):  # True when ffplayout removed the file, False when it could not
        import requests

        from ffplayout import ffheaders, readaddress, readid

        try:
            response = requests.post(
                f"{readaddress()}/api/file/{readid()}/remove",
                headers=ffheaders(),
                json={"source": path, "recursive": False},
                timeout=10,
            )
        except requests.RequestException:
            return False
        return self.answered(response)


def run_jobs(app):  # one pass over the jobs
    for job in JOBS:
        if not job["host"].enabled() or time.time() - job["last"] < job["seconds"]:
            continue
        job["last"] = time.time()
        try:
            with app.test_request_context():
                job["function"]()
        except Exception as e:
            job["host"].log("ERROR", f"job failed : {e}")


def start_jobs(app):  # one thread for all the jobs, only once
    if JOBS_STARTED:
        return
    try:
        from web.settings import config_load

        debug = (
            str(config_load().get("server", {}).get("debug", "false")).lower() == "true"
        )
    except Exception:
        debug = False
    if (
        debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true"
    ):  # the reloader starts two processes, only one runs the jobs
        return
    JOBS_STARTED.append(True)

    def loop():
        while True:
            time.sleep(5)
            run_jobs(app)

    threading.Thread(target=loop, daemon=True).start()