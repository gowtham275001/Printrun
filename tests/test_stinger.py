"""Tests of the Stinger engine and server against a simulated printer"""
# How to run the tests (requires Python 3.8+ and aiohttp):
#   python3 -m unittest discover tests

import asyncio
import json
import math
import os
import struct
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

try:
    import aiohttp
except ImportError as e:
    raise unittest.SkipTest("aiohttp is not installed") from e

from printrun import gcoder
from printrun.stinger.engine import Engine, PrinterError
from printrun.stinger.server import Server, safe_name
from printrun.stinger.simulator import Simulator
from printrun.stinger.check import check
from printrun.stinger.toolpath import Toolpath

FOLDER = os.path.join(os.path.dirname(__file__), "..", "printrun", "stinger")
SQUARE = """; estimated printing time (normal mode) = 1h 2m 3s
G28
G90
M83
M104 S205
M109 S205
M701 T0
G1 Z0.2 F600
G1 X10 Y10 F9000
G1 X60 Y10 E2 F1800
G1 X60 Y60 E2
M702 S
M701 T2
G1 Z0.4 F600
G1 X10 Y60 E2 F1800
G1 X10 Y10 E2
"""


def profile():
    with open(os.path.join(FOLDER, "profile.json"), encoding="utf-8") as f:
        return json.load(f)


def until(condition, message, timeout=10):
    end = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > end:
            raise AssertionError("Timed out: " + message)
        time.sleep(0.01)


class ToolpathTest(unittest.TestCase):

    def test_segments_lanes_and_lines(self):
        gcode = gcoder.GCode(SQUARE.splitlines())
        path = Toolpath(gcode)
        self.assertEqual(list(path.lanes), [0, 0, 2, 2])
        self.assertEqual(path.lanes_used, [0, 2])
        self.assertEqual(path.estimate, 3723)
        self.assertEqual(path.bounds[0][:2], [10, 10])
        self.assertEqual(path.bounds[1][:2], [60, 60])
        # Lines must be numbered the way printcore counts them
        for line in path.lines:
            layer, index = gcode.idxs(line)
            self.assertIn("E2", gcode.all_layers[layer][index].raw)

    def test_arc(self):
        gcode = gcoder.GCode(["G90", "M83", "G1 X10 Y0 F600", "G3 X-10 Y0 I-10 J0 E1"])
        path = Toolpath(gcode)
        for i in range(0, len(path.points), 6):
            self.assertAlmostEqual(math.hypot(*path.points[i:i + 2]), 10, places=4)
            self.assertGreaterEqual(path.points[i + 1], -1e-4)
        self.assertAlmostEqual(path.points[-3], -10, places=4)

    def test_pack(self):
        path = Toolpath(gcoder.GCode(SQUARE.splitlines()))
        data = path.pack()
        count = struct.unpack_from("<I", data)[0]
        self.assertEqual(count, 4)
        at = 4 + count * (24 + 4 + 1)
        self.assertEqual(struct.unpack_from("<I", data, at), (3,))
        z = struct.unpack_from("<f", struct.pack("<f", 0.2))[0]
        self.assertEqual(struct.unpack_from("<6f", data, at + 4 + 24), (0, 0, z, 10, 10, z))
        lines = struct.unpack_from("<3I", data, at + 4 + 72)
        self.assertEqual([SQUARE.splitlines()[line] for line in lines],
                         ["G1 Z0.2 F600", "G1 X10 Y10 F9000", "G1 Z0.4 F600"])
        self.assertEqual(struct.unpack_from("<7f", data, at + 4 + 84), (1800, 1800, 1800, 1800, 600, 9000, 600))
        self.assertEqual(len(data), at + 4 + 84 + 28)


class CheckTest(unittest.TestCase):

    def levels(self, text, **more):
        return [entry["level"] for entry in check(text, (0, 0, 0), (200, 200, 200), **more)]

    def test_good_script(self):
        self.assertEqual(set(self.levels("G28 ; home\n\nG90\nM109 S200\nT2\nM83\ng1x50 y50.5 F3000\nG1 E5")), {"ok"})

    def test_mistakes(self):
        for text in ("hello", "G1 X250", "G1 X", "G91\nG1 X10\nG1 X195", "G20\nG1 X9", "M104 S400", "M109",
                     "T4", "M701 T4", "M190 S130"):
            self.assertEqual(self.levels(text, homed=True, position=[0, 0, 0], temperature=200)[-1], "error", text)

    def test_warnings(self):
        self.assertEqual(self.levels("G1 X10"), ["warning"])
        self.assertEqual(self.levels("G1 E5", homed=True), ["warning"])
        self.assertEqual(self.levels("M104 S200\nT1"), ["ok", "warning"])
        self.assertEqual(self.levels("M9876\nM500"), ["warning", "warning"])

    def test_line_numbers(self):
        self.assertEqual([e["line"] for e in check("; a\nG28\n\nG90", (0,) * 3, (200,) * 3)], [2, 4])


