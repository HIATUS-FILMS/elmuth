# Audio settings of the playout, sent to ffplayout (PlayoutConfig.audio)


import flask_login
import requests
from flask import request
from markupsafe import Markup

from bcolors import console_log
from ffplayout import ffheaders, readaddress, readid

# loudness_scope value that turns the EBU R128 normalization off, to be checked on the ffplayout side
LOUDNESS_OFF = "none"
LOUDNESS_ON = "all"

PRESETS = {
    "custom": {"label": "Custom"},
    "ebu": {
        "label": "EBU R128 (Europe)",
        "loudness_target_lufs": -23.0,
        "loudness_true_peak_ceiling_dbtp": -1.0,
    },
    "atsc": {
        "label": "ATSC A/85 (USA)",
        "loudness_target_lufs": -24.0,
        "loudness_true_peak_ceiling_dbtp": -2.0,
    },
    "streaming": {
        "label": "Streaming (-14 LUFS)",
        "loudness_target_lufs": -14.0,
        "loudness_true_peak_ceiling_dbtp": -1.0,
    },
}

# key, label, default shown to the user (None = not shown), step
BASIC_FIELDS = [
    ("volume", "Volume", "1", "0.01"),
    ("compressor_ratio", "Compression ratio", "3:1", "0.1"),
    ("pause_threshold_dbfs", "Pause threshold (RMS dBFS)", "-55 dBFS", "1"),
    ("loudness_target_lufs", "Target LUFS", "-23 LUFS", "0.1"),
    ("loudness_true_peak_ceiling_dbtp", "True peak ceiling (dBTP)", "-1 dBTP", "0.1"),
    ("loudness_max_gain_db", "Maximum leveler gain (dB)", "+8 dB", "0.5"),
    ("loudness_max_attenuation_db", "Maximum leveler attenuation (dB)", "-12 dB", "0.5"),
]

ADVANCED_FIELDS = [
    ("compressor_threshold_dbfs", "Compressor threshold (dBFS)", None, "1"),
    ("compressor_attack_ms", "Compressor attack (ms)", None, "1"),
    ("compressor_hold_ms", "Compressor hold (ms)", None, "1"),
    ("compressor_release_ms", "Compressor release (ms)", None, "1"),
    ("compressor_strong_release_ms", "Compressor strong release (ms)", None, "1"),
    ("compressor_knee_db", "Compressor knee (dB)", None, "0.5"),
    ("pause_hold_ms", "Pause hold (ms)", None, "10"),
    ("pause_return_delay_ms", "Pause return delay (ms)", None, "10"),
    ("loudness_dead_band_lu", "Loudness dead band (LU)", None, "0.1"),
    ("loudness_silence_gate_lufs", "Silence gate (LUFS)", None, "1"),
    ("loudness_gain_up_db_per_second", "Gain up (dB/s)", None, "0.1"),
    ("loudness_gain_down_db_per_second", "Gain down (dB/s)", None, "0.1"),
    ("loudness_output_max_correction_db", "Output max correction (dB)", None, "0.5"),
    ("loudness_output_gain_up_db_per_second", "Output gain up (dB/s)", None, "0.05"),
    ("loudness_output_gain_down_db_per_second", "Output gain down (dB/s)", None, "0.05"),
]

NUMBER_FIELDS = [key for key, *_ in BASIC_FIELDS + ADVANCED_FIELDS]

# compressor presets : starting points, to check on air. A preset other than Custom sets all its values when saved.
COMPRESSOR_KEYS = (
    "compressor_ratio", "compressor_threshold_dbfs", "compressor_knee_db",
    "compressor_attack_ms", "compressor_release_ms", "compressor_strong_release_ms", "compressor_hold_ms",
)
COMPRESSOR_PRESETS = {
    "soft": {"label": "Soft", "values": {
        "compressor_ratio": 2.0, "compressor_threshold_dbfs": -22.0, "compressor_knee_db": 10.0,
        "compressor_attack_ms": 10.0, "compressor_release_ms": 1500.0, "compressor_strong_release_ms": 800.0, "compressor_hold_ms": 100.0}},
    "standard": {"label": "Standard", "values": {
        "compressor_ratio": 3.0, "compressor_threshold_dbfs": -26.0, "compressor_knee_db": 6.0,
        "compressor_attack_ms": 5.0, "compressor_release_ms": 1200.0, "compressor_strong_release_ms": 500.0, "compressor_hold_ms": 100.0}},
    "hard": {"label": "Hard", "values": {
        "compressor_ratio": 5.0, "compressor_threshold_dbfs": -30.0, "compressor_knee_db": 3.0,
        "compressor_attack_ms": 2.0, "compressor_release_ms": 600.0, "compressor_strong_release_ms": 250.0, "compressor_hold_ms": 100.0}},
}


