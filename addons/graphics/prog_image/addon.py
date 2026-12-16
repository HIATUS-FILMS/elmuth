# prog_image addon : draws the programme of one day as a PNG, with an editor in Graphics

import datetime
import functools
import io
import json
import os
import re
import shutil
import threading
import time
import uuid

from flask import abort, request, send_file
from PIL import Image, ImageDraw, ImageFont
from werkzeug.utils import secure_filename

TAB_URL = "/graphics/program"

ADDON_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(
    ADDON_DIR, "data"
)  # everything this addon keeps, nothing goes in programs/
STORE_PATH = os.path.join(DATA_DIR, "store.json")
FONT_CACHE_PATH = os.path.join(DATA_DIR, "fonts.json")
SCHEDULES_PATH = os.path.join(DATA_DIR, "schedules.json")
SCHEDULE_LOCK = threading.Lock()
PUBLISH_TRIES = (
    3  # a failed publication is tried again every 10 minutes, then given up for the day
)
PUBLISH_GRACE_HOURS = (
    3  # a publication missed by more than that (Elmuth was off) is skipped
)
OLD_FILES = (  # where the files were before, moved once at startup
    ("programs/prog_image.json", STORE_PATH),
    ("programs/prog_image_logos", os.path.join(DATA_DIR, "logos")),
    ("programs/prog_image_logo.png", os.path.join(DATA_DIR, "logos", "logo.png")),
)
ROWS_SECONDS = 30  # a playlist is read again from ffplayout after that
LOGO_SECONDS = 60
LOGO_DIR = os.path.join(DATA_DIR, "logos")
FONT_DIRS = (
    os.path.join(DATA_DIR, "fonts"),
    "static/fonts",
    "/usr/share/fonts",
    "/usr/local/share/fonts",
    "~/.fonts",
    "~/.local/share/fonts",
    "C:/Windows/Fonts",
    "~/AppData/Local/Microsoft/Windows/Fonts",
    "/Library/Fonts",
    "/System/Library/Fonts",
)
HOST = None  # given by Elmuth in register(host)
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
TAG_WORDS = ("NEW", "RERUN", "LIVE")
LOOK = {
    "mode": "day",
    "days": 3,
    "layout": "grid",
    "radius": 22,
    "gap": 14,
    "show_end": True,
    "show_tags": True,
}
TAGS = ("", "new", "rerun", "live")
DEFAULT_STYLE = {
    "background": "#111622",
    "row": "#1d263b",
    "new": "#4ade80",
    "rerun": "#94a3b8",
    "live": "#fb7185",
    "accent": "#fbbf24",
    "text": "#f8fafc",
}
COLOR_PRESETS = {
    # --- Dark palettes ---
    "Broadcast Slate": {
        "background": "#12161f",
        "row": "#1c2230",
        "new": "#34d399",
        "rerun": "#8d99ae",
        "live": "#f43f5e",
        "accent": "#eab308",
        "text": "#f1f5f9",
    },
    "Night Shift": {
        "background": "#141416",
        "row": "#202024",
        "new": "#4ade80",
        "rerun": "#9ca3af",
        "live": "#fb7185",
        "accent": "#f59e0b",
        "text": "#f4f4f5",
    },
    "Riso Dusk": {
        "background": "#181924",
        "row": "#252738",
        "new": "#6ee7b7",
        "rerun": "#a5b4fc",
        "live": "#fda4af",
        "accent": "#fcd34d",
        "text": "#eef2ff",
    },
    "Forest Console": {
        "background": "#111815",
        "row": "#1a2621",
        "new": "#86efac",
        "rerun": "#94a3b8",
        "live": "#fca5a5",
        "accent": "#fde047",
        "text": "#ecfdf5",
    },
    "Terracotta Dark": {
        "background": "#1a1412",
        "row": "#29201d",
        "new": "#5eead4",
        "rerun": "#b8a99a",
        "live": "#fda4af",
        "accent": "#fb923c",
        "text": "#faf5f0",
    },
    # --- Light palettes ---
    "Newsprint": {
        "background": "#f4f1ea",
        "row": "#e7e2d8",
        "new": "#15803d",
        "rerun": "#57534e",
        "live": "#b91c1c",
        "accent": "#9a3412",
        "text": "#1c1917",
    },
    "Catalog Paper": {
        "background": "#f7f6f2",
        "row": "#eceae4",
        "new": "#0f766e",
        "rerun": "#64748b",
        "live": "#be123c",
        "accent": "#1e3a8a",
        "text": "#0f172a",
    },
    "Warm Chalk": {
        "background": "#f5efe6",
        "row": "#eae0d2",
        "new": "#166534",
        "rerun": "#78716c",
        "live": "#c2410c",
        "accent": "#7c2d12",
        "text": "#292524",
    },
}


