// The print on its own, one layer at a time from above, or in 3D up to a layer

import { fetchPath, readPath, countBefore } from './path.js';
import { Track } from './track.js';

const STRAND = 0.36;          // (mm) A little thin, so that lines side by side stay apart
const ACTIVE = ['printing', 'paused', 'stopping'];

// Dark filament would vanish against the bed
function visible(color) {
  const c = [1, 3, 5].map(i => parseInt(color.slice(i, i + 2), 16));
  const light = (0.3 * c[0] + 0.6 * c[1] + 0.1 * c[2]) / 255;
  const mix = Math.max(0, 0.45 - light);
  return toWhite(c, mix);
}
const toWhite = (c, mix) => `rgb(${c.map(v => Math.round(v + (255 - v) * mix)).join(', ')})`;
const lighter = color => toWhite(color.match(/\d+/g).map(Number), 0.45);      // Still to print

// Segment numbers sorted by layer. Those of layer n are from starts[n] to starts[n + 1].
function group(layerOf, layers) {
  const starts = new Uint32Array(layers + 1), order = new Uint32Array(layerOf.length);
  for (const layer of layerOf) starts[layer + 1]++;
  for (let i = 0; i < layers; i++) starts[i + 1] += starts[i];
  const next = starts.slice();
  layerOf.forEach((layer, i) => { order[next[layer]++] = i; });
  return layer => order.subarray(starts[layer], starts[layer + 1]);
}

class LayerView {
  constructor(root) {
    this.root = root;
    this.canvas = root.querySelector('canvas');
    this.pen = this.canvas.getContext('2d');
    const part = name => root.querySelector(`[data-part=${name}]`);
    this.parts = Object.fromEntries(
      ['slider', 'layer', 'up', 'down', 'pointer', 'empty', 'controls', 'travel', 'print', 'bed', 'flat', 'solid', 'space', 'legend', 'spin', 'auto', 'play', 'manual',
        'player', 'pause', 'how', 'speed', 'looks', 'which', 'paint'].map(n => [n, part(n)]));
    this.bed = [250, 250];
    this.colors = [];
    this.path = this.state = null;
    this.layer = 0;
    this.active = false;
    this.mode = 'auto';                                // or 'play' or 'manual'
    this.at = this.held = 0;                           // Of the player, in layers or mm

    const p = this.parts;
    p.slider.oninput = () => this.choose(+p.slider.value);
    p.up.onclick = () => this.choose(this.layer + 1);
    p.down.onclick = () => this.choose(this.layer - 1);
    for (const mode of ['auto', 'play', 'manual']) p[mode].onclick = () => this.setMode(mode);
    p.pause.onclick = () => this.setPaused(!this.paused);
    p.how.onchange = () => { this.seek(this.layer); this.update(); };
    p.which.onchange = () => this.redraw();
    p.paint.onchange = () => { this.fillSpace(); this.redraw(); };
    p.spin.onchange = () => {
      this.space.controls.autoRotate = p.spin.checked;
      this.run();
    };
    p.travel.onchange = () => this.redraw();
    p.flat.onclick = () => this.setSolid(false);
    p.solid.onclick = () => this.setSolid(true);
    p.print.onclick = () => this.fit(true);
    p.bed.onclick = () => this.fit(false);

    const canvas = this.canvas;
    canvas.parentElement.addEventListener('wheel', event => {
      if (!event.shiftKey) return;
      event.preventDefault();
      event.stopPropagation();
      this.choose(this.layer - Math.sign(event.deltaY || event.deltaX));    // Shift swaps them
    }, { passive: false, capture: true });
    canvas.addEventListener('wheel', event => {
      event.preventDefault();
      const turn = event.deltaY;
      const before = this.scale;
      this.scale = Math.min(400, Math.max(0.4, before * Math.exp(-turn * 0.0015)));
      const ratio = this.scale / before;
      this.x = event.offsetX - (event.offsetX - this.x) * ratio;
      this.y = event.offsetY - (event.offsetY - this.y) * ratio;
      this.redraw();
    }, { passive: false });
    canvas.onpointerdown = event => canvas.setPointerCapture(event.pointerId);
    canvas.onpointermove = event => {
      if (canvas.hasPointerCapture(event.pointerId)) {
        this.x += event.movementX;
        this.y += event.movementY;
        this.redraw();
      }
      const x = (event.offsetX - this.x) / this.scale, y = (this.y - event.offsetY) / this.scale;
      p.pointer.textContent = `X ${x.toFixed(1)}  Y ${y.toFixed(1)}`;
    };
    canvas.onpointerleave = () => { p.pointer.textContent = ''; };
    canvas.ondblclick = () => this.fit(true);

    this.resizer = new ResizeObserver(() => this.resize());
    this.resizer.observe(canvas.parentElement);
    this.resize();
    this.fit(false);
  }

