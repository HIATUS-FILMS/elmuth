import json
import os
import sqlite3

from cryptography.fernet import Fernet
from flask import redirect, render_template, request
from flask_login import UserMixin, login_user
from werkzeug.security import check_password_hash, generate_password_hash

from bcolors import console_log
from config import config_soft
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


def auth_register(app):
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