def load_store():  # the style, the grouped families and types, the edits of each day
    try:
        with open(STORE_PATH, "r", encoding="utf-8") as store_file:
            store = json.load(store_file)
    except (OSError, ValueError):
        store = {}
    store["style"] = {**DEFAULT_STYLE, **store.get("style", {})}
    store.setdefault("presets", {})
    store.setdefault("group", [])
    store["look"] = {**LOOK, **store.get("look", {})}
    store.setdefault("group_types", [])
    store.setdefault("logo", "bug")
    store.setdefault(
        "labels", {}
    )  # the new name of a family or of a type, the same on every day
    store.setdefault("font", "")
    store.setdefault("edits", {})
    return store


def all_presets(store):
    return {**COLOR_PRESETS, **store.get("presets", {})}


def save_store(store):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(STORE_PATH, "w", encoding="utf-8") as store_file:
        json.dump(store, store_file, indent=4, ensure_ascii=False)


def addon_values():  # the values of the Settings card, with the defaults of the manifest
    return HOST.settings()


def words(
    key, default
):  # the words typed in Settings, the English ones when the count is wrong
    typed = addon_values().get(key) or []
    return typed if len(typed) == len(default) else list(default)


def clock(seconds, step):  # "HH:MM" rounded to the step, the end of the day stays 24:00
    minutes = int(round(seconds / 60 / step)) * step
    hours = minutes // 60
    return f"{hours if hours <= 24 else hours - 24:02d}:{minutes % 60:02d}"


def day_rows(
    date, store
):  # (rows, families, types) of the day, kept some seconds because a page asks it twice
    key = (date, tuple(store["group"]), tuple(store["group_types"]))
    cached = ROWS_CACHE.get(key)
    if cached and time.time() - cached[0] < ROWS_SECONDS:
        return cached[1]
    result = build_day_rows(date, store)
    if result[0]:  # a playlist that could not be read is not kept
        ROWS_CACHE[key] = (time.time(), result)
    return result


def build_day_rows(date, store):  # the items flagged as ad are skipped
    values = addon_values()
    step = int(values.get("round_minutes") or 5)
    live = values.get("live_families", [])
    blocks, families, types = [], set(), set()
    for item in HOST.playlist(date):
        if item["ad"]:
            continue
        family, kind = item["family"], item["type"]
        if family in store["group"]:  # the family wins when both are grouped
            grouped = family
        elif kind in store["group_types"]:
            grouped = kind
        else:
            grouped = ""
        name = grouped or item["title"]
        if kind:
            types.add(kind)
        if family:
            families.add(family)
        if blocks and blocks[-1]["name"] == name:
            blocks[-1]["end"] = item["end"]
            continue
        tag = ""
        if family in live:
            tag = "live"
        elif not grouped:
            tag = (
                "new"
                if not item["first_aired"] or item["first_aired"] == date
                else "rerun"
            )
        blocks.append(
            {
                "name": name,
                "start": item["start"],
                "end": item["end"],
                "tag": tag,
                "group": grouped,
            }
        )
    rows = [
        {
            "key": f"{clock(block['start'], step)}|{block['name']}",
            "time": f"{clock(block['start'], step)} - {clock(block['end'], step)}",
            "title": block["name"],
            "tag": block["tag"],
            "shown": True,
            "group": block["group"],
            "start_s": block["start"],
            "end_s": block["end"],
        }
        for block in blocks
    ]
    return rows, sorted(families), sorted(types)


def edited_rows(date, store):  # the rows with what was changed in the editor
    rows, families, types = day_rows(date, store)
    edits = store["edits"].get(date, {})
    labels = store["labels"]
    return (
        [
            {
                **row,
                **({"title": labels[row["group"]]} if row["group"] in labels else {}),
                **edits.get(row["key"], {}),
            }
            for row in rows
        ],
        families,
        types,
    )


FONTS = {"all": {}}  # {name: path} of the fonts of the machine
RENDER_LOCK = (
    threading.Lock()
)  # a font object is shared, so one picture is drawn at a time
ROWS_CACHE = {}
LOGO_CACHE = {}


def installed_fonts():
    return FONTS["all"]


