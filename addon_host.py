# the API an addon receives instead of importing the core : everything an addon may use is here

import functools
import os
import threading
import time

import flask_login
from flask import abort, render_template_string

import addon_loader
from bcolors import console_log

JOBS = []  # the periodic jobs of the addons, run by one thread
JOBS_STARTED = []


class Host:
    def __init__(self, app, category, name):
        self.app = app
        self.category = category
        self.name = name
        self.key = f"{category}/{name}"
        self.dir = os.path.abspath(
            os.path.join(addon_loader.ADDONS_DIR, category, name)
        )
        self.data_dir = os.path.join(
            self.dir, "data"
        )  # everything the addon keeps, kept out of git
        os.makedirs(self.data_dir, exist_ok=True)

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

    def render(
        self, template, **context
    ):  # a template of the folder templates/ of the addon, it can extend base.html
        with open(
            os.path.join(self.dir, "templates", template), "r", encoding="utf-8"
        ) as template_file:
            return render_template_string(template_file.read(), **context)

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

    def channel_logo(
        self,
    ):  # the bytes of the channel bug of ffplayout, None when there is none
        from web.graphics import fetch_media, get_logo_status

        return fetch_media(get_logo_status().get("source", "")) or None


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