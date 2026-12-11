# This is the media asset manager part of elmuth

import os
import sqlite3

import requests

from bcolors import console_log
from ffplayout import (
    ffheaders,
    readaddress,
    readid,
)

db = "databases/medias.db"

# the files elmuth can put in a playlist or in a graphics layer
MEDIA_EXTENSIONS = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".png", ".avif", ".gif")


def connect_db():
    connect = sqlite3.connect(db)
    connect.row_factory = sqlite3.Row
    return connect


def init_db():
    os.makedirs(os.path.dirname(db), exist_ok=True)
    connect = connect_db()
    connect.execute("""
        CREATE TABLE IF NOT EXISTS media (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT UNIQUE NOT NULL,
            medianame TEXT UNIQUE,
            filepath TEXT NOT NULL,
            type TEXT,
            fam TEXT,
            season TEXT,
            length TEXT,
            description TEXT,
            storage TEXT,
            firstaired TEXT,
            lastaired TEXT,
            present INTEGER DEFAULT 1,
            width INTEGER DEFAULT 0,
            height INTEGER DEFAULT 0
            )
    """)
    connect.commit()
    connect.close()
    console_log("INFO", "The media database was successfully loaded")
    migrate_db()


def migrate_db():
    connect = connect_db()
    cols = {r["name"] for r in connect.execute("PRAGMA table_info(media)")}
    if "duration" not in cols:
        connect.execute("ALTER TABLE media ADD COLUMN duration REAL")
    if "width" not in cols:
        connect.execute("ALTER TABLE media ADD COLUMN width INTEGER DEFAULT 0")
    if "height" not in cols:
        connect.execute("ALTER TABLE media ADD COLUMN height INTEGER DEFAULT 0")
    if "composition_id" not in cols:
        connect.execute("ALTER TABLE media ADD COLUMN composition_id TEXT")
    if "episode" not in cols:
        connect.execute("ALTER TABLE media ADD COLUMN episode TEXT")
    if "ad" not in cols:
        connect.execute("ALTER TABLE media ADD COLUMN ad INTEGER DEFAULT 0")
    connect.commit()
    connect.close()


def get_media_row(filename):  # one media of the database, None if unknown
    connect = connect_db()
    try:
        return connect.execute(
            "SELECT * FROM media WHERE filename = ?", (filename,)
        ).fetchone()
    finally:
        connect.close()


def mark_media_aired(filename, date):  # the first airing is kept, the last airing moves to the date
    connect = connect_db()
    try:
        with connect:
            connect.execute(
                """UPDATE media
                   SET firstaired = COALESCE(NULLIF(firstaired, ''), ?), lastaired = ?
                   WHERE filename = ?""",
                (date, date, filename),
            )
    finally:
        connect.close()


def media_name(source):  # the name given in the MAM, None if there is none
    if not source:
        return None
    row = get_media_row(os.path.basename(source))
    return row["medianame"] if row and row["medianame"] else None


def set_media_graphics(filename, composition_id, ad):  # linked composition and ad flag of a media
    connect = connect_db()
    try:
        with connect:
            connect.execute(
                "UPDATE media SET composition_id = ?, ad = ? WHERE filename = ?",
                (composition_id or None, 1 if ad else 0, filename),
            )
    finally:
        connect.close()


def write_db(name, path, length, duration, width=0, height=0):
    connect = connect_db()
    try:
        with connect:
            connect.execute(
                """INSERT INTO media (filename, filepath, length, duration, width, height) VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(filename) DO UPDATE SET
                       filepath = excluded.filepath,
                       length = excluded.length,
                       duration = excluded.duration,
                       width = excluded.width,
                       height = excluded.height""",
                (name, path, length, float(duration), int(width), int(height)),
            )
    except Exception as e:
        console_log("ERROR", f"An error occurred while writing the media : {e}")
    finally:
        connect.close()