class PrinterTestCase(unittest.TestCase):

    fail_loads = ()

    def setUp(self):
        self.sim = Simulator(speedup=60, fail_loads=self.fail_loads)
        self.addCleanup(self.sim.close)
        self.events = []
        self.engine = Engine(profile(), notify=lambda *event: self.events.append(event))
        self.addCleanup(self.engine.close)
        self.engine.connect(f"127.0.0.1:{self.sim.port}", 115200)
        until(lambda: self.engine.mmu["known"] and not self.engine._busy(), "connection")

    def alerts(self):
        return [data["text"] for kind, data in self.events if kind == "alert"]

    def ready(self):
        until(lambda: not self.engine._busy(), "idle")

    def heat(self):
        self.engine.heat("hotend", 205)
        until(lambda: self.engine.temps["hotend"][0] > 200, "heating")
        self.ready()

    def job(self, state, timeout=20):
        until(lambda: self.engine.job["state"] == state, state, timeout)


class EngineTest(PrinterTestCase):

    def test_connection_reads_the_printer(self):
        state = self.engine.snapshot()
        self.assertEqual(state["connection"], "online")
        self.assertEqual(state["machine"], "Stinger")
        self.assertEqual(state["limits"], [[0, 0, 0], [250, 250, 200]])
        self.assertEqual(state["mmu"]["settings"]["bowden"], 610)
        self.assertEqual(state["mmu"]["settings"]["neutral"], -1)
        self.assertIs(state["mmu"]["sensor"], False)
        self.assertEqual([len(row) for row in state["mesh"]], [3, 3, 3])
        json.dumps(state)

    def test_home_and_jog_stay_on_the_bed(self):
        self.engine.home()
        self.ready()
        self.assertTrue(self.engine.homed)
        self.assertEqual(self.engine.position, [115, 115, 10])
        self.engine.jog("X", 10)
        self.engine.jog("X", 500)
        self.ready()
        self.assertEqual(self.engine.position[0], 250)
        self.engine.jog("Z", -50)
        self.ready()
        self.assertEqual(self.engine.position[2], 0)

    def test_cold_extrusion_is_refused(self):
        with self.assertRaises(PrinterError):
            self.engine.extrude(5)
        with self.assertRaises(PrinterError):
            self.engine.mmu_load(0)

    def test_extrusion_speed(self):
        self.heat()
        sent = []
        self.engine._enqueue = lambda *lines: sent.extend(lines)
        self.engine.extrude(5, 90)
        self.engine.extrude(-5)
        self.assertEqual([line for line in sent if line.startswith("G1")],
                         ["G1 E5.00 F90", "G1 E-5.00 F150"])
        with self.assertRaises(PrinterError):
            self.engine.extrude(5, 0)

    def test_mmu_load_and_unload(self):
        self.heat()
        self.engine.mmu_load(1)
        until(lambda: self.engine.mmu["phase"] == "loading", "loading")
        self.assertEqual(self.engine.mmu["target"], 1)
        until(lambda: self.engine.mmu["lane"] == 1, "loaded")
        self.ready()
        self.assertTrue(self.engine.mmu["sensor"])
        self.engine.mmu_unload()
        self.ready()
        self.assertIsNone(self.engine.mmu["lane"])
        self.assertEqual(self.engine.mmu["phase"], "idle")

    def test_print_to_the_end(self):
        self.engine.load("square.gcode", SQUARE)
        self.assertEqual(self.engine.job["lanes"], [0, 2])
        self.engine.start()
        with self.assertRaises(PrinterError):
            self.engine.jog("X", 1)
        self.job("done")
        self.ready()
        self.assertEqual(self.engine.mmu["lane"], 2)
        self.assertEqual(self.engine.snapshot()["job"]["progress"], 1)
        sent = [line for line in self.sim.received if line.startswith("G1") and "E2" in line]
        self.assertEqual(len(sent), 4)

    def long_print(self):
        moves = [f"G1 X{20 + i % 2 * 100} Y{i % 200} E1 F1200" for i in range(4000)]
        self.engine.load("long.gcode", "\n".join(["G28", "G90", "M83", "G1 Z1 F600", *moves]))
        self.engine.start()
        until(lambda: self.engine.snapshot()["job"]["index"] > 30, "progress")

    def test_pause_and_resume(self):
        self.long_print()
        self.engine.pause()
        with self.assertRaises(PrinterError):
            self.engine.run_script("M83")
        at = self.engine.job["index"]
        self.ready()
        self.assertEqual(self.engine.position[2], 6)    # Lifted off the print
        self.engine.jog("X", 5)
        self.ready()
        self.engine.resume()
        until(lambda: self.engine.snapshot()["job"]["index"] > at + 20, "progress after pause")
        self.assertEqual(self.engine.position[2], 1)
        self.engine.stop()

    def test_stop_turns_the_heaters_off(self):
        self.engine.heat("bed", 60)
        self.ready()
        self.long_print()
        self.engine.stop()
        self.ready()
        self.assertEqual(self.engine.job["state"], "stopped")
        self.assertEqual(self.sim.targets, [0, 0])

    def test_stop_while_heating(self):
        self.sim.speedup = 0.1
        self.engine.load("hot.gcode", "M109 S250\nG28")
        self.engine.start()
        until(lambda: self.sim.targets[0] == 250, "heating")
        self.engine.stop()
        self.sim.speedup = 60
        self.ready()
        self.assertEqual(self.sim.targets, [0, 0])
        self.assertNotIn("G28", self.sim.received)

    def test_emergency_stop_during_a_print(self):
        self.long_print()
        self.engine.emergency_stop()
        until(lambda: self.engine.connection == "halted", "halt")
        self.assertEqual(self.engine.job["state"], "stopped")
        self.engine.disconnect()
        self.engine.connect(f"127.0.0.1:{self.sim.port}", 115200)
        until(lambda: self.engine.connection == "online", "reconnection")

    def test_reset_during_a_print(self):
        self.engine.heat("bed", 60)
        self.ready()
        self.long_print()
        self.engine.reset()
        self.assertEqual(self.engine.job["state"], "stopped")
        until(lambda: self.engine.connection == "online", "reconnection")
        self.ready()
        self.assertEqual(self.sim.targets, [0, 0])
        self.assertFalse(self.engine.homed)
        self.engine.disconnect()
        with self.assertRaises(PrinterError):
            self.engine.reset()

    def test_lost_connection(self):
        self.long_print()
        self.sim.client.shutdown(2)
        until(lambda: self.engine.connection == "offline", "offline")
        self.assertIn("Lost the connection to the printer.", self.alerts())
        self.assertEqual(self.engine.job["state"], "stopped")

    def test_warns_when_the_firmware_is_smaller_than_the_bed(self):
        self.engine._on_recv("  Min:  X0.00 Y0.00 Z0.00   Max:  X200.00 Y200.00 Z200.00")
        self.engine.load("wide.gcode", "G90\nM83\nG1 X5 Y5 F600\nG1 X240 Y5 E9")
        self.assertIn("X200", self.engine.job["warnings"][0])

    def test_warns_about_a_z_offset(self):
        self.engine.load("low.gcode", SQUARE.replace("Z0.2", "Z-0.8"))
        warnings = self.engine.job["warnings"]
        self.assertEqual(len(warnings), 1)
        self.assertIn("Z-0.80", warnings[0])

    def test_messages_of_the_firmware(self):
        for line, check in (
                ("echo:Unload retry 1", lambda: self.engine.mmu["phase"] == "idle"),
                ("Error:PICO MMU: Unload failed T3", lambda: self.engine.mmu["phase"] == "error"),
                ("echo:; Loaded lane: -1 Sensor: filament", lambda: self.engine.mmu["sensor"]),
                ("echo:busy: paused for user", lambda: self.engine._visible_prompt()),
                ("ok T:201.5 /205.0 B:60.1 /60.0 @:64 B@:0", lambda: self.engine.temps["bed"][0] == 60.1),
        ):
            self.engine._on_recv(line)
            self.assertTrue(check(), line)

    def test_script(self):
        self.assertEqual([e["level"] for e in self.engine.check_script("G28\nG1 X20 Y30 F3000\nG1 X900")],
                         ["ok", "ok", "error"])
        self.engine.run_script("G28\nG1 X20 Y30 F3000 ; there\n")
        self.ready()
        self.assertEqual(self.engine.position[:2], [20, 30])
        self.engine.run_script("G4 S30\n" + "G1 X50\n" * 20)
        self.engine.cancel_queue()
        self.ready()
        self.assertEqual(self.engine.position[0], 20)

    def test_settings_are_checked(self):
        with self.assertRaises(PrinterError):
            self.engine.update_settings({"nonsense": 1})
        with self.assertRaises(PrinterError):
            self.engine.update_settings({"bed": [250, 250]})
        self.engine.update_settings({"bed": [210, 210, 200]})
        self.assertEqual(self.engine.settings["bed"], [210, 210, 200])


