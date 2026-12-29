"""Local web server: serves the UI and connects it to the engine.

Commands arrive on a WebSocket as {"do": action, ...arguments}, and events
leave as {"type": kind, "data": ...}. It moves and heats a machine, so it
only listens on this computer and only talks to its own page.
"""

import asyncio
import json
import logging
import os
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from aiohttp import WSMsgType, web
from serial.tools import list_ports

from .engine import PrinterError

STATE_INTERVAL = 0.1            # (s)
MAX_UPLOAD = 512 * 1024 * 1024
KEEP_FILES = 20
GCODE = (".gcode", ".gco", ".g", ".nc")

ACTIONS = {"connect", "disconnect", "reset", "start", "pause", "resume", "stop", "unload",
           "jog", "move_to", "home", "motors_off", "extrude", "heat", "tune", "send",
           "run_script", "cancel_queue",
           "mmu_load", "mmu_unload", "mmu_mark", "mmu_press", "mmu_feed",
           "mmu_configure", "level", "save_eeprom", "update_settings"}
URGENT = {"emergency_stop", "answer"}   # Never wait for another action


def safe_name(name):
    name = re.sub(r'[^\w\s.()+-]', "_", os.path.basename(name.replace("\\", "/"))).strip(" .")
    return name[-120:] or "print.gcode"


