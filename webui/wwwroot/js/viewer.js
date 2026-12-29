// The live 3D printer. World units are mm, with Z up as on the printer:
// see webui/model/build_model.py for how the model is laid out.

import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import { fetchPath, readPath, countBefore, raise } from './path.js';
import { MAX_SOLID, strandHeights, strandMatrix, strandMesh } from './strands.js';
import { Track } from './track.js';

const VIEWS = {               // Camera position and target
  printer: [[-420, -960, 520], [-15, 20, 75]],
  bed: [[40, -330, 230], [125, 0, 20]],
  nozzle: [[-95, -125, 34], [0, 0, 10]],     // Relative to the nozzle, and follows it
  mmu: [[-260, -150, 120], [-175, 22, -5]],
};
const CAM_LANES = [0, -33, -66, -100];     // Turn that presses each lane
const CAM_FREE = 50;                       // And one that presses none
const ARM_REST = -5 * Math.PI / 180;
const COLD = new THREE.Color(0x000000);

const settle = (value, target, rate, dt) => target + (value - target) * Math.exp(-rate * dt);

class Viewer {
  constructor(host) {
    this.host = host;
    this.state = null;
    this.lanes = [];
    this.nodes = {};
    this.at = new THREE.Vector3(125, 0, 40);   // Where the nozzle is drawn
    this.follow = false;
    this.path = null;
    this.lift = 0;                             // See raise() in path.js
    this.ghosts = true;
    this.apart = new THREE.Vector3();          // From the track, right after getting on it
    this.heat = [0, 0];
    this.feeding = 0;

    const renderer = this.renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFShadowMap;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.1;
    host.appendChild(renderer.domElement);

    const scene = this.scene = new THREE.Scene();
    scene.background = new THREE.Color(0x12151a);
    scene.fog = new THREE.Fog(0x12151a, 1500, 3400);
    const pmrem = new THREE.PMREMGenerator(renderer);
    scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
    scene.environmentIntensity = 0.55;

    this.camera = new THREE.PerspectiveCamera(36, 1, 4, 6000);
    this.camera.up.set(0, 0, 1);
    this.controls = new OrbitControls(this.camera, renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.maxPolarAngle = Math.PI * 0.52;
    this.controls.minDistance = 40;
    this.controls.maxDistance = 2200;
    this.controls.addEventListener('start', () => { this.flight = null; });

    const sun = new THREE.DirectionalLight(0xfff1e0, 2.6);
    sun.position.set(-260, -520, 760);
    sun.target.position.set(40, 0, 0);
    sun.castShadow = true;
    sun.shadow.mapSize.set(2048, 2048);
    Object.assign(sun.shadow.camera, { left: -680, right: 620, top: 620, bottom: -520, near: 100, far: 1900 });
    sun.shadow.bias = -0.0006;
    sun.shadow.normalBias = 1.2;
    scene.add(sun, sun.target);
    const rim = new THREE.DirectionalLight(0x7fa8ff, 0.9);
    rim.position.set(500, 700, 300);
    scene.add(rim);

    const floor = new THREE.Mesh(new THREE.CircleGeometry(2600, 64),
      new THREE.MeshStandardMaterial({ color: 0x1b1f25, roughness: 0.85, metalness: 0 }));
    floor.position.set(60, 0, -70);
    floor.receiveShadow = true;
    scene.add(floor);

    this.glow = new THREE.PointLight(0xff5a1a, 0, 160, 1.6);
    this.view('printer', true);

    this.resizer = new ResizeObserver(() => this.resize());
    this.resizer.observe(host);
    this.resize();
    this.clock = performance.now();
    renderer.setAnimationLoop(now => this.frame(now));
  }

  async load(url) {
    const gltf = await new GLTFLoader().loadAsync(url);
    const model = gltf.scene;
    const own = new Map();
    model.traverse(node => {
      this.nodes[node.name] = node;
      if (!node.isMesh) return;
      node.castShadow = node.receiveShadow = true;
      if (/^(heater_block|heatbed|nozzle)/.test(node.name)) {   // These glow
        node.material = node.material.clone();
        own.set(node.name, node.material);
      }
    });
    this.materials = own;
    this.scene.add(model);
    model.updateMatrixWorld(true);
    this.nodes.carriage.add(this.glow);
    this.glow.position.set(0, -14, 6);

    this.addBedSurface();
    this.addFilament();
    this.applyLanes();
    if (this.pendingPath) this.setPath(this.pendingPath);
    this.applyMesh();
  }

  addBedSurface() {
    const bed = this.nodes.bed;
    const size = this.bedSize || [250, 250];
    if (this.grid) bed.remove(this.grid);
    const points = [], strong = [];
    for (let x = 0; x <= size[0] + 0.01; x += 10) (x % 50 ? points : strong).push(x, 0, 0, x, size[1], 0);
    for (let y = 0; y <= size[1] + 0.01; y += 10) (y % 50 ? points : strong).push(0, y, 0, size[0], y, 0);
    this.grid = new THREE.Group();
    for (const [list, opacity] of [[points, 0.1], [strong, 0.28]]) {
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.Float32BufferAttribute(list, 3));
      this.grid.add(new THREE.LineSegments(geometry,
        new THREE.LineBasicMaterial({ color: 0xb8c4d6, transparent: true, opacity, depthWrite: false })));
    }
    this.grid.position.z = 0.15;
    bed.add(this.grid);
    // The model's bed is 250 x 250
    this.nodes.heatbed?.scale.set(size[0] / 250, size[1] / 250, 1);
  }