def scan_fonts():  # reads the name of each font file of the machine, can be long, so it runs in a thread
    fonts = {}
    for folder in FONT_DIRS:
        for root, _, files in os.walk(os.path.expanduser(folder)):
            for filename in files:
                if filename.lower().endswith((".ttf", ".otf", ".ttc")):
                    path = os.path.join(root, filename)
                    try:
                        family, variant = ImageFont.truetype(path, 10).getname()
                    except OSError:
                        continue
                    fonts[f"{family} {variant}"] = path
    FONTS["all"] = dict(sorted(fonts.items()))
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(FONT_CACHE_PATH, "w", encoding="utf-8") as cache_file:
            json.dump(FONTS["all"], cache_file, ensure_ascii=False)
    except OSError as e:
        HOST.log("ERROR", f"fonts list not kept : {e}")


def start_font_scan():  # the list of the last scan is ready at once, a new scan runs behind
    try:
        with open(FONT_CACHE_PATH, "r", encoding="utf-8") as cache_file:
            FONTS["all"] = json.load(cache_file)
    except (OSError, ValueError):
        pass
    threading.Thread(target=scan_fonts, daemon=True).start()


@functools.lru_cache(maxsize=128)
def load_font(
    path, size
):  # opening a font is slow, so each (font, size) is opened once
    for name in (path, "DejaVuSans.ttf"):
        if name:
            try:
                return ImageFont.truetype(name, size)
            except OSError:
                continue
    return ImageFont.load_default(size)


def font(size, face=""):  # the chosen font first, then DejaVu, then the one of Pillow
    return load_font(installed_fonts().get(face, ""), size)


def move_old_files():  # takes the files of the programs folder, only when the new place is still empty
    for old_path, new_path in OLD_FILES:
        try:
            if os.path.exists(old_path) and not os.path.exists(new_path):
                os.makedirs(os.path.dirname(new_path), exist_ok=True)
                shutil.move(old_path, new_path)
                HOST.log("INFO", f"{old_path} moved to {new_path}")
        except OSError as e:
            HOST.log("ERROR", f"{old_path} could not be moved : {e}")
    try:
        os.remove(
            "programs/prog_image_fonts.json"
        )  # the list of the fonts is built again anyway
    except OSError:
        pass


def logo_names():  # the uploaded logos
    os.makedirs(LOGO_DIR, exist_ok=True)
    return sorted(os.listdir(LOGO_DIR))


def open_logo(choice):  # the channel bug comes from ffplayout, so it is kept a minute
    cached = LOGO_CACHE.get(choice) if choice == "bug" else None
    if cached and time.time() - cached[0] < LOGO_SECONDS:
        logo = cached[1]
    else:
        logo = read_logo(choice)
        if choice == "bug":
            LOGO_CACHE[choice] = (time.time(), logo)
    return logo.copy() if logo is not None else None


def read_logo(
    choice,
):  # the picture of "bug" or of an uploaded logo, None when there is none
    try:
        if choice == "bug":
            content = HOST.channel_logo()
            source = io.BytesIO(content) if content else None
        else:
            source = os.path.join(LOGO_DIR, choice) if choice in logo_names() else None
        if source is None:
            return None
        with Image.open(source) as logo_file:
            logo = logo_file.convert("RGBA")
        return logo.crop(logo.getbbox())
    except Exception as e:
        HOST.log("ERROR", f"logo {choice} cannot be read : {e}")
        return None


def add_logo(upload):  # keeps an uploaded logo as PNG, returns its name or None
    stem = os.path.splitext(secure_filename(upload.filename))[0] or "logo"
    name, number = f"{stem}.png", 1
    while name in logo_names():
        number += 1
        name = f"{stem}_{number}.png"
    try:
        Image.open(upload.stream).convert("RGBA").save(os.path.join(LOGO_DIR, name))
    except Exception as e:
        HOST.log("ERROR", f"file {upload.filename} refused : {e}")
        return None
    return name


def fit(draw, text, text_font, width):  # cuts a text that is too long for its place
    if draw.textlength(text, font=text_font) <= width:
        return text
    while text and draw.textlength(text + "…", font=text_font) > width:
        text = text[:-1]
    return text + "…"


