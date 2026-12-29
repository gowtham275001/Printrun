"""Printer state and actions behind the Stinger UI, on top of printcore.

Two threads of printcore call in here: the reader with each line from the
printer, and the print thread with each line it sends. Actions come from a
single worker thread of the server, except emergency_stop() and answer(),
which must work while another action or the printer itself is stuck.
"""

import bisect
import json
import logging
import os
import re
import threading
import time
from collections import deque

from printrun import gcoder, printcore
from printrun.device import DeviceError

from .check import MAX_LINES, check
from .toolpath import Toolpath

NUMBER = r"(-?\d+(?:\.\d+)?)"
HOTEND = re.compile(r"\bT0?:\s*" + NUMBER + r"\s*/\s*" + NUMBER)
BED = re.compile(r"\bB:\s*" + NUMBER + r"\s*/\s*" + NUMBER)
POSITION = re.compile(rf"^X:{NUMBER}\s+Y:{NUMBER}\s+Z:{NUMBER}\s+E:{NUMBER}")
LIMITS = re.compile(rf"Min:\s+X{NUMBER}\s+Y{NUMBER}\s+Z{NUMBER}.*"
                    rf"Max:\s+X{NUMBER}\s+Y{NUMBER}\s+Z{NUMBER}")
LANE_STATE = re.compile(r"Loaded lane:\s*(-?\d+)\s+Sensor:\s*(\w+)")
LANE_ANGLE = re.compile(r"M711 P(\d+) A(\d+)")
MMU_LENGTHS = re.compile(rf"M711 I(-?\d+) D{NUMBER} B{NUMBER} C{NUMBER} H{NUMBER} K{NUMBER}")
MMU_MOVE = re.compile(r"Filament (\d+) (Load|Unload)")
MMU_ERROR = re.compile(r"PICO MMU: (.+)")
MESH_ROW = re.compile(r"^\s*\d+((?:\s+(?:[-+]\d+\.\d+|=+))+)\s*$")
WORD = re.compile(r"([A-Z])\s*(-?\d*\.?\d+)?", re.I)

MMU_SETTINGS = {"neutral": "I", "steps": "D", "bowden": "B", "grip": "C",
                "nozzle": "H", "park": "K"}
MMU_COMMANDS = ("M701", "M702", "M711")
HISTORY = 1800              # (s) Temperature history kept
OK_TIMEOUT = 20             # (s) Give up on an "ok" after this much silence


class PrinterError(Exception):
    """Something the user should know about."""


def words(command):
    """Letters and values of a G-code line, e.g. {'G': 1.0, 'X': 5.0}."""
    command = command.partition(";")[0].partition("*")[0]
    return {letter.upper(): float(value) if value else None
            for letter, value in WORD.findall(command)}


