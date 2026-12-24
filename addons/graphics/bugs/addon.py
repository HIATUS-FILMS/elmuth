# bugs addon : several channel bugs, chosen by hand or by rules (type, family, period of the year)

import datetime
import io
import json
import os
import re
import threading
import time
import uuid

from PIL import Image

HOST = None  # given by Elmuth in register(host)
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
STORE_PATH = os.path.join(DATA_DIR, "store.json")
BUG_DIR = os.path.join(DATA_DIR, "bugs")
EXTENSIONS = (".png", ".gif", ".avif")
MAX_BYTES = 8 * 1024 * 1024
RECHECK_SECONDS = (
    60  # ffplayout is asked for its bug this often, to notice a change made elsewhere
)
RETRY_SECONDS = 30  # after a refusal
CHECK_SECONDS = 3  # the rules are looked at this often
STORE_LOCK = threading.Lock()
STATE = {"applied": "", "checked": 0.0, "failed": 0.0}


def load_store():  # the bugs, the rules and the automation
    try:
        with open(STORE_PATH, "r", encoding="utf-8") as store_file:
            store = json.load(store_file)
    except (OSError, ValueError):
        store = {}
    store.setdefault("bugs", [])
    store.setdefault("rules", [])
    store.setdefault("auto", False)
    store.setdefault("default", "")
    return store


def save_store(store):
    os.makedirs(DATA_DIR, exist_ok=True)
    with STORE_LOCK:
        with open(STORE_PATH, "w", encoding="utf-8") as store_file:
            json.dump(store, store_file, indent=4, ensure_ascii=False)


def bug_by_id(store, bug_id):
    return next((bug for bug in store["bugs"] if bug["id"] == bug_id), None)


def with_builtin(
    store,
):  # the bug that is set in ffplayout is the first one of the list, the default one
    if any(bug.get("builtin") for bug in store["bugs"]):
        return store
    path = HOST.get_logo()
    if path:
        store["bugs"].insert(
            0,
            {
                "id": "default",
                "name": "Default bug",
                "path": path,
                "local": "",
                "builtin": True,
            },
        )
        store["default"] = store["default"] or "default"
        save_store(store)
    return store


def read_period(text):  # (month, day) of "12-25", None when it is not a date
    match = re.fullmatch(r"(\d{1,2})-(\d{1,2})", text.strip())
    if not match:
        return None
    month, day = int(match.group(1)), int(match.group(2))
    try:
        datetime.date(2024, month, day)
    except ValueError:
        return None
    return month, day


def in_period(
    today, start, end
):  # the period comes back each year, "12-20" to "01-05" crosses the new year
    now = (today.month, today.day)
    if start <= end:
        return start <= now <= end
    return now >= start or now <= end


def rule_matches(
    rule, playing, today
):  # a rule needs at least one condition, all its conditions must be true
    if not (rule["types"] or rule["families"] or rule["from"]):
        return False
    if rule["types"] and playing["type"] not in rule["types"]:
        return False
    if rule["families"] and playing["family"] not in rule["families"]:
        return False
    if rule["from"]:
        start, end = read_period(rule["from"]), read_period(rule["to"] or rule["from"])
        if not start or not end or not in_period(today, start, end):
            return False
    return True


def choose_bug(
    store, playing, today
):  # (bug id, name of the rule), the first rule that matches wins
    for rule in store["rules"]:
        if rule["enabled"] and rule_matches(rule, playing, today):
            return rule["bug"], rule["name"]
    return store["default"], ""


def ignored_types():
    return {text.strip().upper() for text in HOST.settings().get("ignore_types", [])}


def apply_auto():  # the job of the host, changes the bug when the programme or the date asks for another
    store = load_store()
    if not store["auto"]:
        return
    playing = HOST.now_playing()
    if playing is None or playing["type"].upper() in ignored_types():
        return
    wanted = bug_by_id(store, choose_bug(store, playing, datetime.date.today())[0])
    if wanted is None or time.time() - STATE["failed"] < RETRY_SECONDS:
        return
    if (
        STATE["applied"] == wanted["path"]
        and time.time() - STATE["checked"] < RECHECK_SECONDS
    ):
        return
    STATE["checked"] = time.time()
    if HOST.get_logo() == wanted["path"]:
        STATE["applied"] = wanted["path"]
    elif HOST.set_logo(wanted["path"]):
        STATE["applied"] = wanted["path"]
        HOST.log("INFO", f"bug {wanted['name']} on air for {playing['title']}")
    else:
        STATE["failed"] = time.time()


def new_rule():
    return {
        "id": uuid.uuid4().hex[:8],
        "name": "New rule",
        "enabled": False,
        "bug": "",
        "types": [],
        "families": [],
        "from": "",
        "to": "",
    }


