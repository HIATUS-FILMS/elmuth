import logging

import addon_loader

from bcolors import console_log
from ffplayout import readconfig
from media import init_db, media_agent
from web.addon_install import addon_install_register
from web.auth import auth_register, setup_status
from web.dashboard import dashboard_register
from web.epg import epg_register
from web.graphics import graphics_routes_register
from web.playout import playout_register
from web.settings import settings_register
from web.template_routes import program_templates_register


def register_web_routes(app):
    auth_register(app)
    dashboard_register(app)
    playout_register(app)
    program_templates_register(app)
    graphics_routes_register(app)
    settings_register(app)
    epg_register(app)
    addon_install_register(app)
    addon_loader.register_addons(app)
    app.jinja_env.globals["graphics_addon_tabs"] = addon_loader.graphics_tabs


def run_webserver(app):
    if setup_status():
        init_db()
        try:
            media_agent()
        except Exception as e:
            console_log("WARN", f"Initial media scan skipped at startup : {e}")

    server_config = readconfig().get("server", {})
    debug = str(server_config.get("debug", "false")).lower() == "true"

    console_log("INFO", f"The webserver was successfully loaded (debug={debug})")
    if not debug:  # no access line per request, only errors from the development server
        logging.getLogger("werkzeug").setLevel(logging.ERROR)
    app.run(debug=debug, port=int(server_config.get("port", 5000)))