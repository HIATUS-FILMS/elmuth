# Audio settings of the playout, sent to ffplayout (PlayoutConfig.audio)


import requests
from flask import request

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
    return {
        "audio": audio,
        "preset": current_preset(audio) if audio else "custom",
        "presets": PRESETS,
        "basic": BASIC_FIELDS,
        "advanced": ADVANCED_FIELDS,
        "loudness_on": bool(audio) and audio.get("loudness_scope") != LOUDNESS_OFF,
        "loudness_off": LOUDNESS_OFF,
    }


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

    payload["loudness_scope"] = LOUDNESS_ON if form.get("loudness_on") == "on" else LOUDNESS_OFF
    return payload, errors


def audio_apply(payload, restart=False):  # sends the audio part to ffplayout, returns the messages to show
    url = f"{readaddress()}/api/playout/config/{readid()}/audio"
    if restart:
        url += "?restart_if_running=true"
    try:
        response = requests.patch(url, headers=ffheaders(), json=payload, timeout=15)
    except Exception as e:
        return [{"type": "error", "text": f"Audio not saved, ffplayout did not answer : {e}"}]

    if response.status_code != 200:
        console_log("ERROR", f"Audio settings refused ({response.status_code}) : {response.text}")
        return [{"type": "error", "text": f"Audio not saved, refused by ffplayout ({response.status_code})"}]

    if response.json().get("requires_restart"):
        return [{"type": "warning", "text": "Audio saved, a restart of the playout is needed for it to apply"}]
    return [{"type": "success", "text": "Audio saved"}]


def audio_register(app):  # the audio card of the settings page reads the state through this global
    app.jinja_env.globals["audio_state"] = audio_state