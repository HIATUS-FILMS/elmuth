# This will send and recieve informations via the ffplayout API

import datetime
import json
import sqlite3
import time

import requests
from cryptography.fernet import Fernet

cached_token = None
token_expiration_time = None


def readconfig():
    with open("settings/config.json", "r", encoding="utf-8") as config_scan:
        return json.load(config_scan)


def readaddress():
    return readconfig()["ffplayout"]["base_url"]


def readkey():
    return readconfig()["ffplayout"]["private_key"]


def readid():
    return readconfig()["ffplayout"]["channel_id"]


def read_db():
    with open("settings/config.json", "r", encoding="utf-8") as db_scan:
        db_read = json.load(db_scan)

    auth_path = db_read["db"]["auth_path"]
    authdb = sqlite3.connect(auth_path)
    try:
        with authdb:
            cursor_auth = authdb.cursor()
            cursor_auth.execute("SELECT username, password FROM el_ffplayout LIMIT 1")
            return cursor_auth.fetchone()
    finally:
        authdb.close()


def pass_decrypt():
    cipher_suite = Fernet(readkey().encode("utf-8"))
    plain_text = cipher_suite.decrypt(read_db()[1])
    return plain_text.decode("utf-8")


def get_new_access_token():
    global cached_token, token_expiration_time

    client_id = read_db()[0]
    client_secret = pass_decrypt()
    token_url = readaddress() + "/auth/login"

    body = {"username": client_id, "password": client_secret}

    response = requests.post(token_url, json=body)

    if response.status_code != 200:
        raise Exception(f"Failed auth to ffplayout : {response.text}")

    data = response.json()

    cached_token = data["access"]
    token_expiration_time = time.time() + (45 * 60 - 60)

    return cached_token


def get_access_token():
    global cached_token, token_expiration_time
    if cached_token and time.time() < token_expiration_time:
        return cached_token
    return get_new_access_token()


def ffheaders():
    return {
        "Authorization": f"Bearer {get_access_token()}",
        "Content-Type": "application/json",
    }


CURRENT_HINTS = {"playlist_date": "", "time": 0.0}  # what the last answer of ffplayout said about its playlist


def getinfo_current_media():
    headers = ffheaders()
    url = readaddress() + "/api/control/" + readid() + "/media/current"
    getinfo = requests.get(url, headers=headers)
    if getinfo.status_code == 200:
        current = getinfo.json()
        CURRENT_HINTS.update(playlist_date=str(current.get("playlist_date") or ""), time=time.time())
        return current


def known_playlist_date():  # the date of the playlist in use when the channel plays an infinite playlist, "" otherwise
    if time.time() - CURRENT_HINTS["time"] > 10:
        return ""
    return CURRENT_HINTS["playlist_date"]


def ignored_reason(result):  # why ffplayout did nothing for a command, "" when it did it
    if isinstance(result, dict) and result.get("operation") == "ignored":
        if result.get("reason") == "live_ingest_active":
            return "a live input is on air"
        return str(result.get("reason", "nothing done"))
    return ""


def getinfo_current_playlist():
    headers = ffheaders()
    today = datetime.date.today().strftime("%Y-%m-%d")
    url = readaddress() + "/api/playlist/" + readid() + "?date=" + today
    getinfo = requests.get(url, headers=headers)
    if getinfo.status_code == 200:
        return getinfo.json()


def sendinfo_overlay():
    headers = ffheaders()
    url = readaddress() + "/api/control/" + readid() + "/text"
    sendinfo = requests.post(url, headers=headers)
    if sendinfo.status_code == 200:
        return sendinfo.json()


def sendinfo_prev():
    headers = ffheaders()
    url = readaddress() + "/api/control/" + readid() + "/playout"
    data = {"control": "back"}
    sendinfo = requests.post(url, headers=headers, json=data)
    if sendinfo.status_code == 200:
        return sendinfo.json()


def sendinfo_play():
    headers = ffheaders()
    url = readaddress() + "/api/control/" + readid() + "/process"
    data = {"command": "start"}
    sendinfo = requests.post(url, headers=headers, json=data)
    if sendinfo.status_code == 200:
        return sendinfo.json()


def sendinfo_stop():
    headers = ffheaders()
    url = readaddress() + "/api/control/" + readid() + "/process"
    data = {"command": "stop"}
    sendinfo = requests.post(url, headers=headers, json=data)
    if sendinfo.status_code == 200:
        return sendinfo.json()


def sendinfo_next():
    headers = ffheaders()
    url = readaddress() + "/api/control/" + readid() + "/playout"
    data = {"control": "next"}
    sendinfo = requests.post(url, headers=headers, json=data)
    if sendinfo.status_code == 200:
        return sendinfo.json()