def render_image(
    date, rows, store
):  # the picture of the day : big weekday on top, one card per line
    rows = [row for row in rows if row["shown"]]
    day = datetime.datetime.strptime(date, "%Y-%m-%d")
    style, face, look = store["style"], store["font"], store["look"]
    gap, radius = look["gap"], look["radius"]
    labels = tag_labels()
    top, row_height = 260, 76
    height = top + (row_height + gap) * max(len(rows), 1) + 50
    image = Image.new("RGB", (1080, height), style["background"])
    draw = ImageDraw.Draw(image)
    weekday = words("day_names", DAYS)[day.weekday()]
    month = words("month_names", MONTHS)[day.month - 1]
    draw.text(
        (60, 145),
        fit(draw, weekday, font(92, face), 660),
        font=font(92, face),
        fill=style["accent"],
        anchor="ls",
    )
    draw.text(
        (64, 205),
        f"{day.day} {month} {day.year}",
        font=font(34, face),
        fill=style["text"],
        anchor="ls",
    )
    logo = open_logo(store["logo"])
    if logo is not None:
        logo.thumbnail((240, 150))
        image.paste(logo, (1020 - logo.width, 55), logo)
    for index, row in enumerate(rows):
        y = top + index * (row_height + gap)
        middle = y + row_height // 2
        draw.rounded_rectangle(
            (60, y, 1020, y + row_height), radius=radius, fill=style["row"]
        )
        draw.text(
            (90, middle),
            time_text(row, look),
            font=font(24, face),
            fill=style["text"],
            anchor="lm",
        )
        right = 996
        label = labels[row["tag"]] if look["show_tags"] else ""
        if label:
            left = right - draw.textlength(label, font=font(16, face)) - 28
            draw.rounded_rectangle(
                (left, middle - 17, right, middle + 17),
                radius=17,
                fill=style[row["tag"]],
            )
            draw.text(
                ((left + right) / 2, middle),
                label,
                font=font(16, face),
                fill=style["background"],
                anchor="mm",
            )
            right = left - 20
        draw.text(
            (300, middle),
            fit(draw, row["title"], font(28, face), right - 300),
            font=font(28, face),
            fill=style["text"],
            anchor="lm",
        )
    return image


def tag_labels():  # {"new": "NEW", ...} with the words of Settings
    return dict(zip(TAGS, [""] + words("tag_words", TAG_WORDS)))


def time_text(row, look):  # "13:15 - 13:45", or only "13:15"
    return row["time"] if look["show_end"] else row["time"].split(" - ")[0]


def range_dates(
    date, look
):  # the days of the picture : one, the next ones, or the week of the date
    start = datetime.datetime.strptime(date, "%Y-%m-%d")
    count = {"day": 1, "days": look["days"], "week": 7}[look["mode"]]
    if look["mode"] == "week":
        start -= datetime.timedelta(days=start.weekday())
    return [
        (start + datetime.timedelta(days=number)).strftime("%Y-%m-%d")
        for number in range(count)
    ]