class JamTest(PrinterTestCase):
    """A jam in the middle of a print holds up every queue."""

    fail_loads = (2,)

    def test_print_goes_on_after_a_jam(self):
        self.engine.load("square.gcode", SQUARE)
        self.engine.start()
        until(lambda: self.engine.prompt, "prompt", 20)
        self.assertEqual(self.engine.mmu["phase"], "error")
        self.assertEqual(self.engine.prompt, {"text": "Load failed", "buttons": ["Continue"]})
        time.sleep(0.2)
        self.assertEqual(self.engine.job["state"], "printing")
        self.engine.answer(0)
        self.job("done")


class ServerTest(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        web = os.path.join(self.folder.name, "web")
        os.mkdir(web)
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("hello")
        with open(os.path.join(self.folder.name, "secret"), "w") as f:
            f.write("secret")
        engine = Engine(profile(), os.path.join(self.folder.name, "settings.json"))
        self.server = Server(engine, web, os.path.join(self.folder.name, "files"))
        port = await self.server.start(0)
        self.addAsyncCleanup(self.server.stop)
        self.url = f"http://127.0.0.1:{port}"
        self.http = aiohttp.ClientSession()
        self.addAsyncCleanup(self.http.close)

    async def test_only_its_own_page_may_talk_to_it(self):
        for headers in ({"Origin": "http://evil.example"}, {"Host": "evil.example"}):
            with self.assertRaises(aiohttp.WSServerHandshakeError):
                await self.http.ws_connect(self.url + "/ws", headers=headers)
        async with self.http.post(self.url + "/api/upload?name=a.gcode", data="G28") as r:
            self.assertEqual(r.status, 403)

    async def test_files(self):
        async with self.http.get(self.url) as r:
            self.assertEqual(await r.text(), "hello")
        async with self.http.get(self.url + "/%2e%2e/secret") as r:
            self.assertEqual(r.status, 404)
        self.assertEqual(safe_name("..\\..\\a b.gcode"), "a b.gcode")

    async def test_upload_and_open(self):
        ws = await self.http.ws_connect(self.url + "/ws", headers={"Origin": self.url})
        first = [(await ws.receive_json())["type"] for _ in range(7)]
        self.assertEqual(first, ["settings", "ports", "files", "history", "log", "state", "job"])
        async with self.http.post(self.url + "/api/upload?name=a.gcode", data=SQUARE,
                                  headers={"Origin": self.url}) as r:
            self.assertEqual(r.status, 200)
        async with self.http.get(self.url + "/api/toolpath") as r:
            self.assertEqual(len(await r.read()), 4 + 4 * 29 + 4 + 84 + 28)
        await ws.send_json({"do": "unload"})
        await ws.send_json({"do": "open", "folder": "recent", "name": "a.gcode"})
        await ws.send_json({"do": "open", "folder": "recent", "name": "../settings.json"})
        await ws.send_json({"do": "close"})
        alerts = []
        while len(alerts) < 2:
            message = await asyncio.wait_for(ws.receive_json(), 5)
            if message["type"] == "alert":
                alerts.append(message["data"]["text"])
        self.assertEqual(sorted(alerts), ["../settings.json is no longer there.", "Unknown action: close"])
        self.assertEqual(self.server.engine.job["name"], "a.gcode")
        await ws.close()


if __name__ == "__main__":
    unittest.main()
