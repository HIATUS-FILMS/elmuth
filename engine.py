# This is the engine that magically turns templates into playlists

# The engine never talks to flask or to ffplayout : it receives a template, a date and the medias, and returns the playlist items
# Media conventions (see the wiki) :
# type Filler = fillers, families listed in "stretch_families" (Still by default) are short clips that can be stretched
# type Jingle = jingles, the families Intro and Outro are chosen in the block settings
# any other type = programs
# Every duration is calculated in integer milliseconds, so a block always ends exactly on its time_end

import datetime
import random
import re
import sqlite3

from bcolors import console_log

DAY_MS = 86400000  # milliseconds in a day
DAY_CODES = [
    "Mo",
    "Tu",
    "We",
    "Th",
    "Fr",
    "Sa",
    "Su",
]  # same codes as the preferred days of the templates

STILL_IMAGE_EXTENSIONS = (".png",)
STILL_DEFAULT_DURATION_MS = 500  # 500ms base duration for still images, stretched via "out"

default_config = {
    "filler_type": "Filler",
    "jingle_type": "Jingle",
    "stretch_families": ["Still"],
    "recent_days": 15,  # a media aired during the last X days is recent
    "gap_min": 4.0,  # shortest filler gap between two programs
    "gap_target": 30.0,  # wanted filler gap between two programs
    "gap_max": 180.0,  # above this, a warning is raised
    "hold": 3.0,  # fixed logo at the start and at the end of a gap
    "body_max": 120.0,  # longest chain of moving fillers inside a gap
    "min_cut": 60.0,  # a program is never hard cut below this length
    "min_tail": 1.0,  # avoids ending a gap with a tiny truncated filler
    "tries": 60,  # random orders tested in shuffle mode
    "storage_root": "/var/lib/ffplayout/tv-media",
    "engine_mode": "lite",  # lite keeps the current behaviour, advanced enables the new options
}

ENGINE_MODES = ("lite", "advanced")


def resolve_engine_mode(global_mode, template, block=None):  # (mode, where it comes from, warning or None)
    global_effective = global_mode if global_mode in ENGINE_MODES else "lite"
    template_mode = template.get("engine_mode") if template else None
    template_effective = template_mode if template_mode in ENGINE_MODES else global_effective
    template_source = "template" if template_mode in ENGINE_MODES else "global"

    block_mode = block.get("engine_mode") if block else None
    if block_mode not in ENGINE_MODES:
        return template_effective, template_source, None
    if block_mode == "advanced" and template_effective == "lite":
        return "lite", "template", "advanced block in a lite template is ignored"
    return block_mode, "block", None


default_options = {
    "force": False,  # ignores the preferred days and the first / last aired of the template
    "no_repeat_day": True,  # a program is only aired once a day
    "fill_gaps": True,  # fills the time between two blocks with fillers
    "seed": None,  # same seed = same playlist
}


def engine_warn(state, block_label, message):  # saves a warning for the playlist and prints it
    if block_label:
        message = f"[{block_label}] {message}"
    state["warnings"].append(message)
    console_log("WARN", message)


def time_to_ms(time_text):  # converts HH:MM:SS (or HH:MM) to milliseconds
    time_parts = [int(part) for part in str(time_text).split(":")]
    while len(time_parts) < 3:
        time_parts.append(0)
    hours, minutes, seconds = time_parts[:3]
    return ((hours * 60 + minutes) * 60 + seconds) * 1000


def ms_to_time(milliseconds):  # converts milliseconds to HH:MM:SS
    total_seconds = int(round(milliseconds / 1000))
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    seconds = total_seconds % 60
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def ms_to_seconds(milliseconds):  # ffplayout wants seconds
    return round(milliseconds / 1000, 3)


def length_to_ms(length_text):  # converts the MM:SS or HH:MM:SS length of the database to milliseconds
    seconds = 0
    for part in str(length_text).split(":"):
        seconds = seconds * 60 + int(part)
    return seconds * 1000


def natural_sort_key(text):  # sorts episode2 before episode10
    return [
        int(part) if part.isdigit() else part.lower()
        for part in re.split(r"(\d+)", text or "")
    ]


