"""Explain hand-written G-code, and find mistakes before it is sent."""

import re

WORD = re.compile(r"([A-Z])\s*(-?\d*\.?\d+)?", re.I)
COMMAND = re.compile(r"([GMT])\s*(\d+)", re.I)

HOTEND_LIMIT = 275      # (°C)
BED_LIMIT = 120
MAX_LINES = 2000

ABOUT = {
    "G0": "Move", "G1": "Move", "G2": "Arc, clockwise", "G3": "Arc, counter-clockwise",
    "G4": "Wait", "G20": "Use inches", "G21": "Use millimetres", "G26": "Print a mesh test",
    "G27": "Park the nozzle", "G28": "Home", "G29": "Measure the bed", "G30": "Probe one point",
    "G42": "Move to a mesh point", "G90": "Absolute positions", "G91": "Relative positions",
    "G92": "Set the current position",
    "M0": "Wait for you", "M1": "Wait for you", "M17": "Motors on", "M18": "Motors off",
    "M20": "List the SD card", "M31": "Report the print time", "M42": "Set a pin",
    "M48": "Test the probe's repeatability", "M73": "Set the progress shown",
    "M75": "Start the print timer", "M76": "Pause the print timer", "M77": "Stop the print timer",
    "M82": "Absolute extrusion", "M83": "Relative extrusion", "M84": "Motors off",
    "M85": "Set the idle time before motors turn off", "M92": "Set steps per mm",
    "M104": "Heat the nozzle", "M105": "Report temperatures", "M106": "Fan on", "M107": "Fan off",
    "M108": "Stop waiting for heat", "M109": "Heat the nozzle and wait",
    "M110": "Set the line number", "M111": "Set the debug level", "M112": "Emergency stop",
    "M113": "Set the keepalive interval", "M114": "Report the position",
    "M115": "Report the firmware", "M117": "Show a message", "M118": "Send a message back",
    "M119": "Report the endstops", "M120": "Endstops on", "M121": "Endstops off",
    "M140": "Heat the bed", "M145": "Set a material preset", "M155": "Report temperatures regularly",
    "M190": "Heat the bed and wait", "M200": "Set the filament diameter",
    "M201": "Set maximum accelerations", "M203": "Set maximum speeds", "M204": "Set accelerations",
    "M205": "Set jerk or junction deviation", "M206": "Set home offsets", "M211": "Software endstops",
    "M220": "Set the print speed", "M221": "Set the flow", "M226": "Wait for a pin",
    "M280": "Move a servo", "M290": "Babystep", "M300": "Beep", "M301": "Set nozzle PID values",
    "M302": "Cold extrusion settings", "M303": "Tune the PID", "M304": "Set bed PID values",
    "M400": "Wait for moves to finish", "M401": "Lower the probe", "M402": "Raise the probe",
    "M410": "Stop all moves", "M412": "Filament sensor settings", "M420": "Bed levelling settings",
    "M421": "Set a mesh point", "M428": "Set home offsets here",
    "M500": "Save the settings", "M501": "Load the saved settings",
    "M502": "Go back to the default settings", "M503": "Report the settings",
    "M569": "Set the driver mode", "M600": "Change filament", "M603": "Set filament change lengths",
    "M701": "Load a lane", "M702": "Unload the lane", "M711": "MMU settings",
    "M851": "Set the probe offset", "M876": "Answer a prompt", "M900": "Set linear advance",
    "M906": "Set motor currents", "M914": "Set sensorless homing", "M999": "Restart after an error",
}
NOTES = {
    "M112": "Stops everything. The printer needs a restart afterwards.",
    "M302": "May allow extruding with a cold nozzle.",
    "M500": "Overwrites what is saved in the printer.",
    "M502": "Drops your calibration until the settings are loaded again.",
    "M121": "Moves can then run into the frame.",
}


