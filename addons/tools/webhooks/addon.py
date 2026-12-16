# webhooks addon : sends a text to Discord or to any generic webhook, endpoints come from its settings

import ipaddress
import json
import socket
from urllib.parse import urlsplit

import requests

TYPES = ("discord", "generic")
DISCORD_LIMIT = 2000
TIMEOUT = 10


HOST = None  # given by Elmuth in register(host)


def register(host):  # called once by Elmuth at startup
    global HOST
    HOST = host


def log(level, text):  # the Elmuth logs, a print when the addon runs alone
    if HOST is not None:
        HOST.log(level, text)
    else:
        print(f"[{level}] webhooks : {text}")


def guess_type(url):  # discord for a discord address, generic for any other
    host = urlsplit(url).hostname or ""
    return "discord" if host.endswith(("discord.com", "discordapp.com")) else "generic"


def parse_endpoints(
    items,
):  # {name: (type, url)} from the lines of Settings, a line that cannot be read is logged and skipped
    endpoints = {}
    for item in items:
        if isinstance(item, dict):
            name, endpoint_type, url = (
                item.get("name", ""),
                item.get("type", ""),
                item.get("url", ""),
            )
        else:  # the text of the first version, "name | type | url", or only an address
            parts = [part.strip() for part in str(item).split("|")]
            url = parts[-1]
            endpoint_type = parts[1] if len(parts) == 3 else guess_type(url)
            name = parts[0] if len(parts) == 3 else ""
        name = name or ("Discord" if guess_type(url) == "discord" else "Webhook")
        while name in endpoints:  # two lines with the same name keep both
            name += " 2"
        if endpoint_type not in TYPES or not url:
            log(
                "ERROR",
                f"Webhook line ignored, it needs a name, a type and an address : {item}",
            )
            continue
        endpoints[name] = (endpoint_type, url)
    return endpoints


def public_url_error(
    url,
):  # None when the address is a public https one, otherwise why it is refused
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return "the address must be an https address"
    try:
        infos = socket.getaddrinfo(
            parts.hostname, parts.port or 443, proto=socket.IPPROTO_TCP
        )
    except OSError:
        return f"{parts.hostname} cannot be resolved"
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
            or address.is_multicast
            or address.is_unspecified
        ):
            return f"{parts.hostname} points to a private or internal address"
    return None


def payload(endpoint_type, text):  # the body each service expects
    if endpoint_type == "discord":
        return {"content": text[:DISCORD_LIMIT]}
    return {"text": text}


def send(endpoint_name, text, endpoints):  # True when the webhook accepted the message
    if endpoint_name not in endpoints:
        log("ERROR", f"Webhook unknown : {endpoint_name}")
        return False
    endpoint_type, url = endpoints[endpoint_name]
    error = public_url_error(url)
    if error:
        log("ERROR", f"Webhook {endpoint_name} refused : {error}")
        return False
    try:
        response = requests.post(
            url, json=payload(endpoint_type, text), timeout=TIMEOUT
        )
    except Exception as e:
        log("ERROR", f"Webhook {endpoint_name} did not answer : {e}")
        return False
    if response.status_code not in (200, 201, 204):
        log(
            "ERROR",
            f"Webhook {endpoint_name} refused by the service ({response.status_code})",
        )
        return False
    log("INFO", f"Webhook {endpoint_name} sent")
    return True


def send_file(
    endpoint_name, text, filename, content, endpoints
):  # True when the webhook accepted the picture, sent with its text
    if endpoint_name not in endpoints:
        log("ERROR", f"Webhook unknown : {endpoint_name}")
        return False
    endpoint_type, url = endpoints[endpoint_name]
    error = public_url_error(url)
    if error:
        log("ERROR", f"Webhook {endpoint_name} refused : {error}")
        return False
    if endpoint_type == "discord":
        data = {"payload_json": json.dumps({"content": text[:DISCORD_LIMIT]})}
        files = {"files[0]": (filename, content, "image/png")}
    else:
        data = {"text": text}
        files = {"file": (filename, content, "image/png")}
    try:
        response = requests.post(url, data=data, files=files, timeout=TIMEOUT * 3)
    except Exception as e:
        log("ERROR", f"Webhook {endpoint_name} did not answer : {e}")
        return False
    if response.status_code not in (200, 201, 204):
        log(
            "ERROR",
            f"Webhook {endpoint_name} refused by the service ({response.status_code})",
        )
        return False
    log("INFO", f"Webhook {endpoint_name} sent the picture")
    return True


def services(
    host,
):  # what the other addons can use, bound to the endpoints of this addon
    def endpoints():
        return parse_endpoints(host.settings().get("endpoints", []))

    def endpoint_names():
        return list(endpoints())

    def send_text(endpoint_name, text):
        return send(endpoint_name, text, endpoints())

    def send_picture(endpoint_name, text, filename, content):
        return send_file(endpoint_name, text, filename, content, endpoints())

    return {"endpoints": endpoint_names, "send": send_text, "send_file": send_picture}