# EPG (XMLTV) and M3U of the channel, built from the playlists ffplayout already holds

import datetime
import os
from xml.sax.saxutils import escape

import requests

from bcolors import console_log
from ffplayout import ffheaders, readaddress, readid
from media import get_media_row, media_name

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

DAY_START_DEFAULT = "00:00:00"


def detect_timezone():  # the IANA name of the server, None when it cannot be read
    tz = os.environ.get("TZ", "").lstrip(":")
    if tz:
        return tz
    try:
        with open("/etc/timezone", "r", encoding="utf-8") as tz_file:
            name = tz_file.read().strip()
        if name:
            return name
    except OSError:
        pass
    try:
        target = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in target:
            return target.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return None


def output_timezone(configured):  # Settings first, then the server, then the offset of the server clock
    for name in (configured, detect_timezone()):
        if name and ZoneInfo:
            try:
                return ZoneInfo(name)
            except Exception:
                continue
    return datetime.datetime.now().astimezone().tzinfo


def parse_clock(text):  # "HH:MM:SS" -> seconds, the default day start when empty or wrong
    try:
        hours, minutes, seconds = (int(part) for part in (text or DAY_START_DEFAULT).split(":"))
        return hours * 3600 + minutes * 60 + seconds
    except ValueError:
        return 0


def fetch_playlists(days, first_date, day_start):  # [(date, items)], days without a playlist are left out
    playlists = []
    for offset in range(days):
        date = (first_date + datetime.timedelta(days=offset)).strftime("%Y-%m-%d")
        try:
            response = requests.get(
                f"{readaddress()}/api/playlist/{readid()}?date={date}",
                headers=ffheaders(),
                timeout=10,
            )
        except Exception as e:
            console_log("ERROR", f"EPG : ffplayout did not answer for {date} : {e}")
            continue
        if response.status_code == 200:
            playlists.append((date, response.json().get("program", []), day_start))
    return playlists


def build_programmes(playlists, mark_new):  # the programmes of the window, each one lasting until the next one starts
    programmes, seen_new = [], set()
    for date, items, day_start in playlists:
        clock = parse_clock(day_start)
        day = datetime.datetime.strptime(date, "%Y-%m-%d")
        pending = None  # the programme waiting for its end, the jingles and stills after it are part of it
        for item in items:
            length = float(item["out"]) - float(item["in"])
            if item.get("ad"):  # jingles, stills and spots are not programmes
                clock += length
                continue
            if pending is not None:
                pending["stop"] = day + datetime.timedelta(seconds=clock)
            source = item.get("source", "")
            filename = os.path.basename(source) or item.get("title", "")
            title = media_name(source) or os.path.splitext(filename)[0]
            new = None
            if mark_new:
                row = get_media_row(filename)
                never_aired = not row or not row["firstaired"] or row["firstaired"] == date
                new = never_aired and filename not in seen_new
                if new:
                    seen_new.add(filename)
            pending = {"title": title, "start": day + datetime.timedelta(seconds=clock), "stop": None, "new": new}
            programmes.append(pending)
            clock += length
        if pending is not None:
            pending["stop"] = day + datetime.timedelta(seconds=clock)
    return programmes


def xmltv(programmes, channel_id, channel_name, tz):  # the XMLTV document
    fmt = "%Y%m%d%H%M%S %z"
    channel = escape(channel_id, {'"': "&quot;"})
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<tv generator-info-name="Elmuth">',
        f'  <channel id="{channel}">',
        f"    <display-name>{escape(channel_name)}</display-name>",
        "  </channel>",
    ]
    for programme in programmes:
        start = programme["start"].replace(tzinfo=tz).strftime(fmt)
        stop = programme["stop"].replace(tzinfo=tz).strftime(fmt)
        lines.append(f'  <programme start="{start}" stop="{stop}" channel="{channel}">')
        lines.append(f'    <title lang="fr">{escape(programme["title"])}</title>')
        if programme["new"] is True:
            lines.append("    <new />")
        elif programme["new"] is False:
            lines.append("    <previously-shown />")
        lines.append("  </programme>")
    lines.append("</tv>")
    return "\n".join(lines) + "\n"


def m3u(channel_id, channel_name, stream_url, epg_url):  # one channel, with the EPG attached
    name = channel_name.replace('"', "'")
    return (
        f'#EXTM3U x-tvg-url="{epg_url}"\n'
        f'#EXTINF:-1 tvg-id="{channel_id}" tvg-name="{name}",{name}\n'
        f"{stream_url}\n"
    )