def read_rules(
    form,
):  # (rules, problem), the rules typed in the editor, r0_name, r1_name...
    rules, number = [], 0
    while f"r{number}_id" in form:

        def field(name):
            return form.get(f"r{number}_{name}", "").strip()

        period = [field("from"), field("to")]
        if (period[0] and not read_period(period[0])) or (
            period[1] and not read_period(period[1])
        ):
            return (
                None,
                f"{field('name') or 'A rule'} : the period must be written like 12-25 (month-day)",
            )
        rules.append(
            {
                "id": field("id"),
                "name": field("name")[:60] or "Rule",
                "enabled": form.get(f"r{number}_enabled") == "on",
                "bug": field("bug"),
                "types": form.getlist(f"r{number}_types"),
                "families": form.getlist(f"r{number}_families"),
                "from": period[0],
                "to": period[1],
            }
        )
        number += 1
    return rules, ""


def describe(rule):  # "type MUS, family LIB, from 12-01 to 12-31"
    parts = []
    if rule["types"]:
        parts.append("type " + "/".join(rule["types"]))
    if rule["families"]:
        parts.append("family " + "/".join(rule["families"]))
    if rule["from"]:
        parts.append(f"{rule['from']} to {rule['to'] or rule['from']}")
    return ", ".join(parts) or "no condition yet"


def editor(selected="", opened=""):
    store = with_builtin(load_store())
    current = HOST.get_logo()
    chosen = bug_by_id(store, selected) or next(
        (bug for bug in store["bugs"] if bug["path"] == current), None
    )
    chosen = chosen or (store["bugs"][0] if store["bugs"] else None)
    playing = HOST.now_playing()
    decision = None
    if playing:
        bug_id, rule_name = choose_bug(store, playing, datetime.date.today())
        bug = bug_by_id(store, bug_id)
        decision = {
            "bug": bug["name"] if bug else "none",
            "rule": rule_name or "default bug",
            "ignored": playing["type"].upper() in ignored_types(),
        }
    values = HOST.media_values()
    used_types = {value for rule in store["rules"] for value in rule["types"]}
    used_families = {value for rule in store["rules"] for value in rule["families"]}
    return HOST.page(
        "editor.html",
        section="graphics",
        store=store,
        current=current,
        chosen=chosen,
        layout=HOST.logo_layout(),
        playing=playing,
        decision=decision,
        types=sorted(set(values["types"]) | {"LIVE"} | used_types),
        families=sorted(set(values["families"]) | used_families),
        opened=opened,
        describe=describe,
        stamp=int(time.time()),
    )


def bug_bytes(bug):  # the file of a bug, from the copy kept here or from ffplayout
    local = os.path.join(BUG_DIR, bug["local"]) if bug["local"] else ""
    if local and os.path.isfile(local):
        with open(local, "rb") as local_file:
            return local_file.read()
    return HOST.fetch_file(bug["path"])


def keep_upload(
    upload,
):  # (bug, problem), the file goes to ffplayout and a copy stays here for the thumbnails
    name_ext = os.path.splitext(upload.filename or "")
    extension = name_ext[1].lower()
    if extension not in EXTENSIONS:
        return None, "A bug is a .png, .gif or .avif file"
    content = upload.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        return None, "The file is bigger than 8 MB"
    if extension != ".avif":  # Pillow may not read AVIF, ffplayout checks it anyway
        try:
            Image.open(io.BytesIO(content)).verify()
        except Exception:
            return None, "This file is not a readable image"
    store = with_builtin(load_store())
    base = (
        next((bug["path"] for bug in store["bugs"] if bug.get("builtin")), "")
        or HOST.get_logo()
    )
    folder = os.path.dirname(base) or "00-assets"
    bug_id = uuid.uuid4().hex[:8]
    filename = f"bug_{bug_id}{extension}"
    if not HOST.upload_file(folder, filename, content):
        return None, f"ffplayout did not take the file : {HOST.last_error}"
    os.makedirs(BUG_DIR, exist_ok=True)
    with open(os.path.join(BUG_DIR, filename), "wb") as local_file:
        local_file.write(content)
    stem = re.sub(r"[_-]+", " ", name_ext[0]).strip()[:40] or "Bug"
    store["bugs"].append(
        {
            "id": bug_id,
            "name": stem,
            "path": f"{folder}/{filename}" if folder else filename,
            "local": filename,
        }
    )
    save_store(store)
    return store["bugs"][-1], ""


