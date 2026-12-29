#!/usr/bin/env python3

# This file is part of the Printrun suite.
#
# Printrun is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# Printrun is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with Printrun.  If not, see <http://www.gnu.org/licenses/>.
"""Print Controller: Printrun's print engine with a Blazor and three.js UI."""

import argparse
import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.join(HERE, "webui")
BUILT = os.path.join(PROJECT, "dist", "wwwroot")
BUNDLED = getattr(sys, "frozen", False)      # Made by bundle_stinger.py

try:
    import aiohttp  # NOQA
    import platformdirs
except ImportError as e:
    sys.exit(f"{e}. Run: python -m pip install -r requirements-stinger.txt")

from printrun.stinger.engine import Engine
from printrun.stinger.server import Server
from printrun.stinger.simulator import Simulator


def newest_source():
    newest = 0
    for folder, folders, files in os.walk(PROJECT):
        folders[:] = [f for f in folders if f not in ("bin", "obj", "dist", "model")
                      or folder.endswith("wwwroot")]
        newest = max([newest] + [os.path.getmtime(os.path.join(folder, f)) for f in files])
    return newest


def build(force=False):
    """Compile the UI if it's missing or older than its source."""
    if BUNDLED:
        return
    index = os.path.join(BUILT, "index.html")
    stamp = os.path.join(PROJECT, "dist", ".built")
    if not force and os.path.exists(index) and os.path.exists(stamp) \
            and os.path.getmtime(stamp) >= newest_source():
        return
    if not shutil.which("dotnet"):
        if os.path.exists(index):
            return
        sys.exit("The UI has to be built once, which needs the .NET 10 SDK: "
                 "https://dotnet.microsoft.com/download")
    print("Building the UI. This takes a minute, but only after a change...")
    shutil.rmtree(os.path.join(PROJECT, "dist"), ignore_errors=True)
    result = subprocess.run(["dotnet", "publish", PROJECT, "-c", "Release", "-nologo",
                             "-v", "quiet", "-o", os.path.join(PROJECT, "dist")])
    if result.returncode:
        sys.exit("The UI didn't build.")
    with open(stamp, "w"):
        pass


def open_window(url, engine):
    """Show the UI in its own window. False if that isn't possible."""
    try:
        import wx
        import wx.html2 as html2
    except ImportError:
        return False
    if sys.platform == "win32":              # Or the taskbar shows Python's icon
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("GZStudios.PrintController")
    app = wx.App(False)
    backend = html2.WebViewBackendEdge if sys.platform == "win32" else html2.WebViewBackendDefault
    if not html2.WebView.IsBackendAvailable(backend):
        return False
    frame = wx.Frame(None, title="Print Controller", size=(1500, 940))
    frame.SetBackgroundColour("#0e1013")
    frame.SetMinSize((1000, 640))
    frame.SetIcons(wx.IconBundle(os.path.join(HERE, "branding", "gz-studios.ico")))
    view = html2.WebView.New(frame, url=url, backend=backend)
    view.EnableContextMenu(False)

    def on_close(event):
        job = engine.job
        if job and job["state"] in ("printing", "paused") and event.CanVeto():
            answer = wx.MessageBox("Closing Print Controller ends the print, and leaves the heaters on.\n\n"
                                   "Close anyway?", "A print is running",
                                   wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING, frame)
            if answer != wx.YES:
                event.Veto()
                return
        event.Skip()

    frame.Bind(wx.EVT_CLOSE, on_close)
    frame.Maximize()
    frame.Show()
    app.MainLoop()
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="add a simulated printer")
    parser.add_argument("--browser", action="store_true", help="use the default browser instead of a window")
    parser.add_argument("--no-window", action="store_true", help="only run the server")
    parser.add_argument("--port", type=int, default=0, help="port of the local web server")
    parser.add_argument("--data-dir", help="where settings and recent files go")
    parser.add_argument("--build", action="store_true", help="rebuild the UI first")
    args = parser.parse_args()

    with open(os.path.join(HERE, "printrun", "stinger", "profile.json"), encoding="utf-8") as f:
        profile = json.load(f)
    # Keep what's tried on the simulator away from the settings of the real printer
    data = args.data_dir or (os.path.join(tempfile.gettempdir(), "stinger-demo") if args.demo
                             else os.path.join(platformdirs.user_config_dir("Printrun", "Printrun"), "Stinger"))
    if BUNDLED and sys.stderr is None:       # The bundle has no console
        os.makedirs(data, exist_ok=True)
        sys.stdout = sys.stderr = open(os.path.join(data, "stinger.log"), "w", encoding="utf-8", buffering=1)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    build(args.build)
    engine = Engine(profile, os.path.join(data, "settings.json"))
    ports = []
    if args.demo:
        simulator = Simulator(engine.settings["bed"])
        ports = [{"name": f"127.0.0.1:{simulator.port}", "about": "Simulated printer"}]
        engine.settings["port"] = ports[0]["name"]

    server = Server(engine, BUILT, os.path.join(data, "files"), ports)
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, name="web server", daemon=True)
    thread.start()
    port = asyncio.run_coroutine_threadsafe(server.start(args.port), loop).result()
    url = f"http://127.0.0.1:{port}/"
    print(f"Print Controller is running at {url}")
    try:
        if args.no_window or args.browser or not open_window(url, engine):
            if not args.no_window:
                webbrowser.open(url)
            print("Press Ctrl+C to quit.")
            threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        asyncio.run_coroutine_threadsafe(server.stop(), loop).result(10)
        loop.call_soon_threadsafe(loop.stop)


if __name__ == "__main__":
    main()
