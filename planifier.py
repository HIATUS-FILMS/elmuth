# This is the scheduler of elmuth, letting you create playlists with your medias

import datetime
import json
import time

import requests
from flask import session

from bcolors import console_log
from ffplayout import (
    ffheaders,
    getinfo_current_media,
    known_playlist_date,
    readaddress,
    readconfig,
    readid,
)
from media import connect_db

STORAGE_ROOT = "/var/lib/ffplayout/tv-media"


def get_schedule_media_row(filename):
    connect = connect_db()
    try:
        return connect.execute(
            "SELECT filepath, length, duration FROM media WHERE filename = ?",
            (filename,),
        ).fetchone()
    finally:
        connect.close()


def length_to_seconds(text):
    seconds = 0
    for part in text.split(":"):
        seconds = seconds * 60 + int(part)
    return seconds


def format_duration(item):
    total_seconds = int(round(get_item_length(item)))
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    seconds = total_seconds % 60
    if hours > 0:
        item["formatted_duration"] = f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    else:
        item["formatted_duration"] = f"{minutes:02d}:{seconds:02d}"


def fetch_api_items(date):
    try:
        response = requests.get(
            f"{readaddress()}/api/playlist/{readid()}?date={date}", headers=ffheaders()
        )
        if response.status_code == 200:
            return response.json().get("program", [])
    except Exception as e:
        console_log("ERROR", f"Error retrieving the playlist for {date} : {e}")
    return []


def get_deleted(date):
    data = session.get("draft_deleted", {})
    if data.get("date") == date:
        return data.get("indices", [])
    return []


def get_day_start_seconds():  # gets the start of the playlist from the config, ffplayout starts its playlists at day_start
    try:
        day_start = readconfig().get("ffplayout", {}).get("day_start", "00:00:00")

        if (
            not day_start
        ):  # an empty day start means we don't know it, so the playlist is counted from 00:00:00
            return 0

        hours, minutes, seconds = [float(part) for part in day_start.split(":")]
        return hours * 3600 + minutes * 60 + seconds
    except Exception as e:
        console_log("ERROR", f"Error reading day_start : {e}")
        return 0


def get_item_length(
    item,
):  # real airing length of an item, a cut or stretched item is not as long as its file
    if "out" in item:
        return float(item["out"]) - float(item.get("in", 0))
    return float(item.get("duration", 0))


def get_playing_seconds():  # where "now" is on the clock of the playlist, which starts at day_start
    now = datetime.datetime.now()
    seconds_now = now.hour * 3600 + now.minute * 60 + now.second
    if (
        seconds_now < get_day_start_seconds()
    ):  # after midnight, but still in the playlist of yesterday
        seconds_now += 86400
    return seconds_now


