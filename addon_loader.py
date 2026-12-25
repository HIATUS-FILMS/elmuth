# loader of the addons : addons/<category>/<name>/addon.json, each one with an entry module

import ast
import importlib.util
import json
import os
import re
from types import SimpleNamespace

from bcolors import console_log

ADDONS_DIR = "addons"
DEFAULT_ADDON = "default"
API_VERSIONS = {"playlist": 1, "tools": 1, "graphics": 2}  # graphics 2 : register(host)
MANIFEST_KEYS = ("name", "category", "version", "api", "entry")
# what a playout driver can do, an addon says what it needs in "requires"
CAPABILITIES = {
    "playlist": "reads the playlists and what is on air",
    "storage": "reads, adds and removes files of the channel storage",
    "logo": "has a channel bug that can be read and changed",
    "graphics": "has manual graphic layers",
    "text": "has a text overlay",
    "audio": "has audio settings (volume, normalization, layout)",
    "live": "takes live inputs",
}
DRIVER = {
    "name": "ffplayout",
    "capabilities": (
        "playlist",
        "storage",
        "logo",
        "graphics",
        "text",
        "audio",
        "live",
    ),
}
RUNTIMES = (
    "python",
)  # what this Elmuth can run, a manifest without runtime is a python addon
SETTING_KINDS = (
    "text",
    "lines",
    "list",
    "number",
    "integer",
    "bool",
    "select",
    "time",
    "color",
    "rows",
)
COLUMN_TYPES = ("text", "select")
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
CONTRACTS = {
    "playlist": (
        "generate_playlist",
        "resolve_engine_mode",
        "ENGINE_MODES",
        "default_config",
    ),
    "tools": (),  # a tools addon may offer send(), services(host) or register(host), nothing is required
    "graphics": ("register",),
}


def driver_capabilities():  # what the playout driver in use can do
    return set(DRIVER["capabilities"])


def validate_manifest(
    manifest,
):  # the problems of a manifest, [] when it is fine, the same rules for the folder and the zip
    problems = []
    runtime = manifest.get("runtime", "python")
    if runtime not in RUNTIMES:
        problems.append(
            f"runtime {runtime} cannot be run by this Elmuth ({', '.join(RUNTIMES)})"
        )
    if not re.fullmatch(r"[a-z0-9_]{1,40}", str(manifest.get("name", ""))):
        problems.append("the name must be 1 to 40 characters of a-z, 0-9 and _")
    if not isinstance(manifest.get("api"), int):
        problems.append("api must be a whole number")
    for capability in manifest.get("requires", []):
        if capability not in CAPABILITIES:
            problems.append(
                f"requires {capability} is not a capability ({', '.join(CAPABILITIES)})"
            )
    for package in manifest.get("python", []):
        if not isinstance(package, dict) or not {"module", "pip"} <= set(package):
            problems.append('python needs {"module": ..., "pip": ...} entries')
    for slot, entries in manifest.get("ui", {}).items():
        for entry in [entries] if isinstance(entries, dict) else entries:
            if (
                not isinstance(entry, dict)
                or not str(entry.get("label", ""))
                or not str(entry.get("url", "")).startswith("/")
            ):
                problems.append(
                    f"ui {slot} needs a label and an url that starts with /"
                )
    for field in manifest.get("settings", []):
        label = field.get("key", "?") if isinstance(field, dict) else "?"
        if not isinstance(field, dict) or not {"key", "label", "kind"} <= set(field):
            problems.append(f"setting {label} needs key, label and kind")
        elif field["kind"] not in SETTING_KINDS:
            problems.append(
                f"setting {label} : kind {field['kind']} is not one of {', '.join(SETTING_KINDS)}"
            )
        elif field["kind"] == "select" and not field.get("options"):
            problems.append(f"setting {label} : a select needs options")
        elif field["kind"] == "rows":
            for column in field.get("columns", []) or [None]:
                if (
                    not isinstance(column, dict)
                    or not {"key", "label", "type"} <= set(column)
                    or column["type"] not in COLUMN_TYPES
                ):
                    problems.append(
                        f"setting {label} : each column needs key, label and a type ({', '.join(COLUMN_TYPES)})"
                    )
                elif column["type"] == "select" and not column.get("options"):
                    problems.append(
                        f"setting {label} : the select column {column['key']} needs options"
                    )
    return problems