  // ------------------------------------------------------------- Filament

  worldOf(name) { return this.nodes[name].getWorldPosition(new THREE.Vector3()); }

  addFilament() {
    this.loaded = new THREE.MeshStandardMaterial({ roughness: 0.42 });
    this.sleeve = new THREE.MeshPhysicalMaterial({
      color: 0xe8f1fa, transparent: true, opacity: 0.32, roughness: 0.3, depthWrite: false });
    this.strands = [];
    const v = (x, y, z) => new THREE.Vector3(x, y, z);
    for (let lane = 0; lane < 4; lane++) {
      const material = new THREE.MeshStandardMaterial({ roughness: 0.42, metalness: 0 });
      const input = this.worldOf(`lane_${lane}_in`), out = this.worldOf(`lane_${lane}_out`);
      const hub = this.worldOf(`hub_in_${lane}`), middle = this.worldOf(`lane_${lane}_mid`);
      // Off the front of the spool, through the arm, to the parked tip
      const spool = this.worldOf(`spool_${lane}`), wound = 83;
      const wind = a => spool.clone().add(v(0, -wound * Math.cos(a), -wound * Math.sin(a)));
      this.tube([wind(0.5), wind(0.8), wind(1.05), input.clone().add(v((spool.x - input.x) * 0.12, 45, 2)),
        input, middle, out], 0.9, material, 64);
      const pack = this.nodes[`spool_pack_${lane}`];
      pack.material = new THREE.MeshStandardMaterial({ roughness: 0.42, metalness: 0 });
      const route = [out, out.clone().add(v(0, -30, -4)), hub.clone().add(v(0, 34, 6)), hub];
      const toHub = this.tube(route, 0.95, material, 24);
      this.tube(route, 2, this.sleeve, 24).castShadow = false;
      this.strands.push({ material, toHub, pack: pack.material });
    }
    this.bowden = {};
    this.drawBowden();
  }

  tube(points, radius, material, segments) {
    const mesh = new THREE.Mesh(
      new THREE.TubeGeometry(new THREE.CatmullRomCurve3(points, false, 'centripetal'), segments, radius, 6), material);
    mesh.castShadow = true;
    this.scene.add(mesh);
    return mesh;
  }