class Server:

    def __init__(self, engine, web_root, files_dir, extra_ports=()):
        self.engine = engine
        self.web_root = web_root
        self.files_dir = files_dir
        self.extra_ports = list(extra_ports)
        self.clients = set()
        self.log = []
        self.loop = None
        self.port = None
        self.runner = None
        self.worker = ThreadPoolExecutor(1, "action")
        self.urgent = ThreadPoolExecutor(2, "urgent")
        engine.notify = self._notify

    # ------------------------------------------------------------ Lifecycle

    async def start(self, port):
        self.loop = asyncio.get_running_loop()
        app = web.Application(middlewares=[self._local_only], client_max_size=MAX_UPLOAD)
        app.router.add_get("/ws", self._socket)
        app.router.add_get("/api/toolpath", self._toolpath)
        app.router.add_post("/api/upload", self._upload)
        app.router.add_post("/api/check", self._check)
        app.router.add_get("/{path:.*}", self._static)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", port)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        self.ticker = asyncio.create_task(self._tick())
        return self.port

    async def stop(self):
        self.ticker.cancel()
        for ws in list(self.clients):
            await ws.close()
        await self.loop.run_in_executor(self.urgent, self.engine.close)
        await self.runner.cleanup()

    @web.middleware
    async def _local_only(self, request, handler):
        """Keep other web sites open in the browser from driving the printer."""
        hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        origin = request.headers.get("Origin")
        if request.host not in hosts or (origin and origin not in {"http://" + h for h in hosts}):
            raise web.HTTPForbidden()
        if request.method == "POST" and not origin:
            raise web.HTTPForbidden()
        return await handler(request)

    # ---------------------------------------------------------------- HTTP

    async def _static(self, request):
        path = request.match_info["path"] or "index.html"
        root = os.path.realpath(self.web_root)
        full = os.path.realpath(os.path.join(root, path))
        if os.path.commonpath((root, full)) != root or not os.path.isfile(full):
            raise web.HTTPNotFound()
        response = web.FileResponse(full)
        response.headers["Cache-Control"] = "no-cache"
        kinds = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
                 ".html": "text/html", ".json": "application/json", ".svg": "image/svg+xml",
                 ".wasm": "application/wasm", ".glb": "model/gltf-binary"}
        # Windows may have a wrong type for .js in its registry
        response.content_type = kinds.get(os.path.splitext(full)[1], "application/octet-stream")
        return response

    async def _toolpath(self, request):
        path = self.engine.toolpath
        if not path:
            raise web.HTTPNotFound()
        data = await self.loop.run_in_executor(None, path.pack)
        return web.Response(body=data, content_type="application/octet-stream",
                            headers={"Cache-Control": "no-store"})

    async def _check(self, request):
        return web.json_response(self.engine.check_script(await request.text()))

    async def _upload(self, request):
        name = safe_name(urllib.parse.unquote(request.query.get("name", "")))
        if not name.lower().endswith(GCODE):
            return web.json_response({"error": "That isn't a G-code file."}, status=400)
        data = await request.read()

        def store():
            text = data.decode("utf-8", "replace")
            self.engine.load(name, text)
            os.makedirs(self.files_dir, exist_ok=True)
            with open(os.path.join(self.files_dir, name), "wb") as f:
                f.write(data)
            for old in self._files(self.files_dir)[KEEP_FILES:]:
                os.remove(os.path.join(self.files_dir, old))

        try:
            await self.loop.run_in_executor(self.worker, store)
        except PrinterError as e:
            return web.json_response({"error": str(e)}, status=409)
        self._broadcast("files", self._listing())
        return web.json_response({"ok": True})

    @staticmethod
    def _files(folder):
        """G-code files in a folder, newest first."""
        try:
            entries = [e for e in os.scandir(folder)
                       if e.is_file() and e.name.lower().endswith(GCODE)]
        except OSError:
            return []
        return [e.name for e in sorted(entries, key=lambda e: -e.stat().st_mtime)]

    def _listing(self):
        return {"recent": self._files(self.files_dir),
                "tests": sorted(self._files(self.engine.settings["test_dir"]))}

    def _open_file(self, folder, name):
        if folder not in ("recent", "tests"):
            raise PrinterError("Unknown folder.")
        if name not in self._listing()[folder]:
            raise PrinterError(f"{name} is no longer there.")
        where = self.files_dir if folder == "recent" else self.engine.settings["test_dir"]
        path = os.path.join(where, name)
        with open(path, encoding="utf-8", errors="replace") as f:
            self.engine.load(name, f.read())
        if folder == "recent":
            os.utime(path)

    def _ports(self):
        ports = [{"name": p.device, "about": p.description or ""}
                 for p in sorted(list_ports.comports(), key=lambda p: p.device)]
        return self.extra_ports + ports

    # ----------------------------------------------------------- WebSocket

    async def _socket(self, request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20)
        await ws.prepare(request)
        engine = self.engine
        ports = await self.loop.run_in_executor(None, self._ports)
        for kind, data in (("settings", engine.settings), ("ports", ports),
                           ("files", self._listing()), ("history", list(engine.history)),
                           ("log", list(engine.console)), ("state", engine.snapshot()),
                           ("job", engine.job_serial if engine.job else None)):
            await ws.send_str(json.dumps({"type": kind, "data": data}))
        self.clients.add(ws)
        try:
            async for message in ws:
                if message.type == WSMsgType.TEXT:
                    asyncio.ensure_future(self._command(ws, message.data))
        finally:
            self.clients.discard(ws)
        return ws

    async def _command(self, ws, text):
        try:
            args = json.loads(text)
            action = args.pop("do")
            if action == "ports":
                self._broadcast("ports", await self.loop.run_in_executor(None, self._ports))
                return
            if action == "open":
                run, pool = self._open_file, self.worker
            elif action in ACTIONS:
                run, pool = getattr(self.engine, action), self.worker
            elif action in URGENT:
                run, pool = getattr(self.engine, action), self.urgent
            else:
                raise PrinterError(f"Unknown action: {action}")
            if action == "update_settings":
                args = {"changes": args}
            await self.loop.run_in_executor(pool, lambda: run(**args))
            if action in ("open", "update_settings"):
                self._broadcast("files", self._listing())
        except PrinterError as e:
            self.engine.alert(str(e), "warning")
        except (KeyError, TypeError, ValueError, OSError) as e:
            logging.exception("Bad command: %s", text)
            self.engine.alert(f"That didn't work: {e}")

    # -------------------------------------------------------------- Events

    def _notify(self, kind, data):
        """Called by the engine, from any thread."""
        if not self.loop or self.loop.is_closed():
            return
        if kind == "log":
            self.log.append(data)       # Sent in batches by _tick()
            return
        text = json.dumps({"type": kind, "data": data})
        self.loop.call_soon_threadsafe(self._send_all, text)

    def _broadcast(self, kind, data):
        self._send_all(json.dumps({"type": kind, "data": data}))

    def _send_all(self, text):
        for ws in list(self.clients):
            asyncio.ensure_future(self._send(ws, text))

    async def _send(self, ws, text):
        try:
            await ws.send_str(text)
        except (ConnectionError, RuntimeError):
            self.clients.discard(ws)

    async def _tick(self):
        last = None
        while True:
            await asyncio.sleep(STATE_INTERVAL)
            try:
                lines, self.log = self.log, []
                if lines:
                    self._broadcast("log", lines[-300:])
                text = json.dumps({"type": "state", "data": self.engine.snapshot()})
                if text != last:
                    last = text
                    self._send_all(text)
            except Exception:
                logging.exception("Can't send the state")
