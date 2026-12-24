# installs an addon from a zip, switched off, the code runs only after a restart and when it is switched on

import json
import os
import re
import shutil
import stat
import zipfile

import flask_login
from flask import render_template_string, request

import addon_loader
from bcolors import console_log

MAX_ZIP_BYTES = 10 * 1024 * 1024
MAX_FILES = 300
MAX_UNZIPPED_BYTES = 50 * 1024 * 1024
PAGE = """{% extends "base.html" %}{% block content %}
<div class="text-zinc-100 h-full flex flex-col font-sans">{% include "modules/navbar.html" %}
<div class="mx-auto mt-6 max-w-xl bg-zinc-900 border border-zinc-800/80 rounded-2xl p-6 flex flex-col gap-3 text-sm">
<p class="font-medium">{{ title }}</p><p class="text-zinc-400 text-xs">{{ text }}</p>
<a href="/settings" class="self-start border border-zinc-800/80 hover:bg-zinc-700 text-xs font-medium py-2 px-4 rounded-lg">Back to Settings</a>
</div></div>{% endblock %}"""


def folder_depth(name):  # 0 for a file at the top of the zip
    return name.count("/")


def read_zip(
    archive,
):  # (prefix, manifest) of the addon in the zip, the addon.json nearest to the top
    manifests = sorted(
        (
            name
            for name in archive.namelist()
            if name.endswith("addon.json") and "__MACOSX" not in name
        ),
        key=folder_depth,
    )
    if not manifests or manifests[0].count("/") > 1:
        raise ValueError("no addon.json at the top of the zip")
    prefix = manifests[0][: -len("addon.json")]
    manifest = json.loads(archive.read(manifests[0]).decode("utf-8"))
    for key in addon_loader.MANIFEST_KEYS:
        if key not in manifest:
            raise ValueError(f"the manifest misses {key}")
    if manifest["category"] not in addon_loader.API_VERSIONS:
        raise ValueError(f"unknown category {manifest['category']}")
    problems = addon_loader.validate_manifest(manifest)
    if problems:
        raise ValueError("the manifest is not valid : " + " ; ".join(problems))
    if prefix + manifest["entry"] not in archive.namelist():
        raise ValueError(f"the entry {manifest['entry']} is not in the zip")
    return prefix, manifest


def extract(
    archive, prefix, target
):  # only the files under the prefix, every path is checked before one is written
    members = [
        info
        for info in archive.infolist()
        if info.filename.startswith(prefix)
        and not info.is_dir()
        and "__pycache__" not in info.filename
    ]
    if (
        len(members) > MAX_FILES
        or sum(info.file_size for info in members) > MAX_UNZIPPED_BYTES
    ):
        raise ValueError("the zip is too big")
    if any(stat.S_ISLNK(info.external_attr >> 16) for info in members):
        raise ValueError("the zip contains a symbolic link")
    root = os.path.abspath(target)
    destinations = []
    for info in members:
        destination = os.path.abspath(os.path.join(root, info.filename[len(prefix) :]))
        if not destination.startswith(root + os.sep):
            raise ValueError(f"unsafe path {info.filename}")
        destinations.append((info, destination))
    for info, destination in destinations:
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        with archive.open(info) as source, open(destination, "wb") as kept_file:
            kept_file.write(source.read())


def addon_install_register(app):
    @app.route("/settings/addons/install", methods=["POST"])
    @flask_login.login_required
    def addon_install():
        upload = request.files.get("addon_zip")
        if (
            not upload
            or not upload.filename.lower().endswith(".zip")
            or (request.content_length or 0) > MAX_ZIP_BYTES
        ):
            return (
                render_template_string(
                    PAGE,
                    title="Nothing installed",
                    text="Pick a .zip file of 10 MB at most.",
                ),
                400,
            )
        target, created = "", False
        try:
            with zipfile.ZipFile(upload.stream) as archive:
                prefix, manifest = read_zip(archive)
                category, name = manifest["category"], manifest["name"]
                target = os.path.join(addon_loader.ADDONS_DIR, category, name)
                if os.path.exists(target):
                    raise ValueError(
                        f"{category}/{name} is already installed, delete its folder first to replace it"
                    )
                created = True  # from here a failure removes what was written
                extract(archive, prefix, target)
        except (ValueError, zipfile.BadZipFile, OSError) as e:
            if created:  # nothing stays of an addon that was refused
                shutil.rmtree(target, ignore_errors=True)
            console_log("ERROR", f"Addon install refused : {e}")
            return (
                render_template_string(PAGE, title="Nothing installed", text=str(e)),
                400,
            )
        from web.settings import config_load, config_write

        config = config_load()
        config["addons_enabled"][
            f"{category}/{name}"
        ] = False  # switched off until the person reads what it is
        config_write(config)
        console_log("INFO", f"Addon {category}/{name} installed, switched off")
        return render_template_string(
            PAGE,
            title=f"{name} installed",
            text="Restart Elmuth, then switch it on in Settings, Addons. An add-on runs code on your server : switch on only the ones you trust.",
        )