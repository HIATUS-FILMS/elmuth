# public EPG and M3U routes, the programmes are cached for a few minutes

import datetime
import os
import time
from zoneinfo import TZPATH, available_timezones

from flask import Response, request

import epg
from bcolors import console_log
from ffplayout import readid
from web.settings import config_load

CACHE_SECONDS = 600
cache = {"key": None, "time": 0.0, "programmes": None}


def epg_settings():  # the EPG part of the Elmuth config, with the defaults
    return config_load().get("epg", {})


def cached_programmes(settings):  # the programmes of the window, reused for a few minutes
    today = datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    key = (settings["days"], settings["mark_new"], today.date().isoformat())
    if cache["key"] == key and time.time() - cache["time"] < CACHE_SECONDS:
        return cache["programmes"]
    playlists = epg.fetch_playlists(settings["days"], today, "00:00:00")
    programmes = epg.build_programmes(playlists, settings["mark_new"])
    cache.update({"key": key, "time": time.time(), "programmes": programmes})
    console_log("INFO", f"EPG built : {len(programmes)} programmes over {len(playlists)} days")
    return programmes


REGIONS = ("Africa", "America", "Antarctica", "Arctic", "Asia", "Atlantic", "Australia", "Europe", "Indian", "Pacific")

# used when the server has no timezone database (typical on Windows without the tzdata package)
FALLBACK_TIMEZONES = [
    "Africa/Cairo", "Africa/Casablanca", "Africa/Johannesburg", "Africa/Lagos", "Africa/Nairobi",
    "America/Argentina/Buenos_Aires", "America/Chicago", "America/Denver", "America/Los_Angeles",
    "America/Mexico_City", "America/New_York", "America/Sao_Paulo", "America/Toronto",
    "Asia/Dubai", "Asia/Hong_Kong", "Asia/Jerusalem", "Asia/Kolkata", "Asia/Shanghai",
    "Asia/Singapore", "Asia/Tokyo",
    "Australia/Perth", "Australia/Sydney",
    "Europe/Amsterdam", "Europe/Athens", "Europe/Berlin", "Europe/Brussels", "Europe/Dublin",
    "Europe/Helsinki", "Europe/Istanbul", "Europe/Lisbon", "Europe/London", "Europe/Madrid",
    "Europe/Moscow", "Europe/Paris", "Europe/Prague", "Europe/Rome", "Europe/Stockholm",
    "Europe/Vienna", "Europe/Warsaw", "Europe/Zurich",
    "Pacific/Auckland", "Pacific/Honolulu",
    "UTC",
]


def geographic_timezones(current=None):  # the zones a person would pick, without the technical aliases
    names = set()
    for base in TZPATH:
        try:
            with open(os.path.join(base, "zone.tab"), "r", encoding="utf-8") as zone_file:
                for line in zone_file:
                    if line.startswith("#") or not line.strip():
                        continue
                    names.add(line.split("\t")[2].strip())
            break
        except OSError:
            continue
    if not names:
        names = {name for name in available_timezones() if name.split("/")[0] in REGIONS}
    if not names:
        names = set(FALLBACK_TIMEZONES)
    names.add("UTC")
    if current:  # a saved zone stays selectable even when the list does not know it
        names.add(current)
    return names


def timezone_groups(current=None):  # [(continent, [zones])] for the Settings list
    groups = {}
    for name in sorted(geographic_timezones(current)):
        region = name.split("/")[0] if "/" in name and name.split("/")[0] in REGIONS else "Other"
        groups.setdefault(region, []).append(name)
    return sorted(groups.items())


def epg_register(app):
    app.jinja_env.globals["timezone_groups"] = timezone_groups

    @app.route("/epg.xml", methods=["GET"])
    def epg_xml():  # XMLTV of the channel, public like the HLS files
        settings = epg_settings()
        tz = epg.output_timezone(settings["timezone"])
        programmes = cached_programmes(settings)
        body = epg.xmltv(programmes, settings["channel_id"], settings["channel_name"], tz)
        return Response(body, mimetype="application/xml")

    @app.route("/playlist.m3u", methods=["GET"])
    def playlist_m3u():  # M3U with the HLS stream of the channel, the EPG attached
        settings = epg_settings()
        stream_url = settings["hls_url"] or f"{request.host_url}public/{readid()}/live/master.m3u8"
        epg_url = f"{request.host_url}epg.xml"
        body = epg.m3u(settings["channel_id"], settings["channel_name"], stream_url, epg_url)
        return Response(body, mimetype="audio/x-mpegurl")