class Engine:

    def __init__(self, profile, settings_path=None, notify=None):
        self.settings_path = settings_path
        self.settings = dict(profile)
        self._load_settings()
        self.notify = notify or (lambda kind, data: None)
        self.lock = threading.RLock()
        self.p = None
        self.gcode = None
        self.toolpath = None
        self.job_serial = 0
        self.history = deque(maxlen=HISTORY)
        self.console = deque(maxlen=600)
        self._alert_serial = 0
        self._queue = deque()
        self._wake = threading.Condition(self.lock)
        self._closing = False
        self.job = None
        self._reset_state("offline")
        threading.Thread(target=self._feed, name="command feeder", daemon=True).start()

    # ------------------------------------------------------------ Settings

    def _load_settings(self):
        if self.settings_path and os.path.exists(self.settings_path):
            try:
                with open(self.settings_path, encoding="utf-8") as f:
                    saved = json.load(f)
                self.settings.update({k: v for k, v in saved.items() if k in self.settings})
            except (OSError, ValueError) as e:
                logging.error("Can't read %s: %s", self.settings_path, e)

    def update_settings(self, changes):
        checked = {}
        for key, value in changes.items():
            if key not in self.settings:
                raise PrinterError(f"Unknown setting: {key}")
            current = self.settings[key]
            if isinstance(current, (int, float)) and not isinstance(value, (int, float)):
                raise PrinterError(f"{key} must be a number.")
            if isinstance(current, (str, list)) and not isinstance(value, type(current)):
                raise PrinterError(f"Wrong type for {key}.")
            if key in ("lanes", "bed", "park") and len(value) != len(current):
                raise PrinterError(f"{key} must have {len(current)} values.")
            checked[key] = value
        if any(v <= 0 for v in checked.get("bed", ())):
            raise PrinterError("The bed size must be positive.")
        self.settings.update(checked)
        if self.settings_path:
            os.makedirs(os.path.dirname(self.settings_path), exist_ok=True)
            partial = self.settings_path + ".tmp"
            with open(partial, "w", encoding="utf-8") as f:
                json.dump(self.settings, f, indent=2)
            os.replace(partial, self.settings_path)
        self._check_job()
        self.notify("settings", self.settings)

    # --------------------------------------------------------------- State

    def _reset_state(self, connection):
        self.connection = connection
        self.firmware = None
        self.machine = None
        self.temps = {"hotend": [0, 0], "bed": [0, 0]}
        self.position = [0.0, 0.0, 0.0]
        self.position_known = False
        self.homed = False
        self.feed = 3000
        self.fan = 0
        self.speed = 100
        self.flow = 100
        self.limits = None
        self.mesh = None
        self._mesh_rows = None
        self.prompt = None
        self._new_prompt = None
        self.waiting_for_user = False
        self.mmu = {"lane": None, "sensor": None, "phase": "idle", "target": None,
                    "message": None, "angles": [60, 90, 120, 150], "engaged": None,
                    "settings": {}, "known": False}
        self._queue.clear()
        self._awaiting = None
        self._last_heard = time.monotonic()
        self._last_sent = ""
        self._online_at = None

    def snapshot(self):
        with self.lock:
            p = self.p
            return {
                "connection": self.connection,
                "port": p.port if p else None,
                "firmware": self.firmware,
                "machine": self.machine,
                "temps": self.temps,
                "position": self.position,
                "positionKnown": self.position_known,
                "homed": self.homed,
                "feed": self.feed,
                "fan": self.fan,
                "speed": self.speed,
                "flow": self.flow,
                "limits": self.limits,
                "busy": self._busy(),
                "queued": len(self._queue),
                "prompt": self._visible_prompt(),
                "mmu": self.mmu,
                "mesh": self.mesh,
                "job": self._job_state(),
            }

    def _busy(self):
        return bool(self._awaiting or self._queue)

    def _visible_prompt(self):
        if self.prompt:
            return self.prompt
        if self.waiting_for_user:
            return {"text": "The printer is waiting for you.", "buttons": ["Continue"]}
        return None

    def _job_state(self):
        job = self.job
        if not job:
            return None
        state = {k: v for k, v in job.items() if not k.startswith("_")}
        if self.p and self.p.printing:
            state["index"] = self.p.queueindex
        active = job["state"] in ("printing", "paused", "stopping")
        end = time.monotonic() if job["state"] == "printing" else job["_paused_at"]
        state["elapsed"] = max(0, end - job["_started"] - job["_idle"]) if job["_started"] else 0
        done = self._fraction(state["index"]) if active else float(job["state"] == "done")
        state["progress"] = done
        state["layer"] = self._layer(state["index"]) if active else None
        total = job["estimate"] or 0
        if active:
            left = total * (1 - done)
            if done > 0.05:         # Lean on the real pace as the print goes on
                left += (state["elapsed"] * (1 - done) / done - left) * min(1, done * 2)
            state["remaining"] = left
        else:
            state["remaining"] = total
        return state

    def _layer(self, index):
        return max(0, bisect.bisect_right(self.toolpath.layer_lines, index) - 1)

    def _fraction(self, index):
        """How much of the print time is behind this line."""
        gcode, job = self.gcode, self.job
        if not gcode or not len(gcode) or index >= len(gcode):
            return 1.0
        before, durations = job["_before"], job["_durations"]
        layer = gcode.layer_idxs[index]
        size = len(gcode.all_layers[layer]) or 1
        total = before[-1]
        if not total:
            return index / len(gcode)
        return (before[layer] + durations[layer] * gcode.line_idxs[index] / size) / total

    def alert(self, text, level="error"):
        with self.lock:
            self._alert_serial += 1
            data = {"id": self._alert_serial, "level": level, "text": text}
        self.notify("alert", data)

    def _log(self, direction, text):
        entry = [direction, text]
        self.console.append(entry)
        self.notify("log", entry)

    # ---------------------------------------------------------- Connection

    def connect(self, port, baud):
        if self.p:
            raise PrinterError("Already connected.")
        if not port:
            raise PrinterError("Choose a port first.")
        with self.lock:
            self._reset_state("connecting")
        p = printcore.printcore()
        p.xy_feedrate = self.settings["xy_feedrate"]
        p.z_feedrate = self.settings["z_feedrate"]
        for name in ("recv", "send", "error", "online", "start", "end"):
            setattr(p.callback, name, self._guard(p, getattr(self, "_on_" + name)))
        self.p = p
        p.connect(port, int(baud))
        if not p.printer:
            with self.lock:
                self.p = None
                self._reset_state("offline")
            raise PrinterError(f"Can't open {port}. Is another program using it?")
        if port != self.settings["port"] or int(baud) != self.settings["baud"]:
            self.update_settings({"port": port, "baud": int(baud)})
        threading.Timer(25, self._check_online, (p,)).start()

    def _guard(self, p, callback):
        """Ignore callbacks from a connection that has been replaced."""
        return lambda *args: callback(*args) if self.p is p else None

    def _check_online(self, p):
        if self.p is p and self.connection == "connecting":
            self.alert(f"No answer from the printer on {p.port}. Check the port and baud rate.")
            self.disconnect()

    def disconnect(self):
        p = self.p
        if not p:
            return
        if self.job and self.job["state"] in ("printing", "paused"):
            self._finish("stopped")
        self.p = None
        # Also ends the print thread. "ok" won't come, so don't let it wait.
        p.paused = False
        p.disconnect()
        with self.lock:
            self._reset_state("offline")

    def reset(self):
        """Restart the printer's board, which ends the print and turns off the heaters."""
        p = self.p
        if not p:
            raise PrinterError("The printer is not connected.")
        port, baud = p.port, p.baud
        self._log("info", "Resetting the printer")
        # The board restarts when DTR comes on again, as the port opens
        try:
            p.printer.reset()
        except Exception as e:          # The port may be gone. connect() tells.
            logging.warning("Reset: %s", e)
        self.disconnect()
        time.sleep(0.3)
        self.connect(port, baud)

    def _on_online(self):
        with self.lock:
            self.connection = "online"
            self._online_at = time.monotonic()
        for command in ("M115", "M155 S1", "M211", "M711", "M420 V", "M114"):
            self._enqueue(command)

    def _on_error(self, error):
        logging.error(error)
        self._log("error", str(error).strip())
        text = str(error)
        if "disconnected?" in text or "Unable to" in text:
            if self.p and self.connection != "offline":
                self.alert("Lost the connection to the printer.")
                # Not from the reader thread, which disconnect() waits for
                threading.Thread(target=self.disconnect, daemon=True).start()
        elif text.startswith("Error:") and "PICO MMU" not in text:
            self.alert(text[6:].strip())

    # ------------------------------------------------------ Sending commands

    def _enqueue(self, *commands):
        """Send commands one at a time, or between the lines of a print."""
        p = self.p
        if not p or self.connection != "online":
            raise PrinterError("The printer is not connected.")
        with self._wake:
            if p.printing:
                for command in commands:
                    p.send_now(command)
            else:
                self._queue.extend(commands)
                self._wake.notify()

    def _feed(self):
        while True:
            with self._wake:
                while not self._closing:
                    p = self.p
                    if self._awaiting and time.monotonic() - self._last_heard > OK_TIMEOUT:
                        self._awaiting = None
                    if p and p.online and self._queue and not self._awaiting:
                        break
                    self._wake.wait(0.5)
                if self._closing:
                    return
                command = self._queue.popleft()
                if p.printing:
                    p.send_now(command)
                    continue
                self._awaiting = command
                self._last_heard = time.monotonic()
                p.send_now(command)

    def _write_now(self, line):
        """Bypass every queue. For the firmware's emergency parser only."""
        p = self.p
        if not p or not p.printer:
            raise PrinterError("The printer is not connected.")
        self._log("sent", line)
        try:
            p.printer.write((line + "\n").encode("ascii"))
        except DeviceError as e:
            raise PrinterError(str(e)) from e

    def _on_send(self, command, gline):
        with self.lock:
            command = re.sub(r"^N-?\d+\s+", "", command).partition("*")[0].strip()
            self._last_sent = command
            code = command.split()[0].upper() if command.split() else ""
            if not self.p.printing or not (gline and gline.is_move):
                self._log("sent", command)
            if gline and gline.is_move:
                a = self.p.analyzer
                if self.position_known or self.p.printing:
                    self.position = [round(v, 3) for v in a.abs_pos]
                if a.current_f:
                    self.feed = a.current_f
                return
            args = words(command)
            if code == "M106" and args.get("P") in (None, 0):
                self.fan = min(255, args.get("S") or 0) if "S" in args else 255
            elif code == "M107":
                self.fan = 0
            elif code == "M220" and args.get("S"):
                self.speed = args["S"]
            elif code == "M221" and args.get("S"):
                self.flow = args["S"]
            elif code in ("M84", "M18") and len(args) == 1:
                self.homed = False
            elif code == "M112":
                self.homed = False
            elif code == "M711":
                self._servo_moved(args)
            printing = self.p.printing
        if code == "G28":
            if not {"X", "Y", "Z"} & set(args):
                self.homed = True
        if code in ("G28", "G29") and printing:
            self.p.send_now("M114")
        if printing and (code in ("M701", "M702") or re.fullmatch(r"T\d+", code)):
            self.p.send_now("M711")

    def _servo_moved(self, args):
        angles = self.mmu["angles"]
        if args.get("P") is not None and "A" not in args and 0 <= args["P"] < len(angles):
            self.mmu["engaged"] = int(args["P"])
        elif args.get("S") is not None:
            self.mmu["engaged"] = next((i for i, a in enumerate(angles)
                                        if abs(a - args["S"]) < 8), None)

    # ---------------------------------------------------- Lines from printer

    def _on_recv(self, line):
        line = line.rstrip()
        with self._wake:
            self._last_heard = time.monotonic()
            if line.startswith("ok"):
                self._awaiting = None
                self._wake.notify()
            if not line.startswith("echo:busy"):
                self.waiting_for_user = False
            quiet = self._parse(line)
        if not quiet:
            self._log("recv", line)

    def _parse(self, line):
        """Update the state from a line. True if it's not worth showing."""
        hotend, bed = HOTEND.search(line), BED.search(line)
        if hotend or bed:
            if hotend:
                self.temps["hotend"] = [float(v) for v in hotend.groups()]
            if bed:
                self.temps["bed"] = [float(v) for v in bed.groups()]
            self._remember_temps()
            return True

        if self._mesh_rows is not None:
            row = MESH_ROW.match(line)
            if row:
                self._mesh_rows.append([None if v.startswith("=") else float(v)
                                        for v in row.group(1).split()])
                return False
            if not self._mesh_rows and re.match(r"^[\s\d]+$", line):
                return False            # The column numbers
            width = len(self._mesh_rows[0]) if self._mesh_rows else 0
            if width > 1 and all(len(r) == width for r in self._mesh_rows):
                self.mesh = self._mesh_rows
            self._mesh_rows = None

        if line in ("ok", "wait") or re.match(r"ok P\d+ B\d+$", line):
            return True

        match = POSITION.match(line)
        if match:
            self.position = [float(v) for v in match.groups()[:3]]
            self.position_known = True
            if not self.p.printing:
                a = self.p.analyzer     # It doesn't know where homing ends
                a.current_x = self.position[0] + a.offset_x
                a.current_y = self.position[1] + a.offset_y
                a.current_z = self.position[2] + a.offset_z
            return True

        if line.startswith("echo:busy"):
            self.waiting_for_user = "paused for user" in line
            return True

        if line.startswith("//action:"):
            self._parse_action(line[9:].strip())
            return False

        if "Bilinear Leveling Grid:" in line:
            self._mesh_rows = []
            return False

        if line.startswith("start") and self._online_at \
                and time.monotonic() - self._online_at > 5:
            self._printer_restarted()
        elif "Printer halted" in line:
            self._halted()
        elif "FIRMWARE_NAME:" in line:
            match = re.search(r"FIRMWARE_NAME:(\S+(?: [^ (]+)?)", line)
            self.firmware = match and match.group(1)
            match = re.search(r"MACHINE_TYPE:(.*?) (?:KINEMATICS|EXTRUDER_COUNT):", line)
            self.machine = match and match.group(1)
        else:
            match = LIMITS.search(line)
            if match:
                v = [float(x) for x in match.groups()]
                self.limits = [v[:3], v[3:]]
                self._check_job()
            else:
                self._parse_mmu(line)
        return False

    def _parse_mmu(self, line):
        mmu = self.mmu
        match = LANE_STATE.search(line)
        if match:
            lane = int(match.group(1))
            mmu.update(lane=lane if lane >= 0 else None, known=True,
                       sensor=match.group(2) == "filament")
            mmu.update(phase="idle", target=None, message=None)
            return
        match = LANE_ANGLE.search(line)
        if match and int(match.group(1)) < len(mmu["angles"]):
            mmu["angles"][int(match.group(1))] = int(match.group(2))
            return
        match = MMU_LENGTHS.search(line)
        if match:
            mmu["settings"] = dict(zip(MMU_SETTINGS, map(float, match.groups())))
            return
        match = re.search(r"Active Extruder:\s*(\d+)", line)
        if match:
            mmu.update(lane=int(match.group(1)), phase="idle", target=None,
                       message=None, sensor=True, engaged=None)
            return
        match = MMU_ERROR.search(line)
        if match:
            text = match.group(1).strip()
            mmu["message"] = text
            if line.startswith("Error:"):
                mmu["phase"] = "error"
                # The printer's prompt stays up, so this one may go away
                lane = re.sub(r"\s*\bT(\d+)", lambda m: f" on lane {int(m.group(1)) + 1}", text)
                self.alert("MMU: " + lane, "warning")

    def _parse_action(self, action):
        verb, _, text = action.partition(" ")
        text = text.strip().strip('"')
        if verb == "notification":
            match = MMU_MOVE.search(text)
            if match:
                lane = int(match.group(1)) - 1
                loading = match.group(2) == "Load"
                self.mmu.update(phase="loading" if loading else "unloading",
                                target=lane, engaged=lane, message=None)
                if loading:
                    self.mmu["lane"] = None
        elif verb == "prompt_begin":
            self._new_prompt = {"text": text, "buttons": []}
        elif verb in ("prompt_button", "prompt_choice") and self._new_prompt:
            self._new_prompt["buttons"].append(text)
        elif verb == "prompt_show":
            self.prompt, self._new_prompt = self._new_prompt, None
            if self.prompt and not self.prompt["buttons"]:
                self.prompt["buttons"].append("Continue")
        elif verb == "prompt_end":
            self.prompt = self._new_prompt = None
        elif verb in ("pause", "paused", "cancel") and self.job \
                and self.job["state"] == "printing":
            action = self.pause if verb != "cancel" else self.stop
            threading.Thread(target=self._quietly, args=(action,), daemon=True).start()

    def _quietly(self, action):
        try:
            action()
        except PrinterError as e:
            self.alert(str(e))

    def _remember_temps(self):
        now = time.time()
        if self.history and now - self.history[-1][0] < 0.9:
            return
        point = [round(now, 1), *self.temps["hotend"], *self.temps["bed"]]
        self.history.append(point)
        self.notify("temp", point)

    def _printer_restarted(self):
        self.alert("The printer restarted. Its position and temperatures are lost.")
        self._abandon("online")
        for command in ("M155 S1", "M211", "M711", "M114"):
            self._enqueue(command)

    def _halted(self):
        self.alert("The printer has halted. Reconnect to reset it.")
        self._abandon("halted")

    def _abandon(self, connection):
        """Called by the reader thread, which cancelprint() may wait on."""
        p = self.p
        if self.job and self.job["state"] in ("printing", "paused"):
            self._finish("stopped")
        p.printing = p.paused = False
        p.clear = True
        firmware, machine, mmu = self.firmware, self.machine, self.mmu
        self._reset_state(connection)
        self.firmware, self.machine = firmware, machine
        self.mmu["angles"], self.mmu["settings"] = mmu["angles"], mmu["settings"]
        if connection == "online":
            self._online_at = time.monotonic()

    # ---------------------------------------------------------------- Job

    def load(self, name, text):
        self._not_printing()
        self.notify("loading", name)
        try:
            gcode = gcoder.GCode(text.splitlines())
            path = Toolpath(gcode, len(self.settings["lanes"]))
        finally:
            self.notify("loading", None)
        if not len(gcode):
            raise PrinterError(f"{name} has no G-code.")
        durations = [layer.duration or 0 for layer in gcode.all_layers]
        before = [0]
        for duration in durations:
            before.append(before[-1] + duration)
        with self.lock:
            self._not_printing()
            self.gcode, self.toolpath = gcode, path
            self.job_serial += 1
            self.job = {
                "id": self.job_serial, "name": name, "state": "ready",
                "lines": len(gcode), "index": 0, "layers": len(path.layer_lines),
                "estimate": path.estimate or before[-1],
                "filament": gcode.filament_length or 0,
                "bounds": path.bounds, "lanes": path.lanes_used, "warnings": [],
                "_before": before, "_durations": durations,
                "_started": None, "_paused_at": 0, "_idle": 0,
            }
        self._check_job()
        self.notify("job", self.job_serial)

    def unload(self):
        with self.lock:
            self._not_printing()
            self.job = self.gcode = self.toolpath = None
        self.notify("job", None)

    def _check_job(self):
        job = self.job
        if not job:
            return
        warnings = []
        if job["bounds"]:
            low, high = job["bounds"]
            bed = self.settings["bed"]
            if low[2] < -0.01:
                warnings.append(f"This print starts at Z{low[2]:.2f}. That's right if you slice with a "
                                "Z offset for your probe. If not, the nozzle would hit the bed.")
            if any(v < -0.01 for v in low[:2]) or any(h > b + 0.01 for h, b in zip(high, bed)):
                warnings.append("Part of this print is outside your {:g} × {:g} × {:g} mm bed.".format(*bed))
            if self.limits:
                for axis, h, limit in zip("XYZ", high, self.limits[1]):
                    if h > limit + 0.01:
                        warnings.append(f"This print reaches {axis}{h:.0f}, but the firmware stops at "
                                        f"{axis}{limit:g}. Everything past that would be crushed "
                                        "onto the edge.")
        job["warnings"] = warnings

    def _not_printing(self):
        if self.job and self.job["state"] in ("printing", "paused", "stopping"):
            raise PrinterError("A print is running.")

    def _idle_printer(self):
        if self.connection != "online":
            raise PrinterError("The printer is not connected.")
        if self._busy():
            raise PrinterError("The printer is still busy. Try again when it has finished.")

    def start(self):
        with self.lock:
            if not self.job:
                raise PrinterError("Load a file first.")
            self._not_printing()
            self._idle_printer()
            self.job.update(state="printing", index=0, _started=time.monotonic(), _idle=0)
            if not self.p.startprint(self.gcode):
                self.job["state"] = "ready"
                raise PrinterError("The print didn't start.")

    def pause(self):
        if not self.job or self.job["state"] != "printing":
            raise PrinterError("Nothing is printing.")
        self.job["index"] = self.p.queueindex
        self.job["_paused_at"] = time.monotonic()
        self.job["state"] = "paused"
        self.p.pause()
        with self.lock:
            self._awaiting = None
        # Resuming goes back to the saved position, X and Y first
        self._enqueue("G91", "G1 Z5 F%g" % self.settings["z_feedrate"], "G90", "M114")

    def resume(self):
        if not self.job or self.job["state"] != "paused":
            raise PrinterError("The print isn't paused.")
        self._idle_printer()
        self.job["_idle"] += time.monotonic() - self.job["_paused_at"]
        self.job["state"] = "printing"
        self.p.resume()

    def stop(self):
        """End the print, turn everything off, and lift the nozzle."""
        if not self.job or self.job["state"] not in ("printing", "paused"):
            raise PrinterError("Nothing is printing.")
        self.job["index"] = self.p.queueindex
        if self.job["state"] == "printing":
            self.job["_paused_at"] = time.monotonic()
        self.job["state"] = "stopping"
        heating = self._last_sent.split()[:1] in (["M109"], ["M190"])
        self.p.cancelprint()
        if heating:
            self._write_now("M108")     # Or it waits to reach the temperature first
        with self.lock:
            self._awaiting = None
        self._finish("stopped")
        self._enqueue("M104 S0", "M140 S0", "M107", "G91",
                      "G1 Z5 F%g" % self.settings["z_feedrate"], "G90", "M114", "M711")

    def _finish(self, state):
        job = self.job
        if job["state"] == "printing":
            job["_paused_at"] = time.monotonic()
        job["state"] = state

    def _on_start(self, resuming):
        pass

    def _on_end(self):
        # Also called for a pause or a stop, which set their state beforehand
        with self.lock:
            if self.job and self.job["state"] == "printing":
                self.job["index"] = self.job["lines"]
                self._finish("done")
                self._awaiting = None
                self.alert(f"{self.job['name']} is finished.", "success")
                self._queue.extend(("M114", "M711"))

    # ------------------------------------------------------------- Actions

    def _manual(self):
        if self.job and self.job["state"] in ("printing", "stopping"):
            raise PrinterError("Pause the print first.")
        if self.connection != "online":
            raise PrinterError("The printer is not connected.")

    def _reach(self, axis):
        """How far the nozzle may go, by the firmware if it said so."""
        if self.limits:
            return self.limits[0][axis], self.limits[1][axis]
        return 0, self.settings["bed"][axis]

    def jog(self, axis, distance):
        self._manual()
        index = "XYZ".index(axis)
        distance = float(distance)
        with self.lock:
            if self.homed and self.position_known:
                low, high = self._reach(index)
                here = self.position[index]
                distance = min(max(here + distance, low), high) - here
            if abs(distance) < 0.001:
                return
            feed = self.settings["z_feedrate" if axis == "Z" else "xy_feedrate"]
            self._enqueue("G91", f"G1 {axis}{distance:.3f} F{feed:g}", "G90", "M114")

    def move_to(self, x=None, y=None, z=None):
        self._manual()
        if not self.homed:
            raise PrinterError("Home the printer first.")
        commands = ["G90"]
        for axis, value in (("Z", z), ("X", x), ("Y", y)):
            if value is not None:
                low, high = self._reach("XYZ".index(axis))
                feed = self.settings["z_feedrate" if axis == "Z" else "xy_feedrate"]
                commands.append(f"G1 {axis}{min(max(float(value), low), high):.3f} F{feed:g}")
        self._enqueue(*commands, "M114")

    def home(self, axes=""):
        self._manual()
        if set(axes) - set("XYZ"):
            raise PrinterError("Unknown axis.")
        self._enqueue(" ".join(["G28", *axes]), "M114")

    def motors_off(self):
        self._manual()
        self._enqueue("M84")

    def extrude(self, length, speed=None):
        self._manual()
        speed = float(self.settings["e_feedrate"] if speed is None else speed)
        if not 1 <= speed <= 6000:
            raise PrinterError("The extrusion speed must be from 1 to 6000 mm/min.")
        self._warm("move filament")
        self._enqueue("G91", f"G1 E{float(length):.2f} F{speed:g}", "G90")

    def _warm(self, purpose):
        lowest = self.settings["min_extrude_temp"]
        if self.temps["hotend"][0] < lowest:
            raise PrinterError(f"Heat the nozzle to at least {lowest:g}° to {purpose}.")

    def heat(self, heater, target):
        target = float(target)
        limit = {"hotend": 275, "bed": 120}[heater]
        if not 0 <= target <= limit:
            raise PrinterError(f"The {heater} target must be from 0 to {limit}°.")
        self._enqueue(f"{'M104' if heater == 'hotend' else 'M140'} S{target:g}")

    def tune(self, what, percent):
        percent = float(percent)
        if what == "fan":
            self._enqueue(f"M106 S{min(255, max(0, round(percent * 2.55)))}")
        elif what in ("speed", "flow") and 10 <= percent <= 300:
            self._enqueue(f"{'M220' if what == 'speed' else 'M221'} S{percent:.0f}")
        else:
            raise PrinterError("Use a value from 10 to 300%.")

    def send(self, text):
        """Raw commands from the console."""
        for line in text.splitlines():
            line = line.partition(";")[0].strip()
            code = line.upper()
            if not line:
                continue
            if code == "M112":
                self.emergency_stop()
            elif code in ("M108", "M410") or code.startswith("M876"):
                self._write_now(code)
            else:
                follow = []
                if not self.p or not self.p.printing:
                    if code.startswith(("G0", "G1", "G2", "G92")):
                        follow = ["M114"]
                    elif code.startswith(("M701", "M702", "M711 ", "T")):
                        follow = ["M711"]
                self._enqueue(line, *follow)

    def check_script(self, text):
        with self.lock:
            low, high = zip(*(self._reach(axis) for axis in range(3)))
            return check(text, low, high, len(self.settings["lanes"]),
                         self.position if self.position_known else None, self.homed,
                         self.temps["hotend"][0], self.settings["min_extrude_temp"])

    def run_script(self, text):
        self._not_printing()        # Nor paused: it could change modes the print relies on
        self._idle_printer()
        if len(text.splitlines()) > MAX_LINES:
            raise PrinterError("That's too long to send this way. Open it as a print instead.")
        self.send(text)

    def cancel_queue(self):
        """Forget the commands that are still waiting here."""
        with self._wake:
            self._queue.clear()
        # The rest may have been about to undo a G91
        self._enqueue("G90", "M114")

    def emergency_stop(self):
        self._write_now("M112")

    def answer(self, button):
        """Press a button of the printer's own prompt."""
        with self.lock:
            prompt = self._visible_prompt()
            self.prompt = None
            self.waiting_for_user = False
            if self.mmu["phase"] == "error":    # It tries again now
                self.mmu["phase"] = "unloading" if "Unload" in self.mmu["message"] else "loading"
        if not prompt:
            return
        if len(prompt["buttons"]) < 2:
            self._write_now("M108")
        else:
            self._write_now(f"M876 S{int(button)}")

    # ------------------------------------------------------ MMU, calibration

    def _lane(self, lane):
        lane = int(lane)
        if not 0 <= lane < len(self.settings["lanes"]):
            raise PrinterError("There's no such lane.")
        return lane

    def mmu_load(self, lane):
        self._manual()
        lane = self._lane(lane)
        self._idle_printer()
        self._warm("load filament")
        if self.mmu["lane"] is None and self.mmu["sensor"]:
            raise PrinterError("There's filament from an unknown lane in the extruder. "
                               "Mark its lane as loaded, then try again.")
        self._enqueue(f"M701 T{lane}", "M711")

    def mmu_unload(self):
        self._manual()
        self._idle_printer()
        self._warm("shape the tip")
        if self.mmu["lane"] is None:
            raise PrinterError("No lane is loaded.")
        self._enqueue("M702", "M711")

    def mmu_mark(self, lane):
        """Tell the firmware which lane is loaded, e.g. after a reset."""
        self._manual()
        self._enqueue(f"M711 L{-1 if lane is None else self._lane(lane)}", "M711")

    def mmu_press(self, lane):
        self._manual()
        if lane is None:
            neutral = self.mmu["settings"].get("neutral", -1)
            if neutral < 0:
                raise PrinterError("No neutral angle is set, so there's nowhere to release to.")
            self._enqueue(f"M711 S{neutral:g}")
        else:
            self._enqueue(f"M711 P{self._lane(lane)}")

    def mmu_feed(self, distance):
        self._manual()
        distance = float(distance)
        if self.mmu["engaged"] is None:
            raise PrinterError("Press a lane first, or the feeder has nothing to move.")
        if self.mmu["lane"] is not None:
            raise PrinterError("Unload the filament first.")
        if abs(distance) > 100:
            raise PrinterError("Feed at most 100 mm at a time.")
        self._enqueue(f"M711 F{distance:g}", "M711")

    def mmu_configure(self, angles=None, **lengths):
        self._manual()
        commands = []
        for lane, angle in (angles or {}).items():
            if not 0 <= int(angle) <= 170:
                raise PrinterError("Servo angles go from 0 to 170°.")
            commands.append(f"M711 P{self._lane(lane)} A{int(angle)}")
        for name, value in lengths.items():
            if name not in MMU_SETTINGS:
                raise PrinterError(f"Unknown MMU setting: {name}")
            commands.append(f"M711 {MMU_SETTINGS[name]}{float(value):g}")
        if commands:
            self._enqueue(*commands, "M711")

    def level(self):
        self._manual()
        self._idle_printer()
        self._enqueue("G28", "G29", "M420 V", "M114")

    def save_eeprom(self):
        self._manual()
        self._enqueue("M500")

    def close(self):
        self.disconnect()
        with self._wake:
            self._closing = True
            self._wake.notify_all()