  // The tube from the hub to the extruder bends as the head moves
  drawBowden() {
    const from = this.worldOf('hub_out'), to = this.worldOf('filament_in');
    if (this.bowden.to?.distanceToSquared(to) < 0.6) return;
    this.bowden.to = to;
    // Out along the desk to the front, then up and over into the extruder
    const curve = new THREE.CatmullRomCurve3([from, from.clone().add(new THREE.Vector3(14, -50, 6)),
      new THREE.Vector3(from.x * 0.5 + to.x * 0.5 - 75, Math.min(-150, from.y + 10), to.z * 0.45),
      to.clone().add(new THREE.Vector3(-62, -46, 74)), to.clone().add(new THREE.Vector3(-12, -8, 62)), to],
      false, 'centripetal');
    for (const [name, radius, material] of [['core', 1.1, this.loaded], ['sleeve', 2.4, this.sleeve]]) {
      const geometry = new THREE.TubeGeometry(curve, 48, radius, 8);
      if (this.bowden[name]) {
        this.bowden[name].geometry.dispose();
        this.bowden[name].geometry = geometry;
      } else {
        this.bowden[name] = new THREE.Mesh(geometry, material);
        this.bowden[name].castShadow = name === 'sleeve';
        this.scene.add(this.bowden[name]);
      }
    }
    this.coreCount = this.bowden.core.geometry.index.count;
  }

  setLanes(colors) {
    this.lanes = colors.map(c => new THREE.Color(c));
    this.applyLanes();
  }

  applyLanes() {
    this.strands?.forEach((s, i) => {
      if (this.lanes[i]) for (const m of [s.material, s.pack]) m.color.copy(this.lanes[i]);
    });
    if (this.path) this.colorPath();
  }

  // ------------------------------------------------------------ The print