def internal_imports(
    path,
):  # the modules of Elmuth and the web framework an addon imports, only a warning
    core = {name[:-3] for name in os.listdir(PROJECT_DIR) if name.endswith(".py")} | {
        "web"
    }
    found = set()
    try:
        with open(path, "r", encoding="utf-8") as source_file:
            tree = ast.parse(source_file.read())
    except (OSError, SyntaxError):
        return []
    for node in ast.walk(tree):
        names = (
            [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else (
                [node.module or ""]
                if isinstance(node, ast.ImportFrom) and node.level == 0
                else []
            )
        )
        found |= {name.split(".")[0] for name in names} & (
            core | {"flask", "jinja2", "werkzeug"}
        )
    return sorted(found)


def read_manifest(
    category, name
):  # the manifest of one addon, None when it is missing or not valid
    path = os.path.join(ADDONS_DIR, category, name, "addon.json")
    try:
        with open(path, "r", encoding="utf-8") as manifest_file:
            manifest = json.load(manifest_file)
    except (OSError, ValueError) as e:
        console_log(
            "ERROR", f"Addon {category}/{name} ignored, unreadable manifest : {e}"
        )
        return None
    missing = [key for key in MANIFEST_KEYS if key not in manifest]
    if missing:
        console_log(
            "ERROR",
            f"Addon {category}/{name} ignored, manifest misses {', '.join(missing)}",
        )
        return None
    if manifest["category"] != category:
        console_log(
            "ERROR",
            f"Addon {category}/{name} ignored, its category is {manifest['category']}",
        )
        return None
    if manifest["api"] != API_VERSIONS.get(category):
        console_log(
            "ERROR",
            f"Addon {category}/{name} ignored, api {manifest['api']} instead of {API_VERSIONS.get(category)}",
        )
        return None
    if not os.path.isfile(os.path.join(ADDONS_DIR, category, name, manifest["entry"])):
        console_log(
            "ERROR",
            f"Addon {category}/{name} ignored, entry {manifest['entry']} not found",
        )
        return None
    problems = validate_manifest(manifest)
    if manifest.get("name") != name:
        problems.append(
            f"the name {manifest.get('name')} is not the name of its folder"
        )
    for problem in problems:
        console_log("ERROR", f"Addon {category}/{name} ignored, {problem}")
    return None if problems else manifest


def discover(
    category,
):  # the names of the addons of a category that can be used, the default one first
    folder = os.path.join(ADDONS_DIR, category)
    if not os.path.isdir(folder):
        return []
    names = [
        name for name in sorted(os.listdir(folder)) if load(category, name) is not None
    ]
    return sorted(names, key=lambda name: name != DEFAULT_ADDON)


ERRORS = {}  # why an addon could not be used, shown in Settings
UI_CACHE = {}
LOADED = {}  # the modules already loaded, an addon is read once per start


def usable(category, name):  # the module of an addon that can run, switched on or not
    key = (category, name)
    if key not in LOADED:
        LOADED[key] = load_module(category, name)
    return LOADED[key]


DEFAULTS = {}


def default_on(
    category, name
):  # False for an addon that asks to start switched off, "enabled_by_default": false in its manifest
    if (category, name) not in DEFAULTS:
        DEFAULTS[(category, name)] = (read_manifest(category, name) or {}).get(
            "enabled_by_default", True
        )
    return DEFAULTS[(category, name)]


def enabled(
    category, name
):  # False when the addon is switched off in Settings, the default playlist engine is always on
    if (category, name) == ("playlist", DEFAULT_ADDON):
        return True
    from web.settings import config_load

    try:
        flags = config_load().get("addons_enabled", {})
    except Exception:
        return True
    return flags.get(f"{category}/{name}", default_on(category, name))


def load(
    category, name
):  # the module of an addon when it is switched on and usable, None otherwise
    if not enabled(category, name):
        return None
    return usable(category, name)


def notes(
    manifest,
):  # what an addon uses from another one that is not switched on, from "uses" in its manifest
    lines = []
    for key, reason in manifest.get("uses", {}).items():
        category, _, name = key.partition("/")
        if load(category, name) is None:
            lines.append(f"{reason} needs {key} switched on")
    return ", ".join(lines)


def catalog():  # every installed addon, usable or not, with its version and its switch
    rows = []
    for category in API_VERSIONS:
        folder = os.path.join(ADDONS_DIR, category)
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            manifest = read_manifest(category, name)
            if manifest is None:
                continue
            rows.append(
                {
                    "category": category,
                    "name": name,
                    "version": manifest["version"],
                    "usable": usable(category, name) is not None,
                    "enabled": enabled(category, name),
                    "problem": ERRORS.get((category, name), ""),
                    "note": notes(manifest),
                }
            )
    return rows


def ignore(
    category, name, reason
):  # an addon that cannot be used, the reason is logged and shown in Settings
    ERRORS[(category, name)] = reason
    console_log("ERROR", f"Addon {category}/{name} ignored, {reason}")


def load_module(category, name):  # reads the manifest and runs the entry, once
    manifest = read_manifest(category, name)
    if manifest is None:
        return None
    path = os.path.join(ADDONS_DIR, category, name, manifest["entry"])
    for package in manifest.get(
        "python", []
    ):  # {"module": "PIL", "pip": "pillow"}, what the addon needs
        if importlib.util.find_spec(package["module"]) is None:
            ignore(
                category,
                name,
                f"the Python package {package['pip']} is missing, install it with : pip install {package['pip']}",
            )
            return None
    lacking = [
        capability
        for capability in manifest.get("requires", [])
        if capability not in driver_capabilities()
    ]
    if lacking:
        ignore(
            category,
            name,
            f"needs {', '.join(lacking)}, which the playout driver ({DRIVER['name']}) does not offer",
        )
        return None
    spec = importlib.util.spec_from_file_location(f"addon_{category}_{name}", path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except SyntaxError as e:
        ignore(
            category,
            name,
            f"syntax error in {path} line {e.lineno} : {e.msg} : {(e.text or '').strip()}",
        )
        return None
    except Exception as e:
        ignore(category, name, f"the entry failed to load : {e}")
        return None
    missing = [
        attribute for attribute in CONTRACTS[category] if not hasattr(module, attribute)
    ]
    if missing:
        ignore(category, name, f"the contract misses {', '.join(missing)}")
        return None
    imports = (
        internal_imports(path) if category != "playlist" else []
    )  # an engine is part of Elmuth, it uses its modules
    internals = [
        module_name
        for module_name in imports
        if module_name not in ("flask", "jinja2", "werkzeug")
    ]
    if internals:
        console_log(
            "WARN",
            f"Addon {category}/{name} imports Elmuth modules ({', '.join(internals)}), they can change without notice, use host instead",
        )
    if set(imports) & {"flask", "jinja2", "werkzeug"}:
        console_log(
            "WARN",
            f"Addon {category}/{name} imports the web framework, host.request, host.abort and host.send_bytes keep it portable",
        )
    return module


APP = []
HOSTS = {}


def host_for(category, name):  # the object an addon uses to talk to Elmuth
    from addon_host import Host

    if (category, name) not in HOSTS:
        HOSTS[(category, name)] = Host(APP[0], category, name)
    return HOSTS[(category, name)]


def use(
    key,
):  # the services an addon offers to the others, as an object, None when it is off or offers none
    category, _, name = key.partition("/")
    module = load(category, name)
    if module is None or not hasattr(module, "services"):
        return None
    return SimpleNamespace(**module.services(host_for(category, name)))


def register_addons(
    app,
):  # calls register(host) of the addons that have one, at startup, even when switched off
    from addon_host import start_jobs

    APP.append(app)
    for category in API_VERSIONS:
        folder = os.path.join(ADDONS_DIR, category)
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            module = usable(category, name)
            if module is not None and hasattr(module, "register"):
                module.register(host_for(category, name))
    app.jinja_env.globals["addon_ui"] = ui_items
    app.jinja_env.globals["addon_slot"] = slot_html
    app.jinja_env.globals["graphics_addon_tabs"] = graphics_tabs
    start_jobs(app)


def declared_ui():  # {(category, name): {slot: entry or entries}} read once from the manifests
    if not UI_CACHE:
        for category in API_VERSIONS:
            folder = os.path.join(ADDONS_DIR, category)
            for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
                UI_CACHE[(category, name)] = (read_manifest(category, name) or {}).get(
                    "ui", {}
                )
    return UI_CACHE


def ui_items(
    slot,
):  # the {"label", "url"} entries the switched on addons declare for a slot of the interface, "navbar" or "graphics_tab"
    items = []
    for (category, name), slots in declared_ui().items():
        declared = slots.get(slot)
        if (
            not declared
            or not enabled(category, name)
            or usable(category, name) is None
        ):
            continue
        for entry in [declared] if isinstance(declared, dict) else declared:
            if "label" in entry and "url" in entry:
                items.append({**entry, "addon": f"{category}/{name}"})
    return items


def slot_html(
    slot,
):  # {{ addon_slot('dashboard') }} in a template : one placeholder per addon, each loads its fragment from the url it declared
    from markupsafe import Markup, escape

    return Markup(
        "".join(
            f'<div hx-get="{escape(item["url"])}" hx-trigger="load" hx-swap="outerHTML"></div>'
            for item in ui_items(slot)
        )
    )


def graphics_tabs():  # the tabs the switched on addons add to Graphics
    return ui_items("graphics_tab")


def settings_of(
    category, name
):  # the settings fields and the rules of an addon, empty when it declares none
    manifest = read_manifest(category, name) or {}
    return manifest.get("settings", []), manifest.get("rules", [])


def selected(
    category,
):  # the addon chosen in Settings, the default one when none is chosen
    from web.settings import config_load

    try:
        return config_load().get("addons", {}).get(category, DEFAULT_ADDON)
    except Exception:
        return DEFAULT_ADDON


def load_selected(
    category,
):  # the chosen addon, or the default one with a warning when it cannot be used
    name = selected(category)
    module = load(category, name)
    if module is None and name != DEFAULT_ADDON:
        console_log(
            "WARN",
            f"Addon {category}/{name} unavailable, the {DEFAULT_ADDON} addon is used",
        )
        module = load(category, DEFAULT_ADDON)
    return module