def register(
    host,
):  # called once by Elmuth at startup, the routes answer 404 while the addon is off
    global HOST
    HOST = host

    def selected():  # the bug shown on the canvas, kept from one action to the next
        return HOST.request.form.get("selected", "")

    @host.route("/graphics/bugs")
    def bugs_page():
        return editor(HOST.request.args.get("bug", ""))

    @host.route("/graphics/bugs/thumb/<bug_id>")
    def bugs_thumb(bug_id):
        bug = bug_by_id(load_store(), bug_id)
        content = bug_bytes(bug) if bug else None
        if not content:
            HOST.abort(404)
        try:
            image = Image.open(io.BytesIO(content)).convert("RGBA")
        except Exception:
            HOST.abort(404)
        image.thumbnail((240, 120))
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        buffer.seek(0)
        return HOST.send_bytes(buffer.getvalue(), mimetype="image/png")

    @host.route("/graphics/bugs/image/<bug_id>")
    def bugs_image(
        bug_id,
    ):  # the file as it is, an animated GIF keeps moving on the canvas
        bug = bug_by_id(load_store(), bug_id)
        content = bug_bytes(bug) if bug else None
        if not content:
            HOST.abort(404)
        extension = os.path.splitext(bug["path"])[1].lower()
        mimetype = {".gif": "image/gif", ".avif": "image/avif"}.get(
            extension, "image/png"
        )
        return HOST.send_bytes(content, mimetype=mimetype)

    @host.route("/graphics/bugs/upload", methods=["POST"])
    def bugs_upload():
        upload = HOST.request.files.get("bug_file")
        if not upload or not upload.filename:
            return HOST.toast(editor(selected()), "No file")
        bug, problem = keep_upload(upload)
        return HOST.toast(
            editor(bug["id"] if bug else selected()), problem or f"{bug['name']} added"
        )

    @host.route("/graphics/bugs/use", methods=["POST"])
    def bugs_use():
        bug = bug_by_id(load_store(), HOST.request.form.get("bug_id", ""))
        if bug is None:
            return HOST.toast(editor(selected()), "This bug does not exist")
        done = HOST.set_logo(bug["path"])
        if done:
            STATE["applied"] = bug["path"]
            STATE["checked"] = time.time()
        return HOST.toast(
            editor(bug["id"]),
            (
                f"{bug['name']} is on air"
                if done
                else f"ffplayout refused the bug : {HOST.last_error}"
            ),
        )

    @host.route("/graphics/bugs/default", methods=["POST"])
    def bugs_default():  # the bug used when no rule matches
        store = load_store()
        bug = bug_by_id(store, HOST.request.form.get("bug_id", ""))
        if bug is None:
            return HOST.toast(editor(selected()), "This bug does not exist")
        store["default"] = bug["id"]
        save_store(store)
        STATE["checked"] = 0.0
        return HOST.toast(editor(bug["id"]), f"{bug['name']} is the default bug")

    @host.route("/graphics/bugs/delete", methods=["POST"])
    def bugs_delete():
        store = load_store()
        bug = bug_by_id(store, HOST.request.form.get("bug_id", ""))
        if bug is None or bug.get("builtin"):
            return HOST.toast(
                editor(selected()),
                "The default bug of ffplayout cannot be deleted here",
            )
        if bug["path"] == HOST.get_logo() or bug["id"] == store["default"]:
            return HOST.toast(
                editor(bug["id"]),
                "This bug is on air or is the default one, pick another first",
            )
        store["bugs"] = [other for other in store["bugs"] if other["id"] != bug["id"]]
        for rule in store["rules"]:
            if rule["bug"] == bug["id"]:
                rule.update(bug="", enabled=False)
        save_store(store)
        if bug["local"]:
            try:
                os.remove(os.path.join(BUG_DIR, bug["local"]))
            except OSError:
                pass
        HOST.delete_file(bug["path"])
        return HOST.toast(editor(), f"{bug['name']} deleted")

    @host.route("/graphics/bugs/save", methods=["POST"])
    def bugs_save():
        rules, problem = read_rules(HOST.request.form)
        if problem:
            return HOST.toast(
                editor(selected(), HOST.request.form.get("opened", "")), problem
            )
        store = load_store()
        store["rules"] = rules
        store["auto"] = HOST.request.form.get("auto") == "on"
        save_store(store)
        STATE["checked"] = 0.0  # the next check asks ffplayout again
        return HOST.toast(
            editor(selected(), HOST.request.form.get("opened", "")), "Saved"
        )

    @host.route("/graphics/bugs/rule/add", methods=["POST"])
    def bugs_rule_add():
        rules, problem = read_rules(HOST.request.form)
        if problem:
            return HOST.toast(editor(selected()), problem)
        store = load_store()
        rule = new_rule()
        store["rules"] = rules + [rule]
        save_store(store)
        return HOST.toast(
            editor(selected(), rule["id"]),
            "Rule added, switched off until you enable it",
        )

    @host.route("/graphics/bugs/rule/delete", methods=["POST"])
    def bugs_rule_delete():
        rules, problem = read_rules(HOST.request.form)
        if problem:
            return HOST.toast(editor(selected()), problem)
        store = load_store()
        store["rules"] = [
            rule for rule in rules if rule["id"] != HOST.request.form.get("rule_id", "")
        ]
        save_store(store)
        return HOST.toast(editor(selected()), "Rule deleted")

    @host.route("/graphics/bugs/rule/up", methods=["POST"])
    def bugs_rule_up():  # the first rule that matches wins, so the order matters
        rules, problem = read_rules(HOST.request.form)
        if problem:
            return HOST.toast(editor(selected()), problem)
        rule_id = HOST.request.form.get("rule_id", "")
        position = next(
            (number for number, rule in enumerate(rules) if rule["id"] == rule_id), 0
        )
        if position > 0:
            rules[position - 1], rules[position] = rules[position], rules[position - 1]
        store = load_store()
        store["rules"] = rules
        save_store(store)
        return HOST.toast(editor(selected(), rule_id), "Moved up")

    host.every(CHECK_SECONDS, apply_auto)