def get_playing_date():  # date of the playlist that is on air
    infinite_date = known_playlist_date()  # an infinite playlist keeps its own date from a day to the next
    if infinite_date:
        return infinite_date
    now = datetime.datetime.now()
    seconds_now = now.hour * 3600 + now.minute * 60 + now.second
    if seconds_now < get_day_start_seconds():
        return (now.date() - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    return now.date().strftime("%Y-%m-%d")


def find_current_index(
    items, current_media, planned_starts
):  # finds which item of the playlist is on air
    index = current_media.get("index")
    if isinstance(index, int) and 0 <= index < len(
        items
    ):  # ffplayout gives the position
        return index

    source = current_media.get("media", {}).get("source")
    same_source = [
        position
        for position, item in enumerate(items)
        if item.get("source") == source and not item.get("pending_delete")
    ]
    if not same_source:
        return None
    # a repeated media (a logo for example) can be anywhere, so the closest to the planned time wins
    return min(
        same_source,
        key=lambda position: abs(planned_starts[position] - get_playing_seconds()),
    )


def get_distinct_values(column):
    connect = connect_db()
    try:
        rows = connect.execute(
            f"SELECT DISTINCT {column} FROM media WHERE {column} IS NOT NULL AND {column} != '' ORDER BY {column}"
        ).fetchall()
        return [row[0] for row in rows]
    finally:
        connect.close()


def get_media_lookup():
    lookup = {}
    connect = connect_db()
    try:
        rows = connect.execute(
            "SELECT filename, type, fam, description FROM media"
        ).fetchall()
        for row in rows:
            lookup[row["filename"]] = row
    finally:
        connect.close()
    return lookup


def add_media_info(items, media_lookup=None):
    if media_lookup is None:
        media_lookup = get_media_lookup()

    for item in items:
        source = item.get("source", "")
        filename = source.split("/")[-1]
        row = media_lookup.get(filename)
        if row:
            item["type"] = row["type"]
            item["fam"] = row["fam"]
            item["description"] = row["description"]


def get_planned_starts(items, day_start_seconds=None):
    if day_start_seconds is None:
        day_start_seconds = get_day_start_seconds()

    planned_clock = day_start_seconds
    planned_starts = []
    for item in items:
        planned_starts.append(planned_clock)
        if not item.get("pending_delete"):
            planned_clock += get_item_length(item)
    return planned_starts


PLAYLIST_CACHE = {"date": None, "items": [], "loaded_at": 0.0}
PLAYLIST_CACHE_SECONDS = 30


def get_cached_items(date):  # the playlist of the date, read again every 30 seconds
    now = time.time()
    if (
        PLAYLIST_CACHE["date"] != date
        or now - PLAYLIST_CACHE["loaded_at"] > PLAYLIST_CACHE_SECONDS
    ):
        PLAYLIST_CACHE.update(date=date, items=fetch_api_items(date), loaded_at=now)
    return PLAYLIST_CACHE["items"]


def get_playout_state():  # media on air, seconds left on it and the next source, None if unknown
    current = getinfo_current_media()
    if not current or "elapsed" not in current:
        return None

    items = get_cached_items(get_playing_date())
    if not items:
        return None
    index = find_current_index(items, current, get_planned_starts(items))
    if index is None:
        return None

    remaining = get_item_length(items[index]) - float(current["elapsed"])
    next_source = items[index + 1]["source"] if index + 1 < len(items) else None
    return {
        "current": items[index]["source"],
        "remaining": max(remaining, 0.0),
        "elapsed": float(current["elapsed"]),
        "next": next_source,
        "live": bool(current.get("ingest")),  # a live input is on air, the clip is only what is under it
    }


def add_airing_times(items, date):
    day_start_seconds = get_day_start_seconds()
    planned_starts = get_planned_starts(items, day_start_seconds)
    start_times = list(planned_starts)

    if date == get_playing_date():
        try:
            current_media = getinfo_current_media()
            current_index = (
                find_current_index(items, current_media, planned_starts)
                if current_media
                else None
            )
            if current_index is not None and "elapsed" in current_media:
                elapsed = float(current_media["elapsed"])
                now_seconds = get_playing_seconds()
                start_times[current_index] = now_seconds - elapsed
                clock = now_seconds + max(
                    get_item_length(items[current_index]) - elapsed, 0
                )
                for position in range(current_index + 1, len(items)):
                    start_times[position] = clock
                    if not items[position].get("pending_delete"):
                        clock += get_item_length(items[position])
        except Exception as e:
            console_log("ERROR", f"Error reading the current media : {e}")

    for position, item in enumerate(items):
        if item.get("pending_delete"):
            item["start_time"] = "--:--:--"
            continue
        total_seconds = int(start_times[position]) % 86400
        item["start_time"] = (
            f"{total_seconds // 3600:02d}:{(total_seconds % 3600) // 60:02d}:{total_seconds % 60:02d}"
        )


def prepare_items(api_items, date):
    deleted = get_deleted(date)
    items = []
    for i, item in enumerate(api_items):
        item["pending_delete"] = i in deleted
        items.append(item)
    items = items + session.get("draft_playlist", [])
    add_airing_times(items, date)
    add_media_info(items, get_media_lookup())
    for item in items:
        format_duration(item)
    return items


def parse_playlist_file(raw, selected_date):  # (playlist for the date, None) or (None, error message)
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "The file is not a valid JSON file"

    items = data.get("program") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return None, "No program list found in the file"

    program = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict) or not isinstance(item.get("source"), str) or not item["source"]:
            return None, f"Item {index} has no source"
        try:
            start = float(item.get("in", 0))
            duration = float(item.get("duration", 0))
            end = float(item.get("out", duration))
        except (TypeError, ValueError):
            return None, f"Item {index} has a wrong in, out or duration value"
        if duration <= 0 or end <= start:
            return None, f"Item {index} has an invalid in/out range"
        program.append({**item, "in": start, "out": end, "duration": duration})

    return {"date": selected_date, "program": program}, None