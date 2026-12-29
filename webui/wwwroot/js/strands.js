// Extruded plastic as solid strands, for both 3D views

import * as THREE from 'three';

export const MAX_SOLID = 220000;     // Segments drawn as solid strands. Longer prints use lines.
const WIDTH = 0.45;                  // (mm)

// Height of the strands of each layer, from the gap to the one below
export const strandHeights = heights => new Map(heights.map((z, i) =>
  [z, i ? Math.min(0.6, Math.max(0.05, z - heights[i - 1])) : z > 0.05 && z < 0.6 ? z : 0.3]));

export function strandMatrix(matrix, x0, y0, z, x1, y1, h) {
  const dx = x1 - x0, dy = y1 - y0, length = Math.hypot(dx, dy) || 1e-3;
  const c = dx / length, s = dy / length, w = WIDTH, l = length + w * 0.6;
  return matrix.set(c * l, -s * w, 0, (x0 + x1) / 2,
                    s * l, c * w, 0, (y0 + y1) / 2,
                    0, 0, h, z - h / 2,
                    0, 0, 0, 1);
}

export function strandMesh({ points, count }, heights, material) {
  const tall = strandHeights(heights);
  const mesh = new THREE.InstancedMesh(new THREE.BoxGeometry(1, 1, 1), material, count);
  const matrix = new THREE.Matrix4();
  for (let i = 0; i < count; i++) {
    const [x0, y0, z, x1, y1] = points.subarray(i * 6, i * 6 + 5);
    mesh.setMatrixAt(i, strandMatrix(matrix, x0, y0, z, x1, y1, tall.get(z)));
  }
  mesh.computeBoundingSphere();
  return mesh;
}