def check(text, low, high, lanes=4, position=None, homed=False, temperature=0, coldest=170):
    """A list of {line, text, about, level, note}, with level ok, warning or error.

    `low` and `high` are the reach of X, Y and Z, `position` where the nozzle
    is now, or None, and `temperature` how hot it is.
    """
    result = []
    here = dict(zip("XYZ", position)) if position else {}
    e = 0.0
    relative = relative_e = False
    scale = 1.0
    warm = temperature >= coldest
    lines = text.splitlines()
    for number, raw in enumerate(lines[:MAX_LINES], 1):
        code = raw.partition(";")[0].strip()
        if not code:
            continue
        found = COMMAND.match(code)
        entry = {"line": number, "text": code, "about": "", "level": "ok", "note": ""}
        result.append(entry)

        def say(level, note):
            if entry["level"] != "error":
                entry.update(level=level, note=note)

        if not found:
            say("error", "This isn't a G-code command. They start with G, M or T and a number.")
            continue
        name = found.group(1).upper() + str(int(found.group(2)))
        args = {k.upper(): float(v) if v else None for k, v in WORD.findall(code[found.end():])}
        if name[0] == "T":
            entry["about"] = "Change to a lane"
            if int(name[1:]) >= lanes:
                say("error", f"There are only lanes T0 to T{lanes - 1}.")
            elif not warm:
                say("warning", f"The nozzle must be at {coldest:g}° or more.")
            continue
        entry["about"] = ABOUT.get(name, "")
        if name not in ABOUT:
            say("warning", "I don't know this command. The printer may not either.")
        elif name in NOTES:
            say("warning", NOTES[name])

        if name in ("G0", "G1", "G2", "G3"):
            if not homed and any(args.get(a) is not None for a in "XYZ"):
                say("warning", "The printer isn't homed, so it can't protect itself from hitting an end.")
            for i, axis in enumerate("XYZ"):
                if args.get(axis) is None:
                    if axis in args:
                        say("error", f"{axis} needs a number.")
                    continue
                value = args[axis] * scale
                if relative:
                    if axis not in here:
                        continue
                    value += here[axis]
                here[axis] = value
                if not low[i] - 0.01 <= value <= high[i] + 0.01:
                    say("error", f"{axis}{value:g} is out of reach. It goes from {low[i]:g} to {high[i]:g}.")
            if args.get("E") is not None:
                value = args["E"] * scale
                length = value if relative or relative_e else value - e
                e = e + length
                if length and not warm:
                    say("warning", f"The nozzle must be at {coldest:g}° or more to move filament.")
        elif name == "G28":
            axes = [a for a in "XYZ" if a in args] or list("XYZ")
            homed = homed or len(axes) == 3
            here.update({a: 0.0 for a in axes})
        elif name == "G92":
            for axis in "XYZ":
                if args.get(axis) is not None:
                    here[axis] = args[axis] * scale
                    say("warning", "Positions and the bed's edges no longer match until you home.")
            if args.get("E") is not None:
                e = args["E"] * scale
        elif name in ("G90", "G91"):
            relative = relative_e = name == "G91"
        elif name in ("M82", "M83"):
            relative_e = name == "M83"
        elif name in ("G20", "G21"):
            scale = 25.4 if name == "G20" else 1.0
        elif name in ("M18", "M84") and not args:
            homed = False
        elif name in ("M104", "M109", "M140", "M190"):
            limit = HOTEND_LIMIT if name in ("M104", "M109") else BED_LIMIT
            target = args.get("S", args.get("R"))
            if target is None:
                say("error", "It needs a temperature, such as S200.")
            elif not 0 <= target <= limit:
                say("error", f"Use a temperature from 0 to {limit}°.")
            elif name == "M109":
                warm = target >= coldest
        elif name in ("M701", "M702"):
            if args.get("T") is not None and args["T"] >= lanes:
                say("error", f"There are only lanes T0 to T{lanes - 1}.")
            elif not warm:
                say("warning", f"The nozzle must be at {coldest:g}° or more.")
    if len(lines) > MAX_LINES:
        result.append({"line": MAX_LINES + 1, "text": "…", "about": "", "level": "error",
                       "note": f"Too long. Open files over {MAX_LINES} lines as a print instead."})
    return result
