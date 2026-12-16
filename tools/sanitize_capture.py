"""Build a shareable diagnostic summary from VIEW JSON frames. Standard library only."""
import argparse
import json
from pathlib import Path


FUNCTIONS = {"attach", "session", "register", "sfdiscovery", "doaction",
             "keepalive", "changestatus", "retrievelangdictionary"}
TYPES = {"request", "response", "error", "event", "notification"}
COMMANDS = {"SFE_Cmd_Insert", "SFE_Cmd_MemResetAll", "SFE_Cmd_MuteAll",
            "SFE_Cmd_Inclusion", "SFE_Cmd_On", "SFE_Cmd_Dis", "SFE_Cmd_Par", "SFE_Cmd_Int"}
STATES = {"SFE_State_AlarmInfo", "SFE_State_AreaStatus", "SFE_State_ZoneAlarm",
          "SFE_State_Insert", "SFE_State_Excluded", "SFE_State_Opened",
          "SFE_State_Armed", "SFE_State_ExitTimeBuzzer", "SFE_State_AreaId"}


def known(value, choices):
    return value if isinstance(value, str) and value in choices else "other"


def shape(value):
    """Describe wire encoding without ever copying a command argument."""
    info = {"type": type(value).__name__}
    if isinstance(value, str):
        if not value:
            return {"type": "empty_string"}
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return info
        info["encoded"] = type(value).__name__
    if isinstance(value, list):
        info["items"] = sorted({type(item).__name__ for item in value})
    elif isinstance(value, dict):
        info["fields"] = {key: type(value[key]).__name__
                          for key in ("mode", "special", "forced", "inhibitZones", "areas", "zones")
                          if key in value}
    return info


def insert_options(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    if not isinstance(value, dict):
        return {}
    options = {key: value[key] for key in ("special", "forced", "inhibitZones")
               if type(value.get(key)) is bool}
    if value.get("mode") in ("Tot", "Dis", "ParA", "ParB", "ParC", "ParD"):
        options["mode"] = value["mode"]
    return options


def zone_event(entry, block, aliases):
    """Assign capture-local labels without exporting gateway IDs or free text."""
    target = entry.get("idsf", block.get("idsf"))
    event = {}
    if type(target) is int and target > 0:
        event["zone"] = aliases.setdefault(target, f"Z{len(aliases) + 1}")
    raw = entry.get("value")
    if type(raw) is bool:
        event["flag"] = raw
    elif isinstance(raw, str) and raw.lower() in ("true", "false"):
        event["flag"] = raw.lower() == "true"
    return event


def summarize(frame, insert_flags=False, aliases=None):
    if not isinstance(frame, dict) or "function" not in frame:
        return None
    fn = known(frame["function"], FUNCTIONS)
    result = {"function": fn, "type": known(frame.get("type"), TYPES)}
    error = frame.get("error")
    if type(error) is int and 0 <= error <= 35:
        result["error"] = error
    if fn not in ("doaction", "changestatus", "sfdiscovery"):
        return result
    elements = []
    events = []
    for key in ("args", "result"):
        blocks = frame.get(key)
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            if not isinstance(block, dict):
                continue
            entries = block.get("elements", [block])
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict) or "sfetype" not in entry:
                    continue
                name = known(entry["sfetype"], COMMANDS | STATES)
                item = {"sfetype": name}
                if aliases is not None and (
                    (fn == "doaction" and key == "args" and result["type"] == "request"
                     and name == "SFE_Cmd_Inclusion")
                    or (name in ("SFE_State_Opened", "SFE_State_Excluded", "SFE_State_Armed")
                        and ((fn == "changestatus" and key == "args")
                             or (fn == "sfdiscovery" and key == "result" and block.get("sstype") == "SS_Zone")))
                ):
                    events.append({"sfetype": name, **zone_event(entry, block, aliases)})
                if (insert_flags and fn == "doaction" and result["type"] == "request"
                        and key == "args" and name == "SFE_Cmd_Insert"):
                    item["insert_options"] = insert_options(entry.get("value"))
                if name != "other" and "value" in entry:
                    item["value_shape"] = shape(entry["value"])
                if name in COMMANDS and type(entry.get("enable")) is bool:
                    item["enable"] = entry["enable"]
                if item not in elements:
                    elements.append(item)
    if events:
        result["zone_events"] = events
    if elements:
        result["elements"] = elements
    return result


def sanitize(text, insert_flags=False, zone_events=False):
    """Accept JSON, arrays of frames or one JSON frame per line in a text export."""
    text = text.lstrip("\ufeff")
    frames = []
    skipped = 0
    try:
        doc = json.loads(text)
        records = doc if isinstance(doc, list) else [doc]
    except (ValueError, RecursionError):
        records = []
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except (ValueError, RecursionError):
                skipped += 1
    aliases = {} if zone_events else None
    for record in records:
        item = summarize(record, insert_flags, aliases)
        if item is None:
            skipped += 1
        else:
            frames.append(item)
    return {"frames": frames, "skipped": skipped}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zone-events", action="store_true",
                        help="Include pseudonymous zone events and boolean inclusion requests")
    parser.add_argument("--insert-flags", action="store_true",
                        help="Include known insertion modes and boolean flags in command requests")
    parser.add_argument("source", type=Path, help="JSON, JSONL or UTF-8 text export")
    parser.add_argument("-o", "--output", type=Path, help="New output file (never overwritten)")
    args = parser.parse_args()
    dest = args.output or args.source.with_suffix(".sanitized.json")
    try:
        raw = args.source.read_bytes()
        encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        report = sanitize(raw.decode(encoding), args.insert_flags, args.zone_events)
        if not report["frames"]:
            parser.error("No JSON frames found. Export the WebSocket messages as text.")
        with dest.open("x", encoding="utf-8") as output:
            json.dump(report, output, indent=2)
            output.write("\n")
    except FileExistsError:
        parser.error("Output already exists. Choose a new path with -o.")
    except (OSError, UnicodeError):
        parser.error("Cannot read input or write output. Check paths and text encoding.")
    print(f"Saved {len(report['frames'])} frames. Skipped {report['skipped']} records/lines.")


if __name__ == "__main__":
    main()
