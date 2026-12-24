# reads and shows the settings an addon declares in its manifest, the same way for every addon

import re


def parse_number(text):  # the typed number, None when it is empty or not a number
    text = (text or "").strip()
    if text == "":
        return None
    try:
        return float(text)
    except ValueError:
        return None


def read_fields(
    fields, rules, form, prefix="engine_"
):  # (values, errors) for the fields of a manifest
    values, errors = {}, []
    for field in fields:
        key, label, kind = field["key"], field["label"], field["kind"]
        raw = form.get(f"{prefix}{key}", "")
        if kind == "text":
            value = raw.strip()
            if field.get("required") and value == "":
                errors.append(f"Engine {label.lower()} can't be empty")
            values[key] = value
        elif kind == "bool":
            values[key] = form.get(f"{prefix}{key}") == "on"
        elif kind == "select":
            options = field["options"]
            if raw not in options:
                errors.append(f"{label} is not one of the choices")
            values[key] = raw if raw in options else options[0]
        elif kind == "time":
            if raw and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?", raw):
                errors.append(f"{label} must be a time")
            values[key] = raw
        elif kind == "color":
            valid = re.fullmatch(r"#[0-9a-fA-F]{6}", raw)
            if not valid:
                errors.append(f"{label} must be a color")
            values[key] = raw if valid else field.get("default", "#000000")
        elif kind == "list":
            values[key] = [item.strip() for item in raw.split(",") if item.strip()]
        elif (
            kind == "rows"
        ):  # a table the person fills line by line, the lines can be added and removed
            values[key], row_errors = read_rows(field, form, prefix)
            errors.extend(row_errors)
        elif kind == "lines":
            values[key] = [line.strip() for line in raw.splitlines() if line.strip()]
        else:
            number = parse_number(raw)
            if number is None:
                errors.append(f"{label} must be a number")
                values[key] = None
                continue
            if kind == "integer":
                number = int(number)
            if "min" in field and number < field["min"]:
                errors.append(f"{label} can't be below {field['min']}")
            values[key] = number
    for rule in rules:
        first, second = values.get(rule["first"]), values.get(rule["second"])
        if first is not None and second is not None and first < second:
            errors.append(rule["message"])
    return values, errors


def read_rows(
    field, form, prefix
):  # ([{column: text}], errors) of a rows field, a line left empty is dropped
    base = f"{prefix}{field['key']}"
    numbers = sorted(
        {
            int(match.group(1))
            for name in form
            for match in [re.match(rf"{re.escape(base)}__(\d+)__", name)]
            if match
        }
    )
    typed = [
        column
        for column in field["columns"]
        if column.get("type", "select" if column.get("options") else "text") == "text"
    ]
    rows, errors = [], []
    for number in numbers:
        row = {
            column["key"]: form.get(f"{base}__{number}__{column['key']}", "").strip()
            for column in field["columns"]
        }
        if not any(row[column["key"]] for column in typed):
            continue
        rows.append(row)
        for column in typed:
            if not row[column["key"]]:
                errors.append(
                    f"{field['label']} line {len(rows)} : {column['label'].lower()} is empty"
                )
    return rows, errors


def rows_view(
    field, current
):  # the lines as dicts, a line kept as "a | b | c" text by an older version is converted
    columns, rows = field["columns"], []
    for item in current or []:
        if isinstance(item, dict):
            rows.append(item)
            continue
        parts = [part.strip() for part in str(item).split("|")]
        row = {
            column["key"]: (
                column.get("options", [""])[0] if column.get("options") else ""
            )
            for column in columns
        }
        if len(parts) == len(columns):
            row.update({column["key"]: part for column, part in zip(columns, parts)})
        elif any(column["key"] == "url" for column in columns):
            row["url"] = parts[-1]
        rows.append(row)
    return rows


def to_view(
    fields, values
):  # the fields as the template shows them, with their current values as text
    view = []
    for field in fields:
        current = values.get(field["key"], field.get("default"))
        if field["kind"] == "rows":
            view.append(
                {
                    "key": field["key"],
                    "label": field["label"],
                    "kind": "rows",
                    "columns": field["columns"],
                    "rows": rows_view(field, current),
                    "help": field.get("help", ""),
                    "value": "",
                }
            )
            continue
        if isinstance(current, list):
            current = (
                "\n".join(current) if field["kind"] == "lines" else ", ".join(current)
            )
        view.append(
            {
                "key": field["key"],
                "label": field["label"],
                "kind": field["kind"],
                "value": "" if current is None else current,
                "min": field.get("min"),
                "step": field.get("step", 1 if field["kind"] == "integer" else 0.5),
                "options": field.get("options", []),
                "placeholder": field.get("placeholder", ""),
                "help": field.get("help", ""),
            }
        )
    return view