def compressor_preset(audio):  # the preset whose values match the current ones, "custom" otherwise
    for key, preset in COMPRESSOR_PRESETS.items():
        if all(abs(float(audio.get(name, 0)) - value) < 1e-6 for name, value in preset["values"].items()):
            return key
    return "custom"


def compressor_curve(threshold, ratio, knee):  # SVG path of the transfer curve, -60..0 dB on both axes, 120 units wide
    def to_x(db):
        return (db + 60) / 60 * 120

    def to_y(db):
        return 120 - (db + 60) / 60 * 120

    ratio = max(float(ratio), 1.0)
    knee = max(float(knee), 0.0)
    points = []
    for step in range(-60, 1, 2):
        level = float(step)
        if knee > 0 and 2 * (level - threshold) > -knee and 2 * (level - threshold) < knee:
            out = level + (1 / ratio - 1) * (level - threshold + knee / 2) ** 2 / (2 * knee)
        elif level > threshold:
            out = threshold + (level - threshold) / ratio
        else:
            out = level
        out = max(-60.0, min(0.0, out))
        points.append(f"{to_x(level):.1f},{to_y(out):.1f}")
    return {
        "path": "M " + " L ".join(points),
        "threshold_x": round(to_x(max(-60.0, min(0.0, threshold))), 1),
        "threshold_y": round(to_y(max(-60.0, min(0.0, threshold))), 1),
    }


def curve_svg(curve):  # the compressor curve as SVG, the same markup on page load and on live update
    return Markup(
        '<svg id="compressor-curve" viewBox="-6 -6 132 132" class="w-28 h-28 rounded-lg bg-zinc-950 border border-zinc-800">'
        '<line x1="0" y1="120" x2="120" y2="0" stroke="currentColor" class="text-zinc-700" stroke-dasharray="2 3"/>'
        f'<line x1="{curve["threshold_x"]}" y1="0" x2="{curve["threshold_x"]}" y2="120" class="text-zinc-600" stroke="currentColor" stroke-dasharray="3 3"/>'
        f'<path d="{curve["path"]}" fill="none" stroke="currentColor" stroke-width="2" class="text-blue-400"/>'
        "</svg>"
    )


def scale_pct(value, low, high):  # position of a value on a scale, clamped to 0..100
    return round(max(0.0, min(100.0, (float(value) - low) / (high - low) * 100)), 2)


def get_audio_config():  # the audio part of the playout config, None if ffplayout does not answer
    try:
        response = requests.get(
            f"{readaddress()}/api/playout/config/{readid()}",
            headers=ffheaders(),
            timeout=5,
        )
        if response.status_code == 200:
            return response.json().get("audio")
    except Exception as e:
        console_log("ERROR", f"Unable to read the audio settings : {e}")
    return None


def current_preset(audio):  # the preset whose target and true peak match the current values
    for key, preset in PRESETS.items():
        if key == "custom":
            continue
        if (
            audio.get("loudness_target_lufs") == preset["loudness_target_lufs"]
            and audio.get("loudness_true_peak_ceiling_dbtp")
            == preset["loudness_true_peak_ceiling_dbtp"]
        ):
            return key
    return "custom"


