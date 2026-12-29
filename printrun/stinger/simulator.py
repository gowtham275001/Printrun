"""A pretend printer on a TCP port, to try the UI without hardware.

It answers like Marlin with a Pico MMU (see feature/mmu/pico_mmu.cpp):
flow control by "ok", a short planner queue, busy messages, and an emergency
parser for M108, M112 and M876.
"""

import math
import queue
import re
import socket
import threading
import time

from .engine import words

NOZZLE_MM, BOWDEN_MM = 75, 610


class Simulator:

    def __init__(self, bed=(250, 250, 200), speedup=1.0, fail_loads=()):
        self.bed = bed
        self.speedup = speedup
        self.fail_loads = list(fail_loads)      # Lanes that jam once
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.received = []
        self.client = None
        self.reset()
        threading.Thread(target=self._accept, daemon=True).start()

    def reset(self):
        self.position = [0.0, 0.0, 0.0, 0.0]
        self.relative = self.relative_e = False
        self.feed = 1500
        self.moves_end = 0.0
        self.temps = [24.0, 23.0]
        self.targets = [0.0, 0.0]
        self.report = 0
        self.lane, self.sensor = -1, False
        self.angles = [60, 90, 120, 150]
        self.lengths = {"I": -1, "D": 188.43, "B": 610, "C": 28, "H": 75, "K": 45}
        self.resume = threading.Event()
        self.killed = False

    def close(self):
        self.server.close()
        if self.client:
            self.client.close()

    # ------------------------------------------------------------- Transport

    def _accept(self):
        while True:
            try:
                self.client, _ = self.server.accept()
            except OSError:
                return
            self.reset()
            self.lines = queue.Queue()
            stop = threading.Event()
            for target in (self._work, self._heaters):
                threading.Thread(target=target, args=(self.client, stop), daemon=True).start()
            self._read(self.client)
            stop.set()

    def _read(self, client):
        self._say("start")
        pending = b""
        while True:
            try:
                data = client.recv(4096)
            except OSError:
                return
            if not data:
                return
            *lines, pending = (pending + data).split(b"\n")
            for raw in lines:
                line = re.sub(r"^N-?\d+\s+", "", raw.decode("ascii", "replace"))
                line = line.partition("*")[0].strip()
                self.received.append(line)
                if line == "M112":
                    self.killed = True
                    self.targets = [0.0, 0.0]
                    self._say("Error:Printer halted. kill() called!")
                elif line == "M108" or line.startswith("M876"):
                    self.resume.set()
                self.lines.put(line)

    def _say(self, *lines):
        try:
            self.client.sendall("".join(line + "\n" for line in lines).encode())
        except OSError:
            pass

    def _wait(self, done, message="processing"):
        """Hold up the queue, as a blocking command does."""
        told = time.monotonic()
        while not done() and not self.killed:
            time.sleep(0.01)
            if time.monotonic() - told > 2:
                told = time.monotonic()
                self._say("echo:busy: " + message)

    def _sleep(self, seconds):
        end = time.monotonic() + seconds / self.speedup
        self._wait(lambda: time.monotonic() >= end)

    # --------------------------------------------------------------- Heating

    def _temperatures(self):
        return "T:{:.2f} /{:.2f} B:{:.2f} /{:.2f} @:0 B@:0".format(
            self.temps[0], self.targets[0], self.temps[1], self.targets[1])

    def _heaters(self, _client, stop):
        last = 0
        while not stop.wait(0.1):
            for i, (up, down) in enumerate(((7, 1.6), (2.5, 0.4))):
                target = self.targets[i] or 23.5
                gap = target - self.temps[i]
                step = (up if gap > 0 else down) * 0.1 * self.speedup
                noise = 0.12 * math.sin(time.monotonic() * (1.7 + i))
                self.temps[i] = self.temps[i] + math.copysign(step, gap) if abs(gap) > step \
                    else target + noise
            if self.report and time.monotonic() - last >= self.report and not self.killed:
                last = time.monotonic()
                self._say(" " + self._temperatures())

    # -------------------------------------------------------------- Commands

    def _work(self, _client, stop):
        while not stop.is_set():
            try:
                line = self.lines.get(timeout=0.2)
            except queue.Empty:
                continue
            if self.killed:
                continue
            extra = self._run(line, words(line)) if line else None
            if not self.killed:
                self._say("ok" + (extra or ""))

    def _run(self, line, a):
        code = re.match(r"[GMT]\d+", line.upper())
        code = code.group(0) if code else ""
        if code in ("G0", "G1", "G2", "G3"):
            self._move(a)
        elif code == "G4":
            self._finish_moves()
            self._sleep(a.get("S") or (a.get("P") or 0) / 1000)
        elif code == "G28":
            self._finish_moves()
            self._sleep(4)
            self.position[:3] = [self.bed[0] / 2 - 10, self.bed[1] / 2 - 10, 10]
        elif code == "G29":
            self._finish_moves()
            self._sleep(6)
            self.position[:3] = [self.bed[0] - 10, self.bed[1] - 10, 5]
            self._mesh()
        elif code in ("G90", "G91"):
            self.relative = self.relative_e = code == "G91"
        elif code in ("M82", "M83"):
            self.relative_e = code == "M83"
        elif code == "G92":
            for i, axis in enumerate("XYZE"):
                if a.get(axis) is not None:
                    self.position[i] = a[axis]
        elif code == "M400":
            self._finish_moves()
        elif code in ("M104", "M109"):
            self.targets[0] = a.get("S") or 0
            if code == "M109":
                self._heat(0)
        elif code in ("M140", "M190"):
            self.targets[1] = a.get("S") or 0
            if code == "M190":
                self._heat(1)
        elif code == "M105":
            return " " + self._temperatures()
        elif code == "M114":
            self._say("X:{:.2f} Y:{:.2f} Z:{:.2f} E:{:.2f} Count X:0 Y:0 Z:0".format(*self.position))
        elif code == "M115":
            self._say("FIRMWARE_NAME:Marlin bugfix-2.1.x (simulated) SOURCE_CODE_URL:x "
                      "PROTOCOL_VERSION:1.0 MACHINE_TYPE:Stinger KINEMATICS:Cartesian EXTRUDER_COUNT:4",
                      "Cap:AUTOREPORT_TEMP:1", "Cap:EMERGENCY_PARSER:1")
        elif code == "M155":
            self.report = a.get("S") or 0
        elif code == "M211":
            self._say("; Soft endstops:", "  M211 S1 ; ON",
                      "  Min:  X0.00 Y0.00 Z0.00   Max:  X{:.2f} Y{:.2f} Z{:.2f}".format(*self.bed))
        elif code == "M420":
            self._mesh()
        elif code == "M701":
            self._load(int(a.get("T") or 0))
        elif code == "M702":
            if a.get("T") is not None and self.lane < 0 and self.sensor:
                self.lane = int(a["T"])
            self._unload()
        elif code == "M711":
            self._mmu(line, a)
        elif code == "M500":
            self._say("echo:Settings Stored (712 bytes; crc 41922)")
        elif code[:1] == "T":
            self._load(int(code[1:]))
        elif code[:1] != "M":
            self._say(f'echo:Unknown command: "{line}"')
        return None

    def _heat(self, i):
        self._finish_moves()
        self.resume.clear()
        self._wait(lambda: self.resume.is_set() or self.temps[i] >= self.targets[i] - 1)

    def _move(self, a):
        if a.get("F"):
            self.feed = a["F"]
        start = list(self.position)
        for i, axis in enumerate("XYZE"):
            if a.get(axis) is not None:
                relative = self.relative_e if axis == "E" else self.relative
                target = a[axis] + (start[i] if relative else 0)
                self.position[i] = target if axis == "E" else min(max(target, 0), self.bed[i])
        length = math.dist(start[:3], self.position[:3]) or abs(self.position[3] - start[3])
        now = time.monotonic()
        self.moves_end = max(now, self.moves_end) + length / (self.feed / 60) / self.speedup
        # The planner holds a few moves, then the next one has to wait
        self._wait(lambda: self.moves_end - time.monotonic() < 0.4)

    def _finish_moves(self):
        self._wait(lambda: time.monotonic() >= self.moves_end)

    def _mesh(self):
        rows = [f" {y}" + "".join(" {:+.3f}".format(0.11 * math.sin(x * 1.9 + 0.4) - 0.07 * y + 0.05)
                                  for x in range(3)) for y in range(3)]
        self._say("echo:Bed Leveling OFF", "Bilinear Leveling Grid:", "      0      1      2", *rows, "")

    # ------------------------------------------------------------------- MMU

    def _notify(self, lane, what):
        self._say(f"//action:notification Filament {lane + 1} {what}...")

    def _unload(self):
        self._finish_moves()
        if self.lane < 0:
            return
        self._notify(self.lane, "Unload")
        self._sleep(NOZZLE_MM / 14 + BOWDEN_MM / 80)
        self.lane, self.sensor = -1, False

    def _load(self, lane):
        self._finish_moves()
        if lane == self.lane:
            return
        if self.targets[0] < 170:
            self._say("Error:PICO MMU: Hotend too cold")
            return
        self._unload()
        self._notify(lane, "Load")
        self._sleep(50 / 14 + BOWDEN_MM / 80)
        if lane in self.fail_loads:
            self.fail_loads.remove(lane)
            self.resume.clear()
            self._say(f"Error:PICO MMU: Load failed T{lane}", "//action:notification Load failed",
                      "//action:prompt_end", "//action:prompt_begin Load failed",
                      "//action:prompt_button Continue", "//action:prompt_show")
            self._wait(self.resume.is_set, "paused for user")
        self.sensor = True
        self._sleep(NOZZLE_MM / 14)
        self.lane = lane
        self._say(f"echo:Active Extruder: {lane}", "//action:notification Stinger Ready.")

    def _mmu(self, line, a):
        if len(a) == 1:
            sensor = "filament" if self.sensor else "empty"
            self._say("; PICO MMU:", *(f"  M711 P{i} A{v}" for i, v in enumerate(self.angles)),
                      "  M711 " + " ".join(f"{k}{v:.2f}" if k != "I" else f"I{int(v)}"
                                           for k, v in self.lengths.items()),
                      f"echo:; Loaded lane: {self.lane} Sensor: {sensor}")
            return
        if a.get("P") is not None and a.get("A") is not None:
            self.angles[int(a["P"])] = int(a["A"])
        for key in self.lengths:
            if a.get(key) is not None:
                self.lengths[key] = a[key]
        if a.get("L") is not None:
            self.lane = int(a["L"])