  resize() {
    const { clientWidth: w, clientHeight: h } = this.canvas.parentElement;
    const ratio = devicePixelRatio;
    if (this.width) {                                  // Keep the middle in the middle
      this.x += (w - this.width) / 2;
      this.y += (h - this.height) / 2;
    }
    Object.assign(this, { width: w, height: h, ratio });
    this.canvas.width = Math.round(w * ratio);
    this.canvas.height = Math.round(h * ratio);
    this.space?.resize(w, h);
    this.redraw();
  }

  fit(print) {
    let [x0, y0, x1, y1] = [0, 0, ...this.bed];
    if (print && this.path) [x0, y0, x1, y1] = this.path.box;
    if (this.solid) {
      this.space.fit([x0, y0, x1, y1], print && this.path ? this.path.heights.at(-1) : 0);
      return this.redraw();
    }
    const width = Math.max(x1 - x0, 5), height = Math.max(y1 - y0, 5);
    const roomX = Math.max(50, this.width - 130), roomY = Math.max(50, this.height - 150);
    this.scale = Math.min(roomX / width, roomY / height);
    this.x = (this.width - 60) / 2 - (x0 + x1) / 2 * this.scale;
    this.y = this.height / 2 + 20 + (y0 + y1) / 2 * this.scale;
    this.redraw();
  }

  setPath(buffer) {
    const path = buffer && readPath(buffer);
    this.path = path?.count ? path : null;
    this.parts.empty.hidden = !!this.path;
    this.parts.empty.textContent = path ? 'Nothing in this file extrudes, so there are no layers to show.'
      : 'Open a G-code file to see its layers.';
    this.parts.controls.hidden = !this.path;
    if (this.path) {
      const { count, points, lines, travelLines } = path;
      const box = path.box = [Infinity, Infinity, -Infinity, -Infinity];
      const known = new Set();
      for (let i = 0; i < points.length; i += 3) {
        known.add(points[i + 2]);
        box[0] = Math.min(box[0], points[i]);
        box[1] = Math.min(box[1], points[i + 1]);
        box[2] = Math.max(box[2], points[i]);
        box[3] = Math.max(box[3], points[i + 1]);
      }
      path.heights = [...known].sort((a, b) => a - b);
      const number = new Map(path.heights.map((z, i) => [z, i]));
      path.layerOf = Uint32Array.from({ length: count }, (_, i) => number.get(points[i * 6 + 2]));
      path.strands = group(path.layerOf, path.heights.length);
      // A travel belongs to the layer it leads to
      let next = 0;
      path.moves = group(Uint32Array.from(travelLines, line => {
        while (next < count - 1 && lines[next] < line) next++;
        return path.layerOf[next];
      }), path.heights.length);
      this.parts.slider.max = path.heights.length - 1;
      // How far the nozzle has gone at the end of each segment
      path.far = new Float64Array(count);
      for (let i = 0, far = 0; i < count; i++)
        path.far[i] = far += Math.hypot(points[i * 6 + 3] - points[i * 6], points[i * 6 + 4] - points[i * 6 + 1]);
      path.track = new Track(path);
      this.markMode('auto');
      this.layer = this.solid ? path.heights.length - 1 : 0;
      if (this.space) this.fillSpace();
      this.fit(true);
    } else this.space?.clear();
    this.update();
  }

  setState(state) {
    this.state = state;
    if (this.active) this.update();
  }

  // The 3D view costs graphics memory, so it starts when first asked for
  async setSolid(solid) {
    const p = this.parts;
    if (solid && !this.space) {
      p.solid.disabled = true;
      try {
        const { Layers3D } = await import('./layers3d.js');
        this.space = new Layers3D(p.space, () => this.redraw());
      } catch (error) {
        p.solid.title = `3D can't start: ${error.message}`;
        return;
      }
      p.solid.disabled = false;
      this.space.resize(this.width, this.height);
      this.space.setBed(this.bed);
      this.fillSpace();
    }
    const first = solid && !this.space.placed;
    this.solid = solid;
    p.flat.setAttribute('aria-pressed', !solid);
    p.solid.setAttribute('aria-pressed', solid);
    p.space.hidden = p.looks.hidden = p.spin.parentElement.hidden = !solid;
    this.canvas.hidden = solid;
    p.pointer.textContent = '';
    // Start with the whole print in 3D, and its first layer from above
    if (this.path && this.mode === 'auto') this.layer = solid ? this.path.heights.length - 1 : 0;
    if (first) this.fit(!!this.path);
    this.update();
    this.run();
  }

  fillSpace() {
    this.space.setPath(this.path, this.colors, this.parts.paint.value === 'height');
  }

  // ------------------------------------------- Auto, Play and Manual

