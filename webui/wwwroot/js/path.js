// The print's toolpath, fetched once for both the 3D and the G-code view

let latest = {};

export function fetchPath(id) {
  if (latest.id !== id) {
    const data = fetch(`api/toolpath?job=${id}`).then(r => r.ok ? r.arrayBuffer() : null);
    latest = { id, data };
    data.catch(() => { if (latest.data === data) latest = {}; });
  }
  return latest.data;
}

// The layout is described at Toolpath.pack in toolpath.py
export function readPath(buffer) {
  const count = new DataView(buffer).getUint32(0, true);
  const at = 4 + count * 29;                              // Not aligned from here on
  const travelCount = new DataView(buffer).getUint32(at, true);
  const rest = buffer.slice(at + 4);
  return {
    count,
    points: new Float32Array(buffer, 4, count * 6),
    lines: new Uint32Array(buffer, 4 + count * 24, count),
    lanes: new Uint8Array(buffer, 4 + count * 28, count),
    travels: new Float32Array(rest, 0, travelCount * 6),
    travelLines: new Uint32Array(rest, travelCount * 24, travelCount),
    feeds: new Float32Array(rest, travelCount * 28, count),
    travelFeeds: new Float32Array(rest, travelCount * 28 + count * 4, travelCount),
  };
}

// Prints sliced with a Z offset for the probe start below zero. This is how
// far to raise them, so that the first layer lies on the bed.
export const raise = lowest => lowest < 0.05 ? 0.3 - lowest : 0;

// How many of the sorted line numbers come before this one
export function countBefore(lines, index) {
  let low = 0, high = lines.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (lines[middle] < index) low = middle + 1; else high = middle;
  }
  return low;
}
