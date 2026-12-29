// Where the nozzle is during a print. The printer only says which line was
// sent last, ten times a second, so this runs along the path at the speed of
// each move and stays a little behind that line, as the printer does.

import { countBefore } from './path.js';

const BEHIND = 0.4;           // (s) The moves the printer holds on to
const settle = (value, target, rate, dt) => target + (value - target) * Math.exp(-rate * dt);

export class Track {
  constructor({ count, points, lines, feeds, travels, travelLines, travelFeeds }) {
    const total = count + travelLines.length;
    this.points = new Float32Array(total * 6);
    this.lines = new Uint32Array(total);
    this.end = new Float64Array(total);        // (s) When each move is done
    this.done = new Uint32Array(total);        // Segments extruded before each move
    this.segment = new Int32Array(total);      // The one it extrudes, or -1
    let time = 0;
    for (let i = 0, a = 0, b = 0; i < total; i++) {
      const extrudes = b >= travelLines.length || (a < count && lines[a] <= travelLines[b]);
      const [from, n, feed] = extrudes ? [points, a, feeds[a]] : [travels, b, travelFeeds[b]];
      const move = from.subarray(n * 6, n * 6 + 6);
      this.points.set(move, i * 6);
      this.lines[i] = extrudes ? lines[a] : travelLines[b];
      this.done[i] = a;
      this.segment[i] = extrudes ? a : -1;
      this.end[i] = time += Math.hypot(move[3] - move[0], move[4] - move[1], move[5] - move[2]) / Math.max(feed / 60, 1);
      if (extrudes) a++; else b++;
    }
    this.time = this.rate = 0;
  }

  // Go on for dt seconds. Returns whether the print has moved at all yet.
  advance(index, speed, dt) {
    const sent = countBefore(this.lines, index);
    if (!sent) {
      this.time = 0;
      return false;
    }
    const target = this.end[sent - 1];
    if (this.time > target || target - this.time > 30) this.time = Math.max(0, target - BEHIND);
    const behind = target - this.time;
    this.rate = settle(this.rate, Math.min(1, behind / BEHIND) + Math.max(0, behind - 3) * 0.3, 8, dt);
    this.time = Math.min(target, this.time + this.rate * speed / 100 * dt);

    const i = Math.min(countBefore(this.end, this.time), sent - 1), p = i * 6;
    const start = i ? this.end[i - 1] : 0, length = this.end[i] - start;
    const part = length > 0 ? Math.min(1, (this.time - start) / length) : 1;
    this.point = [0, 1, 2].map(axis => this.points[p + axis] + (this.points[p + 3 + axis] - this.points[p + axis]) * part);
    this.line = this.lines[i];
    this.extruded = this.done[i];              // Whole segments
    this.current = this.segment[i];            // And the one that's growing
    return true;
  }
}
