import hmac
import json
import os
import sqlite3
from urllib.parse import urlsplit

import requests
from cryptography.fernet import Fernet
from flask import redirect, render_template, request
from flask_login import UserMixin, login_user
from werkzeug.security import check_password_hash, generate_password_hash

from bcolors import console_log
from config import config_soft, default_config
from databases import db_connect


class User(UserMixin):
    def __init__(self, username):
        self.id = username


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


SETUP_DONE_CALLBACKS = (
    []
)  # what starts only once the setup is done : the media database and its scan


def on_setup_done(function):
    SETUP_DONE_CALLBACKS.append(function)


def setup_token():  # the same at each start, made from the secret key and printed in the console
    return hmac.new(
        load_secret_key().encode("utf-8"), b"elmuth-setup", "sha256"
    ).hexdigest()[:10]


def clean_address(
    text,
):  # "http://host:8787" without the end slash, "" when it is not an http(s) address
    address = text.strip().rstrip("/")
    parts = urlsplit(address)
    if parts.scheme not in ("http", "https") or not parts.netloc or parts.path:
        return ""
    return address


def ffplayout_login(
    address, user, password
):  # (access token, "") or (None, why it failed)
    try:
        response = requests.post(
            address + "/auth/login",
            json={"username": user, "password": password},
            timeout=5,
        )
    except requests.RequestException as e:
        return None, f"ffplayout does not answer at {address} ({e.__class__.__name__})"
    if response.status_code != 200:
        return None, "ffplayout refused this user or this password"
    try:
        return response.json()["access"], ""
    except (ValueError, KeyError, TypeError):
        return (
            None,
            "this ffplayout user needs a two-factor code, use a user without it",
        )


def ffplayout_channels(
    address, token
):  # [{"id", "name", "assets"}] of the channels of ffplayout, [] when it does not list them
    try:
        response = requests.get(
            address + "/api/channels",
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
        )
        channels = []
        for channel in response.json():
            storage = str(channel.get("storage", "")).rstrip("/\\")
            channels.append(
                {
                    "id": int(channel["id"]),
                    "name": channel.get("name", ""),
                    "assets": storage + "/00-assets" if storage else "",
                }
            )
        return channels
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        return []


def check_setup_form(form):  # the first problem of the setup form, "" when it is fine
    if not hmac.compare_digest(form.get("token", "").strip(), setup_token()):
        return (
            "The setup token is wrong, it is printed in the Elmuth console at startup"
        )
    if not clean_address(form.get("ffaddress", "")):
        return "The ffplayout address must look like http://192.168.1.10:8787"
    if not form.get("ffuser", "").strip() or not form.get("ffpassword", ""):
        return "The ffplayout user and password are needed"
    if len(form.get("eluser", "").strip()) < 3:
        return "The Elmuth username needs 3 characters at least"
    if len(form.get("elpassword", "")) < 8:
        return "The Elmuth password needs 8 characters at least"
    if form.get("elpassword", "") != form.get("elpassword_confirm", ""):
        return "The two Elmuth passwords are not the same"
    if (
        not form.get("channel_id", "").isdigit()
        or not form.get("overlay_id", "").isdigit()
    ):
        return "Test the connection first, then choose the channel"
    if not form.get("assets_dir", "").strip():
        return "The assets folder is needed"
    token, reason = ffplayout_login(
        clean_address(form["ffaddress"]), form["ffuser"].strip(), form["ffpassword"]
    )
    return reason if token is None else ""


def write_setup(
    form,
):  # writes the configuration, then the database, returns "" or the problem
    ffkey = Fernet.generate_key().decode("utf-8")
    ffpassword_hashed = Fernet(ffkey.encode("utf-8")).encrypt(
        form["ffpassword"].encode("utf-8")
    )
    elpassword_hashed = generate_password_hash(
        form["elpassword"], method="pbkdf2:sha256"
    )
    try:
        with open("settings/config.json", "r+", encoding="utf-8") as f:
            data = json.load(f)
            data["ffplayout"]["base_url"] = clean_address(form["ffaddress"])
            data["ffplayout"]["private_key"] = ffkey
            data["ffplayout"]["channel_id"] = form["channel_id"]
            data["ffplayout"]["overlay_id"] = form["overlay_id"]
            data.setdefault("media", {})["assets_dir"] = form["assets_dir"].strip()
            f.seek(0)
            json.dump(data, f, indent=4, ensure_ascii=False)
            f.truncate()
    except (OSError, ValueError, KeyError) as e:
        console_log("ERROR", f"An error occurred while writing the configuration: {e}")
        return f"The configuration could not be written : {e}"
    try:
        with db_connect() as authdb:
            cursor_auth = authdb.cursor()
            cursor_auth.execute(
                "INSERT INTO el_ffplayout (username, password) values (?, ?)",
                (form["ffuser"].strip(), ffpassword_hashed),
            )
            cursor_auth.execute(
                "INSERT INTO el_credentials (username, password) values (?, ?)",
                (form["eluser"].strip(), elpassword_hashed),
            )
    except Exception as e:
        console_log("ERROR", f"An error occurred while writing to db: {e}")
        return f"The database could not be written : {e}"
    console_log("INFO", "Database entries successfully written")
    return ""


def auth_register(app):
    if not setup_status():
        console_log(
            "WARN",
            f"First start, open /setup and enter this setup token : {setup_token()}",
        )

    @app.route("/setup", methods=["GET", "POST"])
    def setup_page():
        if setup_status():
            return redirect("/login", code=302)
        if request.method == "GET":
            return render_template("setup.html", form={}, error="")
        error = check_setup_form(request.form) or write_setup(request.form)
        if error:
            return render_template("setup.html", form=request.form, error=error), 400
        for function in SETUP_DONE_CALLBACKS:
            try:
                function()
            except Exception as e:
                console_log("ERROR", f"Start after the setup failed : {e}")
        return redirect("/login", code=302)

    @app.route("/setup/test", methods=["POST"])
    def setup_test():  # checks the ffplayout link while the form is filled, answers a piece of the page
        form = request.form
        error = ""
        if setup_status():
            error = "The setup is already done"
        elif not hmac.compare_digest(form.get("token", "").strip(), setup_token()):
            error = "The setup token is wrong, it is printed in the Elmuth console at startup"
        elif not clean_address(form.get("ffaddress", "")):
            error = "The ffplayout address must look like http://192.168.1.10:8787"
        else:
            address = clean_address(form["ffaddress"])
            token, error = ffplayout_login(
                address, form.get("ffuser", "").strip(), form.get("ffpassword", "")
            )
        if error:
            return render_template("modules/setup_test.html", error=error)
        return render_template(
            "modules/setup_test.html",
            error="",
            channels=ffplayout_channels(address, token),
            default_assets=default_config["media"]["assets_dir"],
            default_overlay=default_config["ffplayout"]["overlay_id"],
        )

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