def get_known_size(name):  # size already in the database, the png is not downloaded again
    connect = connect_db()
    row = connect.execute(
        "SELECT width, height FROM media WHERE filename = ?", (name,)
    ).fetchone()
    connect.close()
    if row and row["width"] > 0 and row["height"] > 0:
        return row["width"], row["height"]
    return None


def get_data(source_path):
    url = readaddress() + "/api/file/" + readid() + "/browse"

    payload = {"source": source_path, "folders_only": False}

    data = requests.post(url, headers=ffheaders(), json=payload, timeout=30)

    if data.status_code == 200:
        return data.json()
    else:
        console_log("ERROR", f"API error {data.status_code} for the path {source_path}")
        return {}


def format_length(duration_sec):  # 75 gives 01:15, one hour or more gives 01:01:15
    total_seconds = int(duration_sec)
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    seconds = total_seconds % 60

    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def media_agent(path_current=""):
    call_api = get_data(path_current)

    files = call_api.get("files", [])
    folders = call_api.get("folders", [])

    for file in files:
        name = file.get("name")

        if name.lower().endswith(MEDIA_EXTENSIONS):
            console_log("INFO", f"The file {name} has been found in {path_current}")

            duration_sec = file.get("duration", 0)
            width, height = 0, 0

            if name.lower().endswith(".png"):
                width, height = get_known_size(name) or get_image_size(
                    path_current, name
                )

            write_db(
                name,
                path_current,
                format_length(duration_sec),
                duration_sec,
                width,
                height,
            )

        else:
            console_log(
                "WARN", f"The file {name} is not compatible (Wrong file extension)"
            )

    for folder in folders:
        if path_current:
            path_new = f"{path_current}/{folder}"

        else:
            path_new = folder

        console_log("INFO", f"Scanning {path_new}")

        media_agent(path_new)


def media_file_path(source):  # path ffplayout opens, source is relative to the storage
    source = source.removeprefix("/tv-media/").lstrip("/")
    return f"/tv-media/{source}"


def fetch_media(source, timeout=5):  # bytes of a media file, None if ffplayout does not give it
    try:
        file_path = media_file_path(source)
        token_resp = requests.post(
            f"{readaddress()}/api/file/{readid()}/access-token",
            headers=ffheaders(),
            json={"filename": file_path},
            timeout=timeout,
        )
        if token_resp.status_code != 200:
            return None
        token = token_resp.json().get("access")

        response = requests.get(
            f"{readaddress()}/file/{readid()}{file_path}?access={token}",
            timeout=timeout,
        )
        if response.status_code != 200:
            return None
        return response.content
    except Exception as e:
        console_log("ERROR", f"Unable to read {source} : {e}")
        return None


def get_image_size(path_current, name):  # width and height of a png, 0 if unknown
    try:
        token_url = f"{readaddress()}/api/file/{readid()}/access-token"
        file_path = media_file_path(
            f"{path_current}/{name}" if path_current else name
        )

        token_resp = requests.post(
            token_url, headers=ffheaders(), json={"filename": file_path}, timeout=5
        )

        if token_resp.status_code != 200:
            console_log(
                "ERROR",
                f"Unable to get the access token for {name} ({token_resp.status_code})",
            )
            return 0, 0

        token = token_resp.json().get("access")

        image_url = f"{readaddress()}/file/{readid()}{file_path}?access={token}"

        # the size is in the first 24 bytes of a png
        with requests.get(image_url, timeout=5, stream=True) as response:
            if response.status_code != 200:
                console_log(
                    "ERROR", f"Unable to download {name} ({response.status_code})"
                )
                return 0, 0

            header = response.raw.read(24)

        if header[:8] == b"\x89PNG\r\n\x1a\n":
            width = int.from_bytes(header[16:20], "big")
            height = int.from_bytes(header[20:24], "big")
            return width, height

        console_log("ERROR", f"The file {name} is not a valid png")

    except Exception as e:
        console_log("ERROR", f"Image analyze error {name} : {e}")
    return 0, 0