  markMode(mode) {
    this.mode = mode;
    for (const name of ['auto', 'play', 'manual']) this.parts[name].setAttribute('aria-pressed', name === mode);
    this.parts.player.hidden = mode !== 'play';
  }

  setMode(mode) {
    const from = this.mode;
    this.markMode(mode);
    if (!this.path) return;
    const last = this.path.heights.length - 1;
    if (mode === 'play' && from !== 'play') {
      this.seek(from === 'manual' && this.layer < last ? this.layer : 0);
      this.setPaused(false);
    }
    if (mode === 'auto' && !this.printing) this.layer = this.solid ? last : 0;
    this.update();
  }

  setPaused(paused) {
    this.paused = paused;
    this.parts.pause.textContent = paused ? '►' : '❚❚';
    this.parts.pause.setAttribute('aria-label', paused ? 'Play' : 'Pause');
    this.run();
  }

  // A layer picked by hand stays, unless the player is on: then it goes on from there
  choose(layer) {
    if (!this.path) return;
    layer = Math.max(0, Math.min(this.path.heights.length - 1, layer));
    if (this.mode === 'play') this.seek(layer);
    else {
      this.markMode('manual');
      this.layer = layer;
    }
    this.update();
  }

  // Put the player at the start of a layer
  seek(layer) {
    const { strands, far } = this.path;
    const first = strands(layer)[0];
    this.at = this.parts.how.value === 'layers' ? layer : first ? far[first - 1] : 0;
    this.held = 0;
  }

  // All of a print takes about 20 s layer by layer, or 90 s move by move
  advance(seconds) {
    const { heights, far } = this.path, layers = this.parts.how.value === 'layers';
    const end = layers ? heights.length : far.at(-1);
    const pace = layers ? Math.max(1.5, end / 20) : end / 90;
    this.at = Math.min(end, this.at + seconds * pace * this.parts.speed.value);
    if (this.at < end) return;
    this.held += seconds;                              // Look at it for a moment, then again
    if (this.held > 2) this.at = this.held = 0;
  }

  // Runs only while something moves by itself
  run() {
    if (this.running) return;
    let before = performance.now();
    const step = now => {
      const playing = this.mode === 'play' && !this.paused && this.path;
      const spinning = this.solid && this.parts.spin.checked;
      const following = this.mode === 'auto' && this.path && this.state?.job?.state === 'printing';
      this.running = this.active && (playing || spinning || following) ? requestAnimationFrame(step) : 0;
      if (!this.running) return;
      const seconds = Math.min(0.1, Math.max(0, now - before) / 1000);
      before = now;
      if (spinning) this.space.controls.update(seconds);
      this.tracking = following && this.path.track.advance(this.state.job.index, this.state.speed || 100, seconds);
      if (playing) this.advance(seconds);
      if (playing || following) this.update();
    };
    this.running = requestAnimationFrame(step);
  }

  show(layer) {
    const { heights } = this.path, p = this.parts;
    this.layer = Math.max(0, Math.min(heights.length - 1, layer));
    p.slider.value = this.layer;
    p.layer.textContent = `Layer ${this.layer + 1} of ${heights.length} · ${heights[this.layer].toFixed(2)} mm`;
    p.slider.setAttribute('aria-valuetext', p.layer.textContent);
    p.up.disabled = this.layer === heights.length - 1;
    p.down.disabled = this.layer === 0;
    this.redraw();
  }

  update() {
    const job = this.state?.job, before = this.printing;
    this.printing = ACTIVE.includes(job?.state);
    if (this.printing && !before) this.markMode('auto');       // A print has started
    if (!this.path) return this.redraw();
    if (this.printing && this.active) this.run();
    else this.tracking = false;
    const { lines, points, layerOf, far, heights } = this.path;
    // All of it is in full colour, except what a started print hasn't reached
    this.sent = this.printing || job?.state === 'stopped' ? job.index : Infinity;
    let layer = this.layer;
    this.point = null;
    if (this.mode === 'play' && this.parts.how.value === 'layers') {
      this.sent = Infinity;
      layer = Math.floor(this.at);
    } else if (this.mode === 'play') {
      const i = Math.min(countBefore(far, this.at), far.length - 1), p = i * 6;
      const length = far[i] - (i ? far[i - 1] : 0), part = length ? 1 - (far[i] - this.at) / length : 1;
      this.sent = this.at >= far.at(-1) ? 1e9 : lines[i];
      layer = layerOf[i];
      this.point = [0, 1, 2].map(axis => points[p + axis] + (points[p + 3 + axis] - points[p + axis]) * part);
    } else if (this.mode === 'auto' && this.printing) {
      if (this.tracking) {
        this.sent = this.path.track.line;
        this.point = this.path.track.point;
      }
      layer = layerOf[Math.max(0, countBefore(lines, this.sent) - 1)];
    }
    this.parts.legend.hidden = this.sent === Infinity;
    this.show(Math.min(layer, heights.length - 1));
  }

