// The print on its own in 3D, up to the chosen layer. Drawn only when something changes.

import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { raise } from './path.js';
import { MAX_SOLID, strandMesh } from './strands.js';

const drop = object => {
  if (!object) return;
  object.removeFromParent();
  object.geometry.dispose();
  object.material.dispose();
  if (object.isInstancedMesh) object.dispose();
};

export class Layers3D {
  constructor(host, changed) {
    this.host = host;
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    host.append(this.renderer.domElement);
    this.limits = Object.fromEntries(['sentLine', 'splitLayer', 'thisLayer', 'solidFrom', 'solidTo', 'ghostFrom', 'ghostTo']
      .map(name => [name, { value: 0 }]));
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(35, 1, 1, 5000);
    this.camera.up.set(0, 0, 1);
    this.camera.position.set(125, -300, 250);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.maxPolarAngle = Math.PI * 0.95;
    this.controls.addEventListener('change', changed);
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x59616e, 1.5));
    const sun = new THREE.DirectionalLight(0xffffff, 2);
    sun.position.set(-0.5, -1, 0.9);
    this.scene.add(sun);
    this.nozzle = new THREE.Mesh(new THREE.ConeGeometry(2, 5, 24).rotateX(-Math.PI / 2).translate(0, 0, 2.5),
      new THREE.MeshStandardMaterial({ color: 0xf0703a }));
    this.scene.add(this.nozzle);
  }

  resize(width, height) {
    this.renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    this.renderer.setSize(width, height);
    this.camera.aspect = width / height || 1;
    this.camera.updateProjectionMatrix();
  }

  setBed([width, depth]) {
    drop(this.grid);
    const points = [];
    for (let x = 0; x <= width; x += 10) points.push(x, 0, 0, x, depth, 0);
    for (let y = 0; y <= depth; y += 10) points.push(0, y, 0, width, y, 0);
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.Float32BufferAttribute(points, 3));
    this.grid = new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({ color: 0x3b4552 }));
    this.grid.position.z = -(this.lift || 0);
    this.scene.add(this.grid);
  }

  clear() {
    for (const part of ['printed', 'ghost', 'travel']) { drop(this[part]); this[part] = null; }
    this.path = null;
  }

  // Two copies of the print: what's done, and a light one of what's to come.
  // The graphics card picks which segments of each to show.
  setPath(path, colors, byHeight) {
    this.clear();
    this.path = path;
    if (!path) return;
    const { count, lanes, lines, layerOf, points } = path;
    this.lift = raise(path.heights[0]);
    if (this.grid) this.grid.position.z = -this.lift;
    const tints = colors.map(c => new THREE.Color(c)), gray = new THREE.Color(0.8, 0.8, 0.8), level = new THREE.Color();
    const tint = new Float32Array(count * 3), marks = new Float32Array(count * 2);
    for (let i = 0; i < count; i++) {
      const color = byHeight ? level.setHSL(0.62 - 0.56 * layerOf[i] / path.heights.length, 0.8, 0.55) : tints[lanes[i]] || gray;
      color.toArray(tint, i * 3);
      marks[i * 2] = lines[i];
      marks[i * 2 + 1] = layerOf[i];
    }
    // Lines have two vertices per segment
    const twice = (values, size) => {
      const all = new Float32Array(values.length * 2);
      for (let i = 0; i < count; i++) {
        const one = values.subarray(i * size, i * size + size);
        all.set(one, i * 2 * size);
        all.set(one, (i * 2 + 1) * size);
      }
      return new THREE.BufferAttribute(all, size);
    };
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(points, 3));
    geometry.setAttribute('color', twice(tint, 3));
    geometry.setAttribute('mark', twice(marks, 2));
    this.ghost = new THREE.LineSegments(geometry, this.pick(true, new THREE.LineBasicMaterial({
      vertexColors: true, transparent: true, depthWrite: false, opacity: count > 60000 ? 0.07 : 0.2 })));
    if (count <= MAX_SOLID) {
      this.printed = strandMesh(path, path.heights, this.pick(false, new THREE.MeshStandardMaterial({ roughness: 0.6 })));
      this.printed.instanceColor = new THREE.InstancedBufferAttribute(tint, 3);
      this.printed.geometry.setAttribute('mark', new THREE.InstancedBufferAttribute(marks, 2));
    } else {
      this.printed = new THREE.LineSegments(geometry.clone(), this.pick(false, new THREE.LineBasicMaterial({ vertexColors: true })));
    }
    for (const object of [this.printed, this.ghost]) {
      object.frustumCulled = false;
      this.scene.add(object);
    }
  }

  // Make a material skip the segments that aren't its business
  pick(ghost, material) {
    material.onBeforeCompile = shader => {
      Object.assign(shader.uniforms, this.limits);
      const skip = ghost
        ? '(mark.x < sentLine && mark.y < splitLayer) || mark.y < ghostFrom || mark.y > ghostTo'
        : 'mark.x >= sentLine || mark.y < solidFrom || mark.y > solidTo';
      const shade = ghost
        ? 'diffuseColor.rgb = mix(diffuseColor.rgb, vec3(1.0), 0.45); if (current > 0.5) diffuseColor.a = 0.6;'
        : 'diffuseColor.rgb *= current > 0.5 ? 1.0 : 0.68;';
      shader.vertexShader = `attribute vec2 mark; varying float current;
        uniform float sentLine, splitLayer, thisLayer, solidFrom, solidTo, ghostFrom, ghostTo;\n${shader.vertexShader}`
        .replace('#include <project_vertex>', `#include <project_vertex>
        current = mark.y == thisLayer ? 1.0 : 0.0;
        if (${skip}) gl_Position = vec4(0.0, 0.0, 2.0, 1.0);`);
      shader.fragmentShader = `varying float current;\n${shader.fragmentShader}`
        .replace('#include <color_fragment>', `#include <color_fragment>\n${shade}`);
    };
    material.customProgramCacheKey = () => `strands ${ghost}`;
    return material;
  }

  // Lines before `sent` have been printed. Without a print that is Infinity,
  // and the layers above this one count as still to come. `capped` hides
  // what is printed above this layer, and `which` picks what to show.
  show(layer, sent, { capped, which, travel }) {
    const { path, limits } = this;
    if (!path) return;
    const all = [0, 1e9], none = [1, 0], here = [layer, layer];
    const solid = { layer: here, future: none }[which] || (capped ? [0, layer] : all);
    const ghost = { layer: here, rest: here, printed: none }[which] || all;
    limits.sentLine.value = Math.min(sent, 1e9);
    limits.splitLayer.value = sent < Infinity ? 1e9 : which === 'future' ? layer : layer + 1;
    limits.thisLayer.value = layer;
    [limits.solidFrom.value, limits.solidTo.value] = solid;
    [limits.ghostFrom.value, limits.ghostTo.value] = ghost;
    if (this.travel && travel && this.travelLayer === layer) return;
    this.travelLayer = layer;
    drop(this.travel);
    this.travel = null;
    if (travel) {
      const z = path.heights[layer] + 0.1, points = [];
      for (const i of path.moves(layer)) {
        const [x0, y0, , x1, y1] = path.travels.subarray(i * 6, i * 6 + 5);
        points.push(x0, y0, z, x1, y1, z);
      }
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.Float32BufferAttribute(points, 3));
      this.travel = new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({ color: 0x4fc3d9 }));
      this.scene.add(this.travel);
    }
  }

  // Look at a box from the front, or from where the camera already is
  fit([x0, y0, x1, y1], height) {
    const middle = new THREE.Vector3((x0 + x1) / 2, (y0 + y1) / 2, height / 2);
    const radius = Math.max(5, Math.hypot(x1 - x0, y1 - y0, height) / 2);
    const away = this.placed ? this.camera.position.clone().sub(this.controls.target) : new THREE.Vector3(-0.45, -1, 0.75);
    this.placed = true;
    const angle = this.camera.fov / 2 * Math.PI / 180;
    const distance = radius / Math.sin(Math.min(angle, Math.atan(Math.tan(angle) * this.camera.aspect))) * 1.05;
    this.controls.target.copy(middle);
    this.camera.position.copy(middle).addScaledVector(away.normalize(), distance);
    this.controls.update();
  }

  render(position) {
    this.nozzle.visible = !!position;
    if (position) this.nozzle.position.set(...position);
    this.renderer.render(this.scene, this.camera);
  }

  dispose() {
    this.clear();
    this.controls.dispose();
    this.renderer.dispose();
  }
}