def audio_state():  # everything the audio card needs, the typed values are shown again after an error
    audio = get_audio_config()
    if audio and request.method == "POST":
        for key in NUMBER_FIELDS:
            if key in request.form:
                audio[key] = request.form[key]
    state = {
        "audio": audio,
        "preset": current_preset(audio) if audio else "custom",
        "presets": PRESETS,
        "basic": BASIC_FIELDS,
        "advanced": ADVANCED_FIELDS,
        "loudness_on": bool(audio) and audio.get("loudness_scope") != LOUDNESS_OFF,
        "loudness_off": LOUDNESS_OFF,
    }
    if audio:
        state["comp_preset"] = compressor_preset(audio)
        state["comp_presets"] = COMPRESSOR_PRESETS
        state["curve"] = compressor_curve(
            float(audio.get("compressor_threshold_dbfs", -26)),
            float(audio.get("compressor_ratio", 3)),
            float(audio.get("compressor_knee_db", 6)),
        )
        state["marks"] = {
            "target": scale_pct(audio.get("loudness_target_lufs", -23), -40, 0),
            "peak": scale_pct(audio.get("loudness_true_peak_ceiling_dbtp", -1), -6, 0),
            "pause": scale_pct(audio.get("pause_threshold_dbfs", -55), -80, 0),
            "volume": scale_pct(audio.get("volume", 1), 0, 1.5),
            "gate": scale_pct(audio.get("loudness_silence_gate_lufs", -60), -80, 0),
        }
    return state


def audio_read_form(form):  # (payload for ffplayout, errors), the chosen standard fills the target and true peak
    payload, errors = {}, []
    for key in NUMBER_FIELDS:
        raw = form.get(key, "").strip()
        if not raw:
            continue
        try:
            payload[key] = float(raw)
        except ValueError:
            errors.append(f"Audio : {key.replace('_', ' ')} must be a number")

    preset = PRESETS.get(form.get("preset", "custom"))
    if preset and "loudness_target_lufs" in preset:
        payload["loudness_target_lufs"] = preset["loudness_target_lufs"]
        payload["loudness_true_peak_ceiling_dbtp"] = preset["loudness_true_peak_ceiling_dbtp"]

    compressor = COMPRESSOR_PRESETS.get(form.get("compressor_preset", "custom"))
    if compressor:
        payload.update(compressor["values"])

    payload["loudness_scope"] = LOUDNESS_ON if form.get("loudness_on") == "on" else LOUDNESS_OFF
    return payload, errors


def audio_apply(payload, restart=False):  # saves the audio part with the full config, returns the messages to show
    base = f"{readaddress()}/api/playout/config/{readid()}"
    try:
        read = requests.get(base, headers=ffheaders(), timeout=10)
    except Exception as e:
        return [{"type": "error", "text": f"Audio not saved, ffplayout did not answer : {e}"}]
    if read.status_code != 200:
        return [{"type": "error", "text": f"Audio not saved, ffplayout did not answer ({read.status_code})"}]

    config = read.json()
    config["audio"] = {**config.get("audio", {}), **payload}
    try:
        response = requests.put(base, headers=ffheaders(), json=config, timeout=20)
    except Exception as e:
        return [{"type": "error", "text": f"Audio not saved, ffplayout did not answer : {e}"}]
    if response.status_code not in (200, 201, 204):
        console_log("ERROR", f"Audio settings refused ({response.status_code}) : {response.text}")
        return [{"type": "error", "text": f"Audio not saved, refused by ffplayout ({response.status_code})"}]

    data = response.json() if response.content else {}
    if not (isinstance(data, dict) and data.get("requires_restart")):
        return [{"type": "success", "text": "Audio saved"}]
    if not restart:
        return [{"type": "warning", "text": "Audio saved, a restart of the playout is needed for it to apply"}]
    try:
        process = requests.post(
            f"{readaddress()}/api/control/{readid()}/process",
            headers=ffheaders(),
            json={"command": "restart"},
            timeout=15,
        )
    except Exception as e:
        return [{"type": "warning", "text": f"Audio saved, but the playout did not restart : {e}"}]
    if process.status_code != 200:
        return [{"type": "warning", "text": f"Audio saved, but the playout did not restart ({process.status_code})"}]
    return [{"type": "success", "text": "Audio saved, playout restarted"}]

def audio_register(app):  # the audio card of the settings page reads the state through this global
    app.jinja_env.globals["audio_state"] = audio_state
    app.jinja_env.globals["audio_curve_svg"] = curve_svg

    @app.route("/settings/audio/curve", methods=["GET"])
    @flask_login.login_required
    def audio_curve():  # the curve for the values typed in the compressor fields, refreshed live
        try:
            threshold = float(request.args.get("compressor_threshold_dbfs", -26))
            ratio = float(request.args.get("compressor_ratio", 3))
            knee = float(request.args.get("compressor_knee_db", 6))
        except ValueError:
            return "", 400
        return curve_svg(compressor_curve(threshold, ratio, knee))