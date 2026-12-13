from flask import Flask
from flask_login import LoginManager

from audio_settings import audio_register
from bcolors import console_log
from databases import db_connect
from logs import cleanup_logs, log_settings, start_session
from web import register_web_routes, run_webserver
from web.auth import User, load_secret_key

app = Flask(__name__)

app.secret_key = load_secret_key()

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login_page"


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


def webserver():
    session_log = start_session()
    cleanup_enabled, retention_days = log_settings()
    if cleanup_enabled:
        removed = cleanup_logs(retention_days)
        console_log(
            "INFO",
            f"Log cleanup : {removed} log files older than {retention_days} days removed",
        )
    console_log("INFO", f"Logs of this session : logs/{session_log}")

    register_web_routes(app)
    audio_register(app)
    run_webserver(app)


if __name__ == "__main__":
    webserver()