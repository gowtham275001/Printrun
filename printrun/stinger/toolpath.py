"""Extract what the 3D and layer views need from a parsed G-code file."""

import math
import re
import sys
from array import array

ARC_STEP = 1.0  # (mm) Length of the straight pieces that stand in for an arc

_tool = re.compile(r"^(?:M701\s+)?T(\d+)", re.I)
_estimate = re.compile(r"estimated printing time \(normal mode\)\s*=\s*(.+)", re.I)
_units = {"d": 86400, "h": 3600, "m": 60, "s": 1}


def _arc(x0, y0, x1, y1, i, j, clockwise):
    """Points after the start of an arc, including the end."""
    cx, cy = x0 + i, y0 + j
    radius = math.hypot(i, j)
    if not radius:
        return [(x1, y1)]
    start = math.atan2(y0 - cy, x0 - cx)
    sweep = math.atan2(y1 - cy, x1 - cx) - start
    if clockwise:
        while sweep >= -1e-9:
            sweep -= 2 * math.pi
    else:
        while sweep <= 1e-9:
            sweep += 2 * math.pi
    n = max(1, min(720, math.ceil(abs(sweep) * radius / ARC_STEP)))
    points = [(cx + radius * math.cos(start + sweep * k / n),
               cy + radius * math.sin(start + sweep * k / n))
              for k in range(1, n)]
    return points + [(x1, y1)]


class Toolpath:
    """Extruded segments of a GCode, with the line and MMU lane of each.

    Lines are numbered as in the print queue, so a segment has been sent
    once printcore.queueindex is past its line.
    """

    def __init__(self, gcode, lanes=4):
        self.points = array("f")    # x0 y0 z0 x1 y1 z1 per segment
        self.lines = array("I")
        self.lanes = array("B")
        self.feeds = array("f")     # (mm/min)
        self.travels = array("f")   # The same for moves without extruding
        self.travel_lines = array("I")
        self.travel_feeds = array("f")
        self.lanes_used = []
        self.layer_lines = []       # First extruding line of each layer
        self.estimate = None        # (s) From the slicer
        self.min = [math.inf] * 3
        self.max = [-math.inf] * 3
        lane = 0
        x = y = z = 0.0
        feed = 1500.0
        index = -1
        heights = set()
        for layer in gcode.all_layers:
            for line in layer:
                index += 1
                command = line.command
                if not line.is_move:
                    if command and (command[0] == "T" or command == "M701"):
                        match = _tool.match(line.raw.strip())
                        if match and int(match.group(1)) < lanes:
                            lane = int(match.group(1))
                    elif self.estimate is None and line.raw.startswith(";"):
                        match = _estimate.search(line.raw)
                        if match:
                            self.estimate = sum(
                                int(n) * _units[u] for n, u in
                                re.findall(r"(\d+)\s*([dhms])", match.group(1)))
                    elif command == "G28":
                        x, y, z = (line.current_x or 0, line.current_y or 0,
                                   line.current_z or 0)
                    continue
                feed = line.f or feed
                nx, ny, nz = line.current_x, line.current_y, line.current_z
                if line.extruding and (nx != x or ny != y):
                    if command in ("G2", "G3") and (line.i or line.j):
                        path = _arc(x, y, nx, ny, line.i or 0, line.j or 0,
                                    command == "G2")
                    else:
                        path = ((nx, ny),)
                    if nz not in heights:
                        heights.add(nz)
                        self.layer_lines.append(index)
                    ax, ay = x, y
                    for bx, by in path:
                        self.points.extend((ax, ay, nz, bx, by, nz))
                        self.lines.append(index)
                        self.lanes.append(lane)
                        self.feeds.append(feed)
                        ax, ay = bx, by
                        self._grow(bx, by, nz)
                    self._grow(x, y, nz)
                    if lane not in self.lanes_used:
                        self.lanes_used.append(lane)
                elif nx != x or ny != y or nz != z:
                    self.travels.extend((x, y, z, nx, ny, nz))
                    self.travel_lines.append(index)
                    self.travel_feeds.append(feed)
                x, y, z = nx, ny, nz

    def _grow(self, *point):
        for axis, value in enumerate(point):
            if value < self.min[axis]:
                self.min[axis] = value
            if value > self.max[axis]:
                self.max[axis] = value

    @property
    def bounds(self):
        return [self.min, self.max] if self.lines else None

    def pack(self):
        """Little-endian count, points, line numbers and lanes of the segments,
        then count, points and line numbers of the travel moves, then the
        feedrates of both."""
        def little(values):
            if sys.byteorder == "big":
                values = array(values.typecode, values)
                values.byteswap()
            return values.tobytes()
        return b"".join((
            len(self.lines).to_bytes(4, "little"),
            little(self.points), little(self.lines), self.lanes.tobytes(),
            len(self.travel_lines).to_bytes(4, "little"),
            little(self.travels), little(self.travel_lines),
            little(self.feeds), little(self.travel_feeds)))