def load_medias(db_path="databases/medias.db"):  # reads the media table
    medias = []
    try:
        with sqlite3.connect(db_path) as connect:
            connect.row_factory = sqlite3.Row
            table_columns = {
                column["name"] for column in connect.execute("PRAGMA table_info(media)")
            }

            has_present = "present" in table_columns
            has_duration = "duration" in table_columns
            has_ad = "ad" in table_columns
            has_episode = "episode" in table_columns
            has_lastaired = "lastaired" in table_columns

            for row in connect.execute("SELECT * FROM media"):
                if has_present and row["present"] == 0:
                    continue

                duration_ms = 0
                approximate = False
                if has_duration and row["duration"]:
                    duration_ms = int(round(float(row["duration"]) * 1000))
                elif row["length"]:
                    try:
                        duration_ms = length_to_ms(row["length"])
                        approximate = True
                    except ValueError:
                        duration_ms = 0

                filename = row["filename"]
                if duration_ms <= 0 and str(filename).lower().endswith(
                    STILL_IMAGE_EXTENSIONS
                ):
                    duration_ms = STILL_DEFAULT_DURATION_MS
                    approximate = False

                medias.append(
                    {
                        "id": row["id"],
                        "filename": filename,
                        "filepath": row["filepath"] or "",
                        "type": row["type"] or "",
                        "fam": row["fam"] or "",
                        "ad": bool(row["ad"]) if has_ad else False,
                        "season": row["season"] or "",
                        "episode": (row["episode"] or "") if has_episode else "",
                        "lastaired": (row["lastaired"] if has_lastaired else "") or "",
                        "duration_ms": duration_ms,
                        "approximate": approximate,
                    }
                )
    except Exception as e:
        console_log("ERROR", f"Error reading the media database : {e}")
    return medias


def days_since_aired(media, selected_day):
    lastaired = media.get("lastaired")
    if not lastaired:
        return None
    try:
        aired_day = datetime.date.fromisoformat(str(lastaired)[:10])
    except ValueError:
        return None
    days_since = (selected_day - aired_day).days
    return days_since if days_since > 0 else None


def is_recent(media, selected_day, recent_days):  # true if aired during the days BEFORE selected_day
    days_since = days_since_aired(media, selected_day)
    return days_since is not None and days_since <= recent_days


def template_not_applicable(template, selected_day):  # returns why the template can't be used this day, or None
    preferred_days = template.get("preferred_days") or []
    day_code = DAY_CODES[selected_day.weekday()]
    if preferred_days and day_code not in preferred_days:
        return f"template is meant for {', '.join(preferred_days)}, not {day_code}"

    valid_from = template.get("valid_from")
    if valid_from and valid_from != "N/A":
        try:
            if selected_day < datetime.date.fromisoformat(valid_from):
                return f"template is valid from {valid_from}"
        except ValueError:
            pass

    valid_until = template.get("valid_until")
    if valid_until and valid_until != "N/A":
        try:
            if selected_day > datetime.date.fromisoformat(valid_until):
                return f"template is valid until {valid_until}"
        except ValueError:
            pass
    return None


def is_advertisement(media, jingle_type="Jingle"):
    return bool(media.get("ad")) or str(media.get("type", "")).lower() == jingle_type.lower()


def add_playlist_item(state, media, out_ms):  # adds a media to the playlist
    folder = media["filepath"]
    storage_root = state["settings"]["storage_root"]
    full_path = (
        f"{storage_root}/{folder}/{media['filename']}"
        if folder
        else f"{storage_root}/{media['filename']}"
    )

    item = {
        "source": full_path,
        "title": media["filename"],
        "in": 0,
        "out": ms_to_seconds(out_ms),
        "duration": ms_to_seconds(media["duration_ms"]),
    }
    if is_advertisement(media, state["settings"]["jingle_type"]):
        item["ad"] = True
    state["items"].append(item)
    state["clock"] += out_ms
    if media["approximate"]:
        state["approximate_filenames"].add(media["filename"])