  redraw() {
    if (!this.active || this.waiting) return;
    this.waiting = requestAnimationFrame(() => {
      this.waiting = 0;
      this.draw();
    });
  }

  draw() {
    const { pen, ratio, path, scale, bed } = this;
    const s = this.state, 
      position = this.point || this.mode === 'play' ? this.point : s?.connection === 'online' && s.positionKnown ? s.position : null;
    if (this.solid) {
      this.space.show(this.layer, this.sent, {
        capped: this.mode === 'play' ? this.parts.how.value === 'layers' : this.mode === 'manual' || !this.printing,
        which: this.parts.which.value,
        travel: this.parts.travel.checked,
      });
      return this.space.render(position);
    }
    pen.setTransform(ratio, 0, 0, ratio, 0, 0);
    pen.clearRect(0, 0, this.width, this.height);
    pen.setTransform(ratio * scale, 0, 0, -ratio * scale, ratio * this.x, ratio * this.y);   // Now in mm
    pen.lineCap = pen.lineJoin = 'round';

    pen.fillStyle = '#20262e';
    pen.fillRect(0, 0, ...bed);
    for (const [step, color] of [[10, '#2a313b'], [50, '#3b4552']]) {
      if (step * scale < 6) continue;
      pen.beginPath();
      for (let x = 0; x <= bed[0]; x += step) { pen.moveTo(x, 0); pen.lineTo(x, bed[1]); }
      for (let y = 0; y <= bed[1]; y += step) { pen.moveTo(0, y); pen.lineTo(bed[0], y); }
      pen.strokeStyle = color;
      pen.lineWidth = 1 / scale;
      pen.stroke();
    }
    pen.lineWidth = 1.5 / scale;
    pen.strokeStyle = '#56616f';
    pen.strokeRect(0, 0, ...bed);
    if (!path) return;

    pen.lineWidth = Math.max(STRAND, 1 / scale);
    if (this.layer > 0) {
      pen.globalAlpha = 0.16;
      this.trace(path.points, 6, 3, path.strands(this.layer - 1), '#9fb4d0');
    }
    const now = path.strands(this.layer), lots = new Map();
    for (const i of now) {
      const key = path.lanes[i] * 2 + (path.lines[i] < this.sent);
      if (!lots.has(key)) lots.set(key, []);
      lots.get(key).push(i);
    }
    for (const [key, list] of [...lots].sort((a, b) => a[0] % 2 - b[0] % 2)) {
      const color = this.colors[key >> 1] || 'rgb(204, 204, 204)';
      pen.globalAlpha = key % 2 ? 1 : 0.35;
      this.trace(path.points, 6, 3, list, key % 2 ? color : lighter(color));
    }
    pen.globalAlpha = 1;
    if (this.parts.travel.checked) {
      pen.lineWidth = 1 / scale;
      this.trace(path.travels, 6, 3, path.moves(this.layer), '#4fc3d9');
    }
    if (position) {
      pen.beginPath();
      pen.arc(position[0], position[1], 6 / scale, 0, 7);
      pen.lineWidth = 2 / scale;
      pen.strokeStyle = '#ffffff';
      pen.stroke();
    }
  }

  // `size` numbers per segment, its end `end` after its start
  trace(points, size, end, list, color) {
    const pen = this.pen;
    let x, y;
    pen.beginPath();
    for (const i of list) {
      const at = i * size;
      if (points[at] === points[at + end] && points[at + 1] === points[at + end + 1]) continue;   // Only Z
      if (points[at] !== x || points[at + 1] !== y) pen.moveTo(points[at], points[at + 1]);
      pen.lineTo(x = points[at + end], y = points[at + end + 1]);
    }
    pen.strokeStyle = color;
    pen.stroke();
  }
}

let view, wanted;

export function create(root) {
  view = globalThis.stingerLayers = new LayerView(root);
}
export function setActive(active) {
  view.active = active;
  if (!active) return;
  view.update();
  view.run();
}
export const setStateText = text => view.setState(JSON.parse(text));
export function setLanes(colors) {
  colors = colors.map(visible);
  if (colors.join() === view.colors.join()) return;
  view.colors = colors;
  if (view.space) view.fillSpace();
  view.redraw();
}
export function setBed(size) {
  view.bed = size.slice(0, 2);
  view.space?.setBed(view.bed);
  if (!view.path) view.fit(false);
  view.redraw();
}
export async function loadPath(id) {
  wanted = id;
  const buffer = id === null ? null : await fetchPath(id);
  if (wanted === id) view.setPath(buffer);
}
export function dispose() {
  view.resizer.disconnect();
  view.active = false;
  cancelAnimationFrame(view.waiting);
  view.space?.dispose();
}