def draw_cell(
    draw, box, row, store
):  # one line of a column, what is written depends on its height
    style, look, face = store["style"], store["look"], store["font"]
    left, top, right, bottom = box
    height = bottom - top
    draw.rounded_rectangle(
        box, radius=min(look["radius"], height // 2), fill=style["row"]
    )
    if row["tag"] and height >= 30:
        draw.rounded_rectangle(
            (left + 10, top + 9, left + 14, bottom - 9),
            radius=2,
            fill=style[row["tag"]],
        )
    x, room = left + 26, right - left - 38
    label = tag_labels()[row["tag"]] if look["show_tags"] else ""
    if height >= 44:
        draw.text(
            (x, top + height * 0.36),
            fit(draw, row["title"], font(17, face), room),
            font=font(17, face),
            fill=style["text"],
            anchor="lm",
        )
        small = " · ".join(part for part in (time_text(row, look), label) if part)
        draw.text(
            (x, top + height * 0.70),
            fit(draw, small, font(12, face), room),
            font=font(12, face),
            fill=style["rerun"],
            anchor="lm",
        )
    elif height >= 22:
        draw.text(
            (x, top + height / 2),
            fit(draw, row["title"], font(15, face), room),
            font=font(15, face),
            fill=style["text"],
            anchor="lm",
        )
    elif height >= 13:  # a short line, only a small title
        draw.text(
            (x, top + height / 2),
            fit(draw, row["title"], font(11, face), room),
            font=font(11, face),
            fill=style["text"],
            anchor="lm",
        )


def render_range(
    dates, store
):  # the days side by side, as a time grid or as stacks of cards
    style, look, face = store["style"], store["look"], store["font"]
    count, gap = len(dates), 16
    if count <= 3:
        width, column = 1080, (960 - (count - 1) * gap) // count
    else:
        column = 250
        width = 120 + count * column + (count - 1) * gap
    days = [
        (
            datetime.datetime.strptime(date, "%Y-%m-%d"),
            [row for row in edited_rows(date, store)[0] if row["shown"]],
        )
        for date in dates
    ]
    top, head, card_height, hour_height = 260, 70, 62, 68
    used = [
        row for _, rows in days for row in rows
    ]  # the grid only covers the hours of the playlists, 4 at least
    first_hour = int(min((row["start_s"] // 3600 for row in used), default=0))
    last_hour = int(
        max((-(-min(row["end_s"], 86400) // 3600) for row in used), default=24)
    )
    if last_hour - first_hour < 4:
        last_hour = min(24, first_hour + 4)
        first_hour = max(0, last_hour - 4)
    grid_height = (last_hour - first_hour) * hour_height
    if look["layout"] == "grid":
        body = grid_height
    else:
        body = max(len(rows) for _, rows in days) * (card_height + look["gap"])
    image = Image.new(
        "RGB", (width, top + head + max(body, 120) + 50), style["background"]
    )
    draw = ImageDraw.Draw(image)
    first, last = days[0][0], days[-1][0]
    month_names = words("month_names", MONTHS)
    if first.month == last.month:
        title = f"{first.day} - {last.day} {month_names[first.month - 1]}"
    else:
        title = f"{first.day} {month_names[first.month - 1]} - {last.day} {month_names[last.month - 1]}"
    draw.text(
        (60, 145),
        fit(draw, title, font(80, face), width - 400),
        font=font(80, face),
        fill=style["accent"],
        anchor="ls",
    )
    year = f"{first.year}" if first.year == last.year else f"{first.year} - {last.year}"
    draw.text((64, 205), year, font=font(34, face), fill=style["text"], anchor="ls")
    logo = open_logo(store["logo"])
    if logo is not None:
        logo.thumbnail((240, 150))
        image.paste(logo, (width - 60 - logo.width, 55), logo)
    for index, (day, rows) in enumerate(days):
        x = 60 + index * (column + gap)
        weekday = words("day_names", DAYS)[day.weekday()]
        draw.text(
            (x + 4, top + 30),
            fit(draw, weekday, font(26, face), column - 8),
            font=font(26, face),
            fill=style["accent"],
            anchor="ls",
        )
        draw.text(
            (x + 4, top + 56),
            f"{day.day} {month_names[day.month - 1]}",
            font=font(15, face),
            fill=style["rerun"],
            anchor="ls",
        )
        y0 = top + head
        if not rows:
            draw.text(
                (x + column / 2, y0 + 40),
                "-",
                font=font(20, face),
                fill=style["rerun"],
                anchor="mm",
            )
        for number, row in enumerate(rows):
            if look["layout"] == "grid":
                scale = hour_height / 3600
                y1 = y0 + (row["start_s"] - first_hour * 3600) * scale
                y2 = (
                    y0
                    + (min(row["end_s"], last_hour * 3600) - first_hour * 3600) * scale
                )
                box = (x, y1 + 2, x + column, y2 - 2)
            else:
                y1 = y0 + number * (card_height + look["gap"])
                box = (x, y1, x + column, y1 + card_height)
            if box[3] - box[1] >= 8:
                draw_cell(draw, box, row, store)
    return image


def render_dates(dates, store):  # the picture of one day or of several
    with RENDER_LOCK:
        if len(dates) == 1:
            return render_image(dates[0], edited_rows(dates[0], store)[0], store)
        return render_range(dates, store)


def load_schedules():  # {"list": [...], "fired": {id: state}}
    try:
        with open(SCHEDULES_PATH, "r", encoding="utf-8") as schedules_file:
            data = json.load(schedules_file)
    except (OSError, ValueError):
        data = {}
    data.setdefault("list", [])
    data.setdefault("fired", {})
    return data


def save_schedules(data):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(SCHEDULES_PATH, "w", encoding="utf-8") as schedules_file:
        json.dump(data, schedules_file, indent=4, ensure_ascii=False)


def save_schedule_list(schedules):  # the fired states stay as they are
    with SCHEDULE_LOCK:
        data = load_schedules()
        data["list"] = schedules
        save_schedules(data)


def save_fired(schedule_id, state):  # the list of schedules stays as it is
    with SCHEDULE_LOCK:
        data = load_schedules()
        data["fired"][schedule_id] = state
        save_schedules(data)


def new_schedule():  # switched off, so nothing is sent before it is set up
    return {
        "id": uuid.uuid4().hex[:8],
        "name": "Weekly program",
        "enabled": False,
        "days": [4],
        "time": "15:00",
        "start_kind": "next",
        "after": 1,
        "weekday": 5,
        "mode": "day",
        "count": 2,
        "endpoint": "",
        "message": "",
    }


def read_number(text, default, low, high):
    try:
        return min(max(int(text), low), high)
    except (TypeError, ValueError):
        return default


def read_schedules(form):  # the schedules typed in the editor, s0_name, s1_name...
    schedules, number = [], 0
    while f"s{number}_id" in form:

        def field(name, default=""):  # one value of the schedule typed in the editor
            return form.get(f"s{number}_{name}", default)

        hour_minute = field("time")
        schedules.append(
            {
                "id": field("id"),
                "name": field("name").strip()[:60] or "Schedule",
                "enabled": field("enabled") == "on",
                "days": sorted(
                    {
                        read_number(day, 0, 0, 6)
                        for day in form.getlist(f"s{number}_days")
                    }
                ),
                "time": (
                    hour_minute
                    if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", hour_minute)
                    else "15:00"
                ),
                "start_kind": "after" if field("start_kind") == "after" else "next",
                "after": read_number(field("after"), 1, 0, 30),
                "weekday": read_number(field("weekday"), 5, 0, 6),
                "mode": (
                    field("mode") if field("mode") in ("day", "days", "week") else "day"
                ),
                "count": read_number(field("count"), 2, 2, 7),
                "endpoint": field("endpoint"),
                "message": field("message").strip()[:300],
            }
        )
        number += 1
    return schedules


def describe(schedule):  # "Fri at 15:00 · next Saturday, 2 days"
    names = words("day_names", DAYS)
    send = ", ".join(names[day][:3] for day in schedule["days"]) or "no day"
    if schedule["start_kind"] == "next":
        start = f"next {names[schedule['weekday']]}"
    else:
        start = {0: "the same day", 1: "tomorrow"}.get(
            schedule["after"], f"in {schedule['after']} days"
        )
    extra = {
        "day": "",
        "days": f", {schedule['count']} days",
        "week": ", the whole week",
    }[schedule["mode"]]
    return f"{send} at {schedule['time']} · {start}{extra}"


def schedule_dates(
    schedule, today
):  # the days a schedule publishes when it runs on that date
    if schedule["start_kind"] == "after":
        start = today + datetime.timedelta(days=schedule["after"])
    else:
        start = today + datetime.timedelta(
            days=(schedule["weekday"] - today.weekday()) % 7 or 7
        )
    return range_dates(
        start.strftime("%Y-%m-%d"),
        {"mode": schedule["mode"], "days": schedule["count"]},
    )


def publish(
    schedule, today
):  # (True, "Sent") or (False, why), the picture goes to the webhook of the schedule
    webhooks = HOST.use("tools/webhooks")
    if webhooks is None or not hasattr(webhooks, "send_file"):
        return False, "The webhooks addon is switched off or too old"
    if schedule["endpoint"] not in webhooks.endpoints():
        return False, "Pick a webhook endpoint first"
    store = load_store()
    dates = schedule_dates(schedule, today)
    if not any(edited_rows(date, store)[0] for date in dates):
        return False, "There is no playlist for these days yet"
    buffer = io.BytesIO()
    render_dates(dates, store).save(buffer, "PNG")
    first, last = day_label(dates[0]), day_label(dates[-1])
    text = schedule["message"] or (
        f"Program for {first}" if len(dates) == 1 else f"Program from {first} to {last}"
    )
    text = text.replace("{from}", first).replace("{to}", last)
    if webhooks.send_file(
        schedule["endpoint"], text, f"program_{dates[0]}.png", buffer.getvalue()
    ):
        return True, "Sent"
    return False, "The webhook refused it, see the logs"


def run_due():  # sends what is due now, called every 30 seconds by the host
    data = load_schedules()
    now = datetime.datetime.now()
    today = now.strftime("%Y-%m-%d")
    for schedule in data["list"]:
        if not schedule["enabled"] or now.weekday() not in schedule["days"]:
            continue
        hours, minutes = schedule["time"].split(":")
        due = now.replace(hour=int(hours), minute=int(minutes), second=0, microsecond=0)
        if now < due or now - due > datetime.timedelta(hours=PUBLISH_GRACE_HOURS):
            continue
        state = data["fired"].get(schedule["id"], {})
        if state.get("date") == today and (
            state.get("ok")
            or state.get("tries", 0) >= PUBLISH_TRIES
            or time.time() - state.get("last", 0) < 600
        ):
            continue
        ok, message = publish(schedule, now.date())
        tries = state.get("tries", 0) + 1 if state.get("date") == today else 1
        state = {"date": today, "ok": ok, "tries": tries, "last": time.time()}
        save_fired(schedule["id"], state)
        HOST.log(
            "INFO" if ok else "ERROR", f"publication {schedule['name']} : {message}"
        )


def read_date(text):  # a valid date, today otherwise
    try:
        return datetime.datetime.strptime(text or "", "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        return datetime.date.today().strftime("%Y-%m-%d")


def day_label(date):  # "Monday 14 December", with the words of Settings
    day = datetime.datetime.strptime(date, "%Y-%m-%d")
    return f"{words('day_names', DAYS)[day.weekday()]} {day.day} {words('month_names', MONTHS)[day.month - 1]}"


def next_days():  # today and the six days after it
    today = datetime.date.today()
    return [
        (today + datetime.timedelta(days=offset)).strftime("%Y-%m-%d")
        for offset in range(7)
    ]


def webhooks_endpoints():  # the names of the webhooks, empty when the addon is off
    webhooks = HOST.use("tools/webhooks")
    return webhooks.endpoints() if webhooks is not None else []


def editor(date, opened=""):
    store = load_store()
    rows, families, types = edited_rows(date, store)
    return HOST.render(
        "editor.html",
        date=date,
        rows=rows,
        families=families,
        types=types,
        store=store,
        tags=TAGS,
        presets=all_presets(store),
        stamp=datetime.datetime.now().timestamp(),
        schedules=load_schedules()["list"],
        endpoints=webhooks_endpoints(),
        opened=opened,
        describe=describe,
        day_names=words("day_names", DAYS),
        range_dates=range_dates(date, store["look"]),
        days=next_days(),
        day_label=day_label,
        logos=logo_names(),
        fonts=installed_fonts(),
    )


def register(
    host,
):  # called once by Elmuth at startup, the routes answer 404 while the addon is off
    global HOST
    HOST = host
    move_old_files()
    start_font_scan()
    host.every(30, run_due)

    @host.route(TAB_URL)
    def prog_image_page():
        return editor(read_date(request.args.get("date")))

    @host.route("/graphics/program/preview.png")
    def prog_image_preview():
        date = read_date(request.args.get("date"))
        store = load_store()
        dates = range_dates(date, store["look"])
        buffer = io.BytesIO()
        image = render_dates(dates, store)
        image.save(buffer, "PNG")
        buffer.seek(0)
        return send_file(
            buffer,
            mimetype="image/png",
            as_attachment="download" in request.args,
            download_name=(
                f"program_{dates[0]}.png"
                if len(dates) == 1
                else f"program_{dates[0]}_{dates[-1]}.png"
            ),
        )

    @host.route("/graphics/program/logo")
    def prog_image_logo():
        logo = open_logo(request.args.get("name", ""))
        if logo is None:
            abort(404)
        logo.thumbnail((120, 60))
        buffer = io.BytesIO()
        logo.save(buffer, "PNG")
        buffer.seek(0)
        return send_file(buffer, mimetype="image/png")

    @host.route("/graphics/program/logo/delete", methods=["POST"])
    def prog_image_logo_delete():
        date = read_date(request.form.get("date"))
        name = request.form.get("logo_name", "")
        if name not in logo_names():  # only a file of the list can be removed
            return HOST.toast(editor(date), "This logo does not exist")
        os.remove(os.path.join(LOGO_DIR, name))
        store = load_store()
        if store["logo"] == name:
            store["logo"] = "bug"
            save_store(store)
        return HOST.toast(editor(date), "Logo deleted")

    @host.route("/graphics/program/style/reset", methods=["POST"])
    def prog_image_style_reset():
        date = read_date(request.form.get("date"))
        store = load_store()
        store["style"] = dict(DEFAULT_STYLE)
        save_store(store)
        return HOST.toast(editor(date), "Colors reset to default")

    @host.route("/graphics/program/style/preset/save", methods=["POST"])
    def prog_image_preset_save():
        date = read_date(request.form.get("date"))
        name = (request.form.get("preset_name") or "").strip()
        if not name:
            return HOST.toast(editor(date), "Enter a preset name")
        store = load_store()
        current = dict(store["style"])
        for key in DEFAULT_STYLE:
            color = request.form.get(f"color_{key}", "")
            if re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                current[key] = color
        store["presets"][name] = current
        store["style"] = current
        save_store(store)
        return HOST.toast(editor(date), f"Preset '{name}' saved")

    @host.route("/graphics/program/style/preset/apply", methods=["POST"])
    def prog_image_preset_apply():
        date = read_date(request.form.get("date"))
        name = request.form.get("preset_name", "")
        store = load_store()
        presets = all_presets(store)
        if name not in presets:
            return HOST.toast(editor(date), "Preset not found")
        store["style"] = dict(presets[name])
        save_store(store)
        return HOST.toast(editor(date), f"Applied '{name}'")

    @host.route("/graphics/program/schedule/add", methods=["POST"])
    def prog_image_schedule_add():
        date = read_date(request.form.get("date"))
        schedule = new_schedule()
        save_schedule_list(read_schedules(request.form) + [schedule])
        return HOST.toast(
            editor(date, schedule["id"]),
            "Schedule added, switched off until you enable it",
        )

    @host.route("/graphics/program/schedule/delete", methods=["POST"])
    def prog_image_schedule_delete():
        date = read_date(request.form.get("date"))
        schedule_id = request.form.get("schedule_id", "")
        schedules = read_schedules(request.form)
        save_schedule_list([s for s in schedules if s["id"] != schedule_id])
        return HOST.toast(editor(date), "Schedule deleted")

    @host.route("/graphics/program/schedule/send", methods=["POST"])
    def prog_image_schedule_send():  # sends it now, to test it, as if it ran today
        date = read_date(request.form.get("date"))
        schedule_id = request.form.get("schedule_id", "")
        schedules = read_schedules(request.form)
        save_schedule_list(schedules)
        schedule = next((s for s in schedules if s["id"] == schedule_id), None)
        ok, message = (
            publish(schedule, datetime.date.today())
            if schedule
            else (False, "This schedule does not exist")
        )
        return HOST.toast(editor(date, schedule_id), message)

    @host.route("/graphics/program/save", methods=["POST"])
    def prog_image_save():
        date = read_date(request.form.get("date"))
        store = load_store()
        auto = {row["key"]: row for row in day_rows(date, store)[0]}
        edits = {}
        labels_before = dict(store["labels"])
        for index in range(len(request.form)):
            key = request.form.get(f"key_{index}")
            if key not in auto:
                continue
            tag = request.form.get(f"tag_{index}", "")
            typed = {
                "title": request.form.get(f"title_{index}", "").strip()
                or auto[key]["title"],
                "tag": tag if tag in TAGS else "",
                "shown": request.form.get(f"shown_{index}") == "on",
            }
            group = auto[key]["group"]
            if (
                group
            ):  # a family or a type is renamed for every day, not only for this one
                if typed["title"] != labels_before.get(group, group):
                    if typed["title"] == group:
                        store["labels"].pop(group, None)
                    else:
                        store["labels"][group] = typed["title"]
                typed["title"] = auto[key]["title"]
            changed = {
                name: value for name, value in typed.items() if value != auto[key][name]
            }
            if changed:
                edits[key] = changed
        store["edits"][date] = edits
        present = request.form.getlist("present")
        store["group"] = [
            f for f in store["group"] if f not in present
        ] + request.form.getlist("group")
        present = request.form.getlist("present_type")
        store["group_types"] = [
            t for t in store["group_types"] if t not in present
        ] + request.form.getlist("group_type")
        for name in DEFAULT_STYLE:
            color = request.form.get(f"color_{name}", "")
            if re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                store["style"][name] = color
        look = store["look"]
        if request.form.get("range_mode") in ("day", "days", "week"):
            look["mode"] = request.form["range_mode"]
        if request.form.get("layout") in ("grid", "cards"):
            look["layout"] = request.form["layout"]
        for name, low, high in (("days", 2, 7), ("radius", 0, 38), ("gap", 0, 40)):
            try:
                look[name] = min(
                    max(int(request.form.get(name, look[name])), low), high
                )
            except ValueError:
                pass
        look["show_end"] = request.form.get("show_end") == "on"
        look["show_tags"] = request.form.get("show_tags") == "on"
        store["font"] = request.form.get("font", "")
        choice = request.form.get("logo", "")
        upload = request.files.get("new_logo")
        added = add_logo(upload) if upload and upload.filename else ""
        store["logo"] = added or choice
        save_store(store)
        if "opened" in request.form:  # the Publishing card was on the page
            schedules = read_schedules(request.form)
            save_schedule_list(schedules)
        message = (
            "Saved, but the logo could not be read" if added is None else "Visual saved"
        )
        return HOST.toast(editor(date, request.form.get("opened", "")), message)