def filler_chain(state, total_ms, exact, pool=None):  # random chain of fillers
    settings = state["settings"]
    fillers_pool = pool if pool is not None else state["moving_fillers"]
    if not fillers_pool:
        return [], total_ms

    min_tail = settings["min_tail"]
    rng = state["random_generator"]
    chain = []
    time_left = total_ms
    previous_filler = None

    while time_left > 0:
        if exact:
            fitting_fillers = [
                filler
                for filler in fillers_pool
                if filler["duration_ms"] == time_left
                or filler["duration_ms"] <= time_left - min_tail
            ]
        else:
            fitting_fillers = [
                filler for filler in fillers_pool if filler["duration_ms"] <= time_left
            ]

        if fitting_fillers:
            different_fillers = [
                filler for filler in fitting_fillers if filler is not previous_filler
            ]
            filler = rng.choice(different_fillers or fitting_fillers)
            chain.append({"media": filler, "out_ms": filler["duration_ms"]})
            time_left -= filler["duration_ms"]
            previous_filler = filler
        elif exact:
            different_fillers = [
                filler for filler in fillers_pool if filler is not previous_filler
            ]
            filler = rng.choice(different_fillers or fillers_pool)
            out_ms = min(filler["duration_ms"], time_left)
            chain.append({"media": filler, "out_ms": out_ms})
            time_left -= out_ms
            previous_filler = filler
        else:
            break
    return chain, time_left