  setPath(buffer) {
    this.pendingPath = buffer;
    if (!this.nodes.bed) return;
    this.clearPath();
    this.pendingPath = buffer;
    if (!buffer) return;
    const data = readPath(buffer), { count, points } = data;
    if (!count) return;
    const path = this.path = { ...data, track: new Track(data), group: new THREE.Group(), shown: -1 };

    const heights = [...new Set(points.filter((_, i) => i % 6 === 2))].sort((a, b) => a - b);
    const ghost = new THREE.BufferGeometry();
    const vertices = new THREE.InterleavedBuffer(points, 3);
    ghost.setAttribute('position', new THREE.InterleavedBufferAttribute(vertices, 3, 0));
    path.ghost = new THREE.LineSegments(ghost, new THREE.LineBasicMaterial({
      color: 0x9fb4d0, transparent: true, opacity: count > 60000 ? 0.05 : 0.11, depthWrite: false }));
    path.ghost.visible = this.ghosts;
    path.group.add(path.ghost);
    this.lift = raise(heights[0]);
    path.tall = strandHeights(heights);
    // The strand coming out of the nozzle right now
    path.tip = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), new THREE.MeshStandardMaterial({ roughness: 0.5 }));
    path.tip.matrixAutoUpdate = path.tip.visible = false;
    path.group.add(path.tip);

    if (count <= MAX_SOLID) {
      path.solid = strandMesh(path, heights, new THREE.MeshStandardMaterial({ roughness: 0.5, metalness: 0 }));
      path.solid.castShadow = path.solid.receiveShadow = true;
      path.solid.count = 0;
    } else {
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.InterleavedBufferAttribute(vertices, 3, 0));
      path.solid = new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({ vertexColors: true }));
      geometry.setDrawRange(0, 0);
    }
    path.group.add(path.solid);
    path.group.position.z = this.lift + 0.2;
    this.nodes.bed.add(path.group);
    this.colorPath();
    this.showProgress();
  }

  colorPath() {
    const { solid, lanes, count } = this.path;
    const colors = this.lanes.map(c => c.toArray());
    const fallback = [0.8, 0.8, 0.8];
    if (solid.isInstancedMesh) {
      const data = new Float32Array(count * 3);
      for (let i = 0; i < count; i++) data.set(colors[lanes[i]] || fallback, i * 3);
      solid.instanceColor = new THREE.InstancedBufferAttribute(data, 3);
      solid.material.needsUpdate = true;
    } else {
      const data = new Float32Array(count * 6);
      for (let i = 0; i < count; i++) {
        const c = colors[lanes[i]] || fallback;
        data.set(c, i * 6);
        data.set(c, i * 6 + 3);
      }
      solid.geometry.setAttribute('color', new THREE.BufferAttribute(data, 3));
    }
  }

  clearPath() {
    if (!this.path) return;
    this.path.group.removeFromParent();
    this.path.group.traverse(o => { o.geometry?.dispose(); o.material?.dispose(); });
    if (this.path.solid.isInstancedMesh) this.path.solid.dispose();
    this.path = null;
    this.lift = 0;
  }

  setGhosts(visible) {
    this.ghosts = visible;
    if (this.path) this.path.ghost.visible = visible;
  }

  // Segments the nozzle has passed are solid, the rest is a ghost
  showProgress() {
    const path = this.path, job = this.state?.job;
    if (!path) return;
    let done = 0;
    if (job?.state === 'done') done = path.count;
    else if (this.tracking) done = path.track.extruded;
    else if (job && job.state !== 'ready') done = countBefore(path.lines, job.index);

    const { track, tip } = path;
    tip.visible = !!this.tracking && track.current >= 0;
    if (tip.visible) {
      const [x, y, z] = path.points.subarray(track.current * 6, track.current * 6 + 3);
      strandMatrix(tip.matrix, x, y, z, track.point[0], track.point[1], path.tall.get(z));
      tip.matrixWorldNeedsUpdate = true;
      tip.material.color.copy(this.lanes[path.lanes[track.current]] || new THREE.Color(0.8, 0.8, 0.8));
    }
    if (done === path.shown) return;
    path.shown = done;
    if (path.solid.isInstancedMesh) path.solid.count = done;
    else path.solid.geometry.setDrawRange(0, done * 2);
    path.ghost.geometry.setDrawRange(done * 2, (path.count - done) * 2);
  }

  // ------------------------------------------------------------- Bed mesh

  setMesh(rows, visible) {
    this.meshRows = visible ? rows : null;
    this.applyMesh();
  }

  applyMesh() {
    if (!this.nodes.bed) return;
    if (this.relief) {
      this.relief.removeFromParent();
      this.relief.geometry.dispose();
      this.relief.material.dispose();
      this.relief = null;
    }
    const rows = this.meshRows;
    if (!rows) return;
    const [w, d] = this.bedSize || [250, 250], n = 40, margin = 20;
    const values = rows.flat().filter(v => v !== null);
    const middle = (Math.min(...values) + Math.max(...values)) / 2;
    const half = Math.max(0.02, (Math.max(...values) - Math.min(...values)) / 2);
    const geometry = new THREE.PlaneGeometry(w - margin * 2, d - margin * 2, n, n);
    const position = geometry.attributes.position, colors = [];
    const low = new THREE.Color(0x2f7bff), flat = new THREE.Color(0xdfe5ec), high = new THREE.Color(0xff5a2a);
    const color = new THREE.Color();
    for (let i = 0; i < position.count; i++) {
      const u = (i % (n + 1)) / n * (rows[0].length - 1), v = (n - Math.floor(i / (n + 1))) / n * (rows.length - 1);
      const x = Math.min(Math.floor(u), rows[0].length - 2), y = Math.min(Math.floor(v), rows.length - 2);
      const fx = u - x, fy = v - y, at = (yy, xx) => rows[yy][xx] ?? middle;
      const value = (at(y, x) * (1 - fx) + at(y, x + 1) * fx) * (1 - fy) + (at(y + 1, x) * (1 - fx) + at(y + 1, x + 1) * fx) * fy;
      const t = (value - middle) / half;
      position.setZ(i, 12 + t * 9);
      color.copy(flat).lerp(t < 0 ? low : high, Math.min(1, Math.abs(t)));
      colors.push(color.r, color.g, color.b);
    }
    geometry.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
    geometry.computeVertexNormals();
    this.relief = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({
      vertexColors: true, roughness: 0.6, side: THREE.DoubleSide, transparent: true, opacity: 0.88 }));
    this.relief.position.set(w / 2, d / 2, 0);
    this.nodes.bed.add(this.relief);
  }

  // ----------------------------------------------------------- State, loop

  setState(state) {
    this.state = state;
    this.showProgress();
  }

  setBed(size) {
    this.bedSize = size;
    if (this.nodes.bed) { this.addBedSurface(); this.applyMesh(); }
  }

  view(name, now) {
    const [from, to] = VIEWS[name].map(v => new THREE.Vector3(...v));
    this.follow = name === 'nozzle';
    if (this.follow) {
      const nozzle = new THREE.Vector3(this.at.x, 0, this.at.z);
      from.add(nozzle);
      to.add(nozzle);
    }
    if (now) {
      this.camera.position.copy(from);
      this.controls.target.copy(to);
      this.controls.update();
    } else this.flight = { from, to };
  }

  resize() {
    const { clientWidth: w, clientHeight: h } = this.host;
    if (!w || !h) return;
    this.renderer.setSize(w, h);
    this.camera.aspect = w / h;
    // Keep the whole width in view on narrow panels
    this.camera.fov = Math.min(62, 36 * Math.max(1, 1.45 / this.camera.aspect));
    this.camera.updateProjectionMatrix();
  }

  frame(now) {
    const dt = Math.min(1, (now - this.clock) / 1000);   // Background tabs get few frames
    this.clock = now;
    if (this.nodes.bed) this.animate(dt, now / 1000);
    if (this.flight) {
      this.camera.position.lerp(this.flight.from, 1 - Math.exp(-6 * dt));
      this.controls.target.lerp(this.flight.to, 1 - Math.exp(-6 * dt));
      if (this.camera.position.distanceTo(this.flight.from) < 0.5) this.flight = null;
    }
    this.controls.update();
    if (!this.hidden) this.renderer.render(this.scene, this.camera);
  }

  animate(dt, time) {
    const s = this.state, nodes = this.nodes;
    const online = s?.connection === 'online';
    this.tracking = online && s.job?.state === 'printing' && this.path?.track.advance(s.job.index, s.speed || 100, dt);
    if (this.tracking) {
      const point = new THREE.Vector3(...this.path.track.point);
      if (!this.tracked) this.apart.copy(this.at).sub(point);
      this.at.copy(point).add(this.apart.multiplyScalar(Math.exp(-6 * dt)));
    } else if (online && s.positionKnown) this.move(s, dt);
    else if (!s?.positionKnown) this.at.lerp(new THREE.Vector3(125, 125, 40), 1 - Math.exp(-3 * dt));

    this.tracked = this.tracking;
    this.showProgress();

    const before = nodes.carriage.position.x, height = nodes.gantry.position.z;
    nodes.carriage.position.x = this.at.x;
    nodes.gantry.position.z = this.at.z + this.lift;
    nodes.bed.position.y = -this.at.y;
    if (this.follow) {
      const shift = new THREE.Vector3(this.at.x - before, 0, nodes.gantry.position.z - height);
      if (this.flight) { this.flight.from.add(shift); this.flight.to.add(shift); }
      this.camera.position.add(shift);
      this.controls.target.add(shift);
    }
    nodes.gantry.updateMatrixWorld(true);
    this.drawBowden();

    const [hot, bed] = online ? [s.temps.hotend[0], s.temps.bed[0]] : [0, 0];
    this.heat[0] = settle(this.heat[0], THREE.MathUtils.clamp((hot - 45) / 180, 0, 1), 4, dt);
    this.heat[1] = settle(this.heat[1], THREE.MathUtils.clamp((bed - 35) / 60, 0, 1), 4, dt);
    for (const [name, material] of this.materials) {
      const t = name === 'heatbed' ? this.heat[1] * 0.22 : this.heat[0] * (name === 'heater_block' ? 0.9 : 0.5);
      material.emissive.copy(COLD).lerp(new THREE.Color(0xff3c08), t);
    }
    this.glow.intensity = this.heat[0] * 220;
    this.animateMmu(online ? s.mmu : null, dt, time);
  }

  // Head for the last known position at the speed of the move
  move(s, dt) {
    const target = new THREE.Vector3(...s.position), gap = target.clone().sub(this.at), distance = gap.length();
    if (distance < 0.005) return void this.at.copy(target);
    // Positions come ten times a second, so never fall much further behind than that
    const speed = Math.max(s.feed / 60 * (s.speed || 100) / 100, s.job?.state === 'printing' ? distance * 7 : 0, 4);
    this.at.addScaledVector(gap, Math.min(1, speed * dt / distance));
  }

  animateMmu(mmu, dt, time) {
    const nodes = this.nodes, phase = mmu?.phase, moving = phase === 'loading' || phase === 'unloading';
    const engaged = mmu?.engaged ?? null;
    for (let lane = 0; lane < 4; lane++) {
      const arm = nodes[`arm_${lane}`];
      arm.rotation.x = settle(arm.rotation.x, engaged === lane ? 0 : ARM_REST, 9, dt);
      const strand = this.strands[lane];
      const busy = lane === mmu?.target && moving;
      strand.toHub.visible = busy || lane === mmu?.lane;
      strand.material.emissive.copy(strand.material.color)
        .multiplyScalar(busy ? 0.25 + 0.2 * Math.sin(time * 7) : lane === mmu?.lane ? 0.12 : 0);
    }
    const angle = (engaged === null ? CAM_FREE : CAM_LANES[engaged]) * Math.PI / 180;
    nodes.cam.rotation.x = nodes.servo.rotation.x = settle(nodes.cam.rotation.x, angle, 7, dt);

    const direction = phase === 'loading' ? 1 : phase === 'unloading' ? -1 : 0;
    nodes.feeder.rotation.x += direction * 9 * dt;
    nodes.drive.rotation.x -= direction * 9 * dt;
    if (moving && mmu.target !== null) nodes[`spool_${mmu.target}`].rotation.x -= direction * 0.6 * dt;

    // How far the filament reaches down the tube. The printer doesn't report
    // that during a change, so it follows the usual timing.
    const full = mmu?.lane !== null && mmu?.lane !== undefined || (mmu?.sensor && !moving);
    if (phase === 'loading') this.feeding = Math.min(0.97, this.feeding + dt / 11);
    else if (phase === 'unloading') this.feeding = Math.max(0.03, this.feeding - dt / 11);
    else if (phase !== 'error') this.feeding = settle(this.feeding, full ? 1 : 0, 6, dt);
    const lane = moving || phase === 'error' ? mmu.target : mmu?.lane;
    this.loaded.color.copy(this.lanes[lane] || new THREE.Color(0x8a93a0));
    this.bowden.core.visible = this.feeding > 0.02;
    this.bowden.core.geometry.setDrawRange(0, Math.ceil(48 * this.feeding) * this.coreCount / 48);
  }

  dispose() {
    this.renderer.setAnimationLoop(null);
    this.resizer.disconnect();
    this.controls.dispose();
    this.renderer.dispose();
    this.renderer.domElement.remove();
  }
}

let viewer;

export async function create(host) {
  viewer = new Viewer(host);
  globalThis.stingerViewer = viewer;      // For the browser's console
  await viewer.load('model/printer.glb');
}

export const setState = state => viewer?.setState(state);
export const setLanes = colors => viewer?.setLanes(colors);
export const setBed = size => viewer?.setBed(size);
export const setMesh = (rows, visible) => viewer?.setMesh(rows, visible);
export const setGhosts = visible => viewer?.setGhosts(visible);
export const setActive = active => { if (viewer) viewer.hidden = !active; };
export const setView = name => viewer?.view(name);

export async function loadPath(id) {
  if (!viewer) return;
  if (id === null) return viewer.setPath(null);
  const buffer = await fetchPath(id);
  if (buffer) viewer?.setPath(buffer);
}

export function dispose() {
  viewer?.dispose();
  viewer = null;
}
export const setStateText = text => viewer?.setState(JSON.parse(text));