def filler_sequence(state, gap_ms):  # fillers adding up to gap_ms, or None
    settings = state["settings"]
    moving_pool = state["moving_fillers"] + state["jingles"]
    max_still_ms = min(settings["hold"], 3000)
    rng = state["random_generator"]

    if moving_pool:
        min_moving = min(filler["duration_ms"] for filler in moving_pool)
        still_filler = rng.choice(state["still_fillers"]) if state["still_fillers"] else None

        if still_filler is not None and gap_ms <= max_still_ms and gap_ms < min_moving:
            return [{"media": still_filler, "out_ms": gap_ms}]

        if gap_ms >= min_moving:
            lead_still_ms = (
                min(max_still_ms, max(0, (gap_ms - min_moving) // 4))
                if still_filler and gap_ms > min_moving + max_still_ms
                else 0
            )
            body_budget = min(gap_ms - lead_still_ms, settings["body_max"])
            chain, _ = filler_chain(state, body_budget, True, pool=moving_pool)
            chain_total = sum(filler["out_ms"] for filler in chain)
            leftover = gap_ms - lead_still_ms - chain_total

            seq = []
            if lead_still_ms > 0:
                seq.append({"media": still_filler, "out_ms": lead_still_ms})
            seq.extend(chain)

            while leftover > 0:
                if leftover >= min_moving:
                    extra_chain, _ = filler_chain(
                        state, min(leftover, settings["body_max"]), True, pool=moving_pool
                    )
                    extra_total = sum(filler["out_ms"] for filler in extra_chain)
                    if extra_total > 0:
                        seq.extend(extra_chain)
                        leftover -= extra_total
                        continue
                if still_filler is not None and leftover <= max_still_ms:
                    seq.append({"media": still_filler, "out_ms": leftover})
                    leftover = 0
                elif still_filler is not None:
                    take_still = min(max_still_ms, leftover)
                    seq.append({"media": still_filler, "out_ms": take_still})
                    leftover -= take_still
                else:
                    extra_chain, _ = filler_chain(state, leftover, True, pool=moving_pool)
                    seq.extend(extra_chain)
                    leftover = 0
            return seq

        chain, _ = filler_chain(state, gap_ms, True, pool=moving_pool)
        return chain

    if state["still_fillers"]:
        still_filler = rng.choice(state["still_fillers"])
        return [
            {
                "media": still_filler,
                "out_ms": min(gap_ms, max_still_ms) if gap_ms > max_still_ms else gap_ms,
            }
        ]
    return None


def fill_gap(state, gap_ms, block_label):  # fills a gap with fillers
    if gap_ms <= 0:
        return True

    sequence = filler_sequence(state, gap_ms)
    if sequence is None:
        if not state["no_filler_warned"]:
            engine_warn(
                state,
                block_label,
                "no filler available (type Filler), time cannot be filled",
            )
            state["no_filler_warned"] = True
        return False

    for sequence_item in sequence:
        add_playlist_item(state, sequence_item["media"], sequence_item["out_ms"])
    return True


def block_criteria(block):  # returns the column and the value used by the block
    block_family = block.get("family", "N/A")
    block_type = block.get("type", "N/A")
    if block_family and block_family != "N/A":
        return "fam", block_family
    if block_type and block_type != "N/A":
        return "type", block_type
    return None, None


def order_candidates(state, candidate_programs, playback_mode):  # returns the orders to test
    if not candidate_programs:
        return [[]]
    if playback_mode == "strict":
        ordered = sorted(
            candidate_programs,
            key=lambda program: (
                natural_sort_key(program["season"]),
                natural_sort_key(program.get("episode", "")),
                natural_sort_key(program["filename"]),
            ),
        )
        if state.get("continue_series"):
            aired = [index for index, program in enumerate(ordered) if program.get("lastaired")]
            if aired:
                last_index = max(aired, key=lambda index: (ordered[index]["lastaired"], index))
                ordered = ordered[last_index + 1 :] + ordered[: last_index + 1]
        return [ordered]
    if playback_mode == "recent":
        return [sorted(candidate_programs, key=lambda program: -program["id"])]

    tries = max(1, int(state["settings"]["tries"]))
    if len(candidate_programs) == 1:
        return [list(candidate_programs) for _ in range(tries)]

    rng = state["random_generator"]
    orders = []
    for _ in range(tries):
        shuffled_programs = list(candidate_programs)
        rng.shuffle(shuffled_programs)
        orders.append(shuffled_programs)
    return orders


def fit_programs(
    state, ordered_programs, available_ms, strict_order, hard_cut, allow_repeat=False, overrun_ms=0
):  # chooses the programs of a block for one order
    settings = state["settings"]
    gap_min = settings["gap_min"]
    gap_target = settings["gap_target"]
    min_cut = settings["min_cut"]

    programs_chosen = []
    chosen_total = 0
    programs_left = []

    while ordered_programs:
        added_in_pass = False
        programs_left = []
        last_filename = programs_chosen[-1]["media"]["filename"] if programs_chosen else None
        can_skip_same = len(ordered_programs) > 1 and not overrun_ms

        for program_index, program in enumerate(ordered_programs):
            filename = program["filename"]
            if can_skip_same and last_filename == filename:
                programs_left.append(program)
                continue
            duration_ms = program["duration_ms"]
            if chosen_total + duration_ms + (len(programs_chosen) + 1) * gap_min <= available_ms:
                programs_chosen.append({"media": program, "out_ms": duration_ms})
                chosen_total += duration_ms
                last_filename = filename
                added_in_pass = True
            else:
                programs_left.append(program)
                if strict_order:
                    programs_left.extend(ordered_programs[program_index + 1 :])
                    break
        if not allow_repeat or not added_in_pass:
            break

    overrun_media = None
    if overrun_ms > 0 and programs_left:
        remaining_ms = available_ms - chosen_total
        next_program = programs_left[0]
        next_duration = next_program["duration_ms"]
        if 0 < remaining_ms < next_duration and next_duration - remaining_ms <= overrun_ms:
            overrun_media = next_program
            programs_chosen.append({"media": next_program, "out_ms": next_duration})
            chosen_total += next_duration

    cut_media = None
    if hard_cut and programs_left and not overrun_media:
        gap_slots = len(programs_chosen) + 1
        cut_length = available_ms - chosen_total - gap_slots * gap_target
        current_gap = (available_ms - chosen_total) / max(len(programs_chosen), 1)
        if cut_length >= min_cut and current_gap > gap_target:
            cut_media = programs_left[0]
            cut_length = min(cut_length, cut_media["duration_ms"])
            programs_chosen.append({"media": cut_media, "out_ms": cut_length})
            chosen_total += cut_length

    gap_total = available_ms - chosen_total
    gap_each = gap_total / len(programs_chosen) if programs_chosen else available_ms
    score = int(abs(gap_each - gap_target) + (10000 if cut_media else 0))

    return {
        "programs_chosen": programs_chosen,
        "cut_media": cut_media,
        "gap_total": gap_total,
        "programs_left": len(programs_left),
        "score": score,
    }


def find_block_media(state, media_name, media_kind, block_label):
    if not media_name:
        return None
    media = state["medias_by_name"].get(media_name)
    if media is None:
        engine_warn(
            state, block_label, f"{media_kind} media '{media_name}' not found, ignored"
        )
    return media


def bridge_to_block(state, gap_ms, block_label):
    gap_start = state["clock"]
    if state["options"]["fill_gaps"] and fill_gap(state, gap_ms, block_label):
        if gap_ms > 60000:
            engine_warn(
                state,
                block_label,
                f"nothing scheduled from {ms_to_time(gap_start)} to {ms_to_time(gap_start + gap_ms)}, filled with fillers",
            )
    else:
        engine_warn(
            state,
            block_label,
            f"nothing scheduled from {ms_to_time(gap_start)} to {ms_to_time(gap_start + gap_ms)} and not filled, the block starts earlier",
        )


def block_bounds(state, block):  # start, end and label of a block, None when the block is ignored
    try:
        block_start = time_to_ms(block["time_start"])
        block_end = time_to_ms(block["time_end"])
    except (KeyError, ValueError):
        engine_warn(state, None, "block with an invalid time_start / time_end ignored")
        return None
    if block_end == 0 and block_start > 0:
        block_end = DAY_MS
    block_label = f"{ms_to_time(block_start)}-{ms_to_time(block_end)}"
    if block_end <= block_start:
        engine_warn(state, block_label, "end is not after start, block ignored")
        return None
    return block_start, block_end, block_label


def criteria_name(criteria_column):  # the word used in the messages
    return "family" if criteria_column == "fam" else "type"


def align_clock(state, block_start, block_label):  # fills the gap before the block, or warns when the previous block overran
    if state["clock"] < block_start:
        bridge_to_block(state, block_start - state["clock"], block_label)
    elif state["clock"] > block_start:
        engine_warn(
            state,
            block_label,
            f"block starts at {ms_to_time(state['clock'])} instead of {ms_to_time(block_start)} (previous block too long)",
        )


def block_modes(state, block_options):  # what the options of a block ask for, the advanced ones only in advanced blocks
    exclude_recent = block_options.get("recent_policy", "exclude_recent") == "exclude_recent"
    fill_with_repeats = bool(state.get("advanced_block")) and bool(block_options.get("repeat_when_exhausted"))
    return {
        "playback_mode": block_options.get("playback_mode", "shuffle"),
        "hard_cut": block_options.get("transition_mode", "hard") == "hard",
        "exclude_recent": exclude_recent,
        "allow_repeat": (not exclude_recent) or fill_with_repeats,
        "fill_with_repeats": fill_with_repeats,
        "overrun_ms": int(block_options.get("overrun_seconds", 300)) * 1000 if fill_with_repeats else 0,
        "continue_series": bool(state.get("advanced_block")) and bool(block_options.get("continue_series")),
    }


def block_pool(state, criteria_column, criteria_value, block_label):  # the programs of the family or type, warns when there are none
    criteria_key = criteria_value.lower()
    by_criteria = state["programs_by_fam"] if criteria_column == "fam" else state["programs_by_type"]
    base_candidates = by_criteria.get(criteria_key, [])
    if not base_candidates:
        other_map = state["programs_by_type"] if criteria_column == "fam" else state["programs_by_fam"]
        other_column = "type" if criteria_column == "fam" else "fam"
        found_elsewhere = len(other_map.get(criteria_key, ()))
        hint = (
            f" ({found_elsewhere} found with {other_column} = {criteria_value}, wrong criteria ?)"
            if found_elsewhere
            else ""
        )
        engine_warn(
            state,
            block_label,
            f"no program found for {criteria_name(criteria_column)} = {criteria_value}{hint}",
        )
    return base_candidates


def select_candidates(state, base_candidates, modes, block_options, block_label):  # removes what must not play, returns the programs left
    settings = state["settings"]
    candidate_programs = list(base_candidates)
    programs_found = len(candidate_programs)

    if state["options"]["no_repeat_day"] and not modes["allow_repeat"]:
        used_filenames = state["used_filenames"]
        candidate_programs = [
            program for program in candidate_programs if program["filename"] not in used_filenames
        ]
    aired_today = programs_found - len(candidate_programs)

    recent_days = int(settings["recent_days"])
    days_map = state["days_since_aired"]
    recent_count = 0
    if modes["exclude_recent"]:
        not_recent_programs = []
        for program in candidate_programs:
            days_since = days_map.get(program["filename"])
            if days_since is not None and days_since <= recent_days:
                recent_count += 1
            else:
                not_recent_programs.append(program)
        candidate_programs = not_recent_programs
        if (
            not candidate_programs
            and programs_found
            and state.get("advanced_block")
            and block_options.get("repeat_when_exhausted")
        ):
            candidate_programs = list(base_candidates)
            engine_warn(state, block_label, "all programs aired recently, one repeated at random")

    anti_repeat_days = (
        int(block_options.get("anti_repeat_days", 0) or 0) if state.get("advanced_block") else 0
    )
    if anti_repeat_days > 0:
        before_anti_repeat = len(candidate_programs)
        candidate_programs = [
            program
            for program in candidate_programs
            if not (
                days_map.get(program["filename"]) is not None
                and days_map[program["filename"]] <= anti_repeat_days
            )
        ]
        excluded = before_anti_repeat - len(candidate_programs)
        if excluded:
            engine_warn(
                state,
                block_label,
                f"{excluded} programs excluded, aired during the last {anti_repeat_days} days",
            )

    if programs_found and (aired_today or recent_count):
        engine_warn(
            state,
            block_label,
            f"{programs_found} programs found, {aired_today} already aired today, {recent_count} aired during the last {recent_days} days, {len(candidate_programs)} left",
        )
    return candidate_programs


def block_media(state, block, block_window, block_label):  # intro and outro of the block, dropped when they do not fit
    intro_media = find_block_media(state, block.get("intro_media"), "intro", block_label)
    outro_media = find_block_media(state, block.get("outro_media"), "outro", block_label)
    reserved_ms = sum(media["duration_ms"] for media in (intro_media, outro_media) if media)
    if reserved_ms >= block_window:
        engine_warn(state, block_label, "intro and outro are longer than the block, ignored")
        intro_media = None
        outro_media = None
        reserved_ms = 0
    return intro_media, outro_media, block_window - reserved_ms


def choose_plan(state, candidate_programs, available_ms, modes):  # the best plan among all the tested orders
    state["continue_series"] = modes["continue_series"]
    best_plan = None
    for ordered_programs in order_candidates(state, candidate_programs, modes["playback_mode"]):
        plan = fit_programs(
            state,
            ordered_programs,
            available_ms,
            modes["playback_mode"] == "strict",
            modes["hard_cut"],
            modes["allow_repeat"],
            modes["overrun_ms"],
        )
        if best_plan is None or plan["score"] < best_plan["score"]:
            best_plan = plan
    return best_plan


def write_plan(state, best_plan, candidate_programs, available_ms, modes, block_label):  # writes the chosen programs and the fillers between them
    settings = state["settings"]
    programs_chosen = best_plan["programs_chosen"]
    if not programs_chosen:
        if candidate_programs:
            engine_warn(
                state,
                block_label,
                "no program fits in this block (try hard cut), filled with fillers",
            )
        fill_gap(state, available_ms, block_label)
        return

    gap_each = best_plan["gap_total"] // len(programs_chosen)
    gap_remainder = best_plan["gap_total"] - gap_each * len(programs_chosen)
    use_bumper = (
        bool(state.get("advanced_block"))
        and bool(modes.get("bumper"))
        and bool(state.get("jingles"))
    )
    rng = state["random_generator"]
    for program_index, program_chosen in enumerate(programs_chosen):
        add_playlist_item(state, program_chosen["media"], program_chosen["out_ms"])
        state["used_filenames"].add(program_chosen["media"]["filename"])
        if program_index == len(programs_chosen) - 1:
            fill_gap(state, gap_each + gap_remainder, block_label)
        elif use_bumper and gap_each > state["jingles"][0]["duration_ms"]:
            bumper = rng.choice(state["jingles"])
            fill_gap(state, gap_each - bumper["duration_ms"], block_label)
            add_playlist_item(state, bumper, bumper["duration_ms"])
        else:
            fill_gap(state, gap_each, block_label)

    if best_plan["gap_total"] / len(programs_chosen) > settings["gap_max"]:
        reason = (
            "programs too long to fit"
            if best_plan["programs_left"]
            else "not enough programs"
        )
        engine_warn(
            state,
            block_label,
            f"{reason}, {int(best_plan['gap_total'] / len(programs_chosen) / 1000)}s of filler between the programs",
        )


def record_block(state, block_label, criteria, modes, best_plan, block_started_at, block_drift):  # one line of the report
    state["report"].append(
        {
            "block": block_label,
            "criteria": criteria,
            "mode": modes["playback_mode"],
            "transition": "hard" if modes["hard_cut"] else "smooth",
            "programs": [
                program_chosen["media"]["filename"]
                for program_chosen in best_plan["programs_chosen"]
            ],
            "cut": (
                best_plan["cut_media"]["filename"] if best_plan["cut_media"] else None
            ),
            "filler_seconds": ms_to_seconds(best_plan["gap_total"]),
            "drift_ms": block_drift,
            "started_at": ms_to_time(block_started_at),
        }
    )


def run_block(state, block):  # generates one block of the template
    bounds = block_bounds(state, block)
    if bounds is None:
        return
    block_start, block_end, block_label = bounds

    criteria_column, criteria_value = block_criteria(block)
    if criteria_column is None:
        engine_warn(state, block_label, "no family or type set, block ignored")
        return

    align_clock(state, block_start, block_label)
    if state["clock"] >= block_end:
        engine_warn(state, block_label, "no time left for this block, ignored")
        return
    block_window = block_end - state["clock"]

    block_options = block.get("options", {})
    modes = block_modes(state, block_options)
    base_candidates = block_pool(state, criteria_column, criteria_value, block_label)
    candidate_programs = select_candidates(state, base_candidates, modes, block_options, block_label)
    intro_media, outro_media, available_ms = block_media(state, block, block_window, block_label)

    best_plan = choose_plan(state, candidate_programs, available_ms, modes)

    block_started_at = state["clock"]
    if intro_media:
        add_playlist_item(state, intro_media, intro_media["duration_ms"])
    write_plan(state, best_plan, candidate_programs, available_ms, dict(modes, bumper=block_options.get("bumper")), block_label)
    if outro_media:
        add_playlist_item(state, outro_media, outro_media["duration_ms"])

    block_drift = block_end - state["clock"]
    if block_drift != 0:
        engine_warn(
            state,
            block_label,
            f"block ends at {ms_to_time(state['clock'])} instead of {ms_to_time(block_end)}",
        )
    criteria = f"{criteria_name(criteria_column)} = {criteria_value}"
    record_block(state, block_label, criteria, modes, best_plan, block_started_at, block_drift)


def generate_playlist(template, selected_date, medias, config=None, options=None):  #
    engine_config = {**default_config, **(config or {})}
    engine_options = {**default_options, **(options or {})}

    try:
        selected_day = (
            selected_date
            if isinstance(selected_date, datetime.date)
            else datetime.date.fromisoformat(selected_date)
        )
    except ValueError:
        console_log("ERROR", f"Invalid date for the generation : {selected_date}"
        )
        return {
            "items": [],
            "warnings": [f"invalid date : {selected_date}"],
            "report": [],
        }

    console_log("INFO", f"Generating the playlist of {selected_day.isoformat()} from the template {template.get('name', '')}",
    )

    if not engine_options["force"]:
        not_applicable_reason = template_not_applicable(template, selected_day)
        if not_applicable_reason:
            console_log("WARN", f"{not_applicable_reason}, nothing generated"
            )
            return {
                "items": [],
                "warnings": [
                    f"{not_applicable_reason}, nothing generated (use force to ignore this)"
                ],
                "report": [],
            }

    settings = dict(engine_config)
    for setting_name in [
        "gap_min",
        "gap_target",
        "gap_max",
        "hold",
        "body_max",
        "min_cut",
        "min_tail",
    ]:
        settings[setting_name] = int(round(float(engine_config[setting_name]) * 1000))

    seed = engine_options["seed"]
    if seed is None:
        seed = f"{selected_day.isoformat()}|{template.get('name', '')}"

    state = {
        "settings": settings,
        "options": engine_options,
        "selected_day": selected_day,
        "random_generator": random.Random(seed),
        "items": [],
        "warnings": [],
        "report": [],
        "clock": 0,
        "used_filenames": set(),
        "approximate_filenames": set(),
        "no_filler_warned": False,
    }

    usable_medias = []
    skipped_count = 0
    for media in medias:
        if media["duration_ms"] > 0:
            usable_medias.append(media)
        elif str(media["filename"]).lower().endswith(STILL_IMAGE_EXTENSIONS):
            media_copy = dict(media)
            media_copy["duration_ms"] = STILL_DEFAULT_DURATION_MS
            usable_medias.append(media_copy)
        else:
            skipped_count += 1

    if skipped_count > 0:
        engine_warn(
            state,
            None,
            f"{skipped_count} media skipped (no duration, rescan the library)",
        )

    filler_type = settings["filler_type"].lower()
    jingle_type = settings["jingle_type"].lower()
    stretch_families = {family.lower() for family in settings["stretch_families"]}
    excluded_types = {filler_type, jingle_type}

    medias_by_name = {}
    programs = []
    programs_by_fam = {}
    programs_by_type = {}
    still_fillers = []
    moving_fillers = []
    jingles = []
    days_since_map = {}

    for media in usable_medias:
        filename = media["filename"]
        medias_by_name[filename] = media
        days_since_map[filename] = days_since_aired(media, selected_day)

        m_type_low = media["type"].lower()
        m_fam_low = media["fam"].lower()

        if m_type_low == filler_type:
            if m_fam_low in stretch_families:
                still_fillers.append(media)
            else:
                moving_fillers.append(media)
        elif m_type_low == jingle_type:
            jingles.append(media)

        if m_type_low not in excluded_types:
            programs.append(media)
            programs_by_fam.setdefault(m_fam_low, []).append(media)
            programs_by_type.setdefault(m_type_low, []).append(media)

    state["medias_by_name"] = medias_by_name
    state["programs"] = programs
    state["programs_by_fam"] = programs_by_fam
    state["programs_by_type"] = programs_by_type
    state["still_fillers"] = still_fillers
    state["moving_fillers"] = moving_fillers
    state["jingles"] = jingles
    state["days_since_aired"] = days_since_map

    template_blocks = template.get("blocks", [])
    if not template_blocks:
        engine_warn(state, None, "the template has no block")
    for block in sorted(template_blocks, key=lambda block: block.get("time_start", "")):
        mode, _, mode_warning = resolve_engine_mode(
            engine_config.get("engine_mode"), template, block
        )
        state["advanced_block"] = mode == "advanced"
        if mode_warning:
            engine_warn(state, block.get("time_start", ""), mode_warning)
        run_block(state, block)

    if state["items"] and state["clock"] < DAY_MS:
        engine_warn(
            state,
            None,
            f"playlist ends at {ms_to_time(state['clock'])}, nothing scheduled until 24:00:00",
        )
    elif state["clock"] > DAY_MS:
        engine_warn(
            state,
            None,
            f"playlist is {ms_to_time(state['clock'] - DAY_MS)} longer than a day",
        )
    if state["approximate_filenames"]:
        engine_warn(
            state,
            None,
            f"{len(state['approximate_filenames'])} media have durations rounded to the second, rescan the library for exact timing",
        )

    console_log("INFO", f"The playlist was generated : {len(state['items'])} items, {len(state['warnings'])} warnings",
    )
    return {
        "items": state["items"],
        "warnings": state["warnings"],
        "report": state["report"],
    }


if __name__ == "__main__":
    import json
    import sys

    if len(sys.argv) < 3:
        sys.exit("usage : python engine.py template_key YYYY-MM-DD [--force]")

    with open("programs/templates.json", "r", encoding="utf-8") as templates_load:
        templates_loaded = json.load(templates_load)

    playlist = generate_playlist(
        templates_loaded[sys.argv[1]],
        sys.argv[2],
        load_medias(),
        {},
        {"force": "--force" in sys.argv},
    )

    playlist_clock = 0.0
    for item in playlist["items"]:
        print(
            f"{ms_to_time(int(playlist_clock * 1000))}  {item['out'] - item['in']:>9.3f}s  {item['title']}"
        )
        playlist_clock += item["out"] - item["in"]