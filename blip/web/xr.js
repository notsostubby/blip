// blip — headset (WebXR) view.
//
// Draws the same scene as the page, as real 3D geometry, for an immersive-vr session: the
// airspace cylinder sits in front of you like a tabletop model. Pinch (or squeeze a controller
// trigger) and move one hand to carry it; pinch with both hands to turn and resize it; look at
// an aircraft and tap to select it.
//
// All the data comes from the page's own script. Its top-level variables and helpers (planes,
// airspace, terrain, livePos, show, vs, R, …) live in the global scope this module shares, so
// they are used here by name and always reflect the latest poll.

import * as THREE from "./vendor/three.module.js";

const GREEN = 0x5cff9a;
const START = { radius: 0.45, x: 0, y: 0.95, z: -0.85 };    // metres, relative to where you stand
const hex = rgb => { const [r, g, b] = rgb.split(",").map(Number); return (r << 16) | (g << 8) | b; };
const css = (rgb, a = 1) => `rgba(${rgb},${a})`;

let renderer = null, scene, camera, world, staticGroup, sweep, session = null, refSpace = null;
let radiusM = START.radius;           // how wide the model's radius is drawn, in metres
let staticKey = "";
let staticLabels = [];
const craft = new Map();              // aircraft id → { group, mesh, label, text }
const grabs = new Map();              // XRInputSource → pinch in progress
const clipLocal = [], clipWorld = []; // the cylinder as 24 planes, for trimming shapes that cross its edge
let stalks, trailLines, title = null, titleText = "";

// Page coordinates (x east, y north, altitude, all km) → model coordinates (y up, −z north).
const P = (x, y, alt) => [x, alt * vs, -y];
const lift = () => 0.0025 * R / vs;   // keeps ground lines just clear of the terrain surface

// ───────────────────────── building blocks ─────────────────────────

// Collects line segments by style so each style becomes a single draw call.
class LineSet {
  constructor() { this.sets = new Map(); }
  path(key, style, pts, up = 0) {
    let s = this.sets.get(key);
    if (!s) this.sets.set(key, s = { style, v: [] });
    for (let i = 1; i < pts.length; i++) {
      const a = pts[i - 1], b = pts[i];
      s.v.push(...P(a[0], a[1], (a[2] || 0) + up), ...P(b[0], b[1], (b[2] || 0) + up));
    }
  }
  addTo(group) {
    for (const { style, v } of this.sets.values()) {
      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.Float32BufferAttribute(v, 3));
      group.add(new THREE.LineSegments(geo, new THREE.LineBasicMaterial({
        color: style.color, transparent: true, opacity: style.opacity, depthWrite: false,
        clippingPlanes: style.clip ? clipWorld : null })));
    }
  }
}

// A text label that always faces the viewer. Its size on screen is set in sizeLabels().
function makeLabel(lines, { color = css("92,255,154"), bg = null, bold = false, k = 1 } = {}) {
  const px = 30, pad = 10, lh = px * 1.25;
  const c = document.createElement("canvas"), g = c.getContext("2d");
  const font = i => `${bold && i === 0 ? 700 : 500} ${px}px ui-monospace, Menlo, Consolas, monospace`;
  let w = 0;
  lines.forEach((l, i) => { g.font = font(i); w = Math.max(w, g.measureText(l).width); });
  c.width = Math.ceil(w + 2 * pad); c.height = Math.ceil(lines.length * lh + pad);
  if (bg) { g.fillStyle = bg; g.fillRect(0, 0, c.width, c.height); }
  g.textBaseline = "middle"; g.lineJoin = "round"; g.lineWidth = 6; g.strokeStyle = "rgba(0,10,5,0.85)";
  lines.forEach((l, i) => {
    g.font = font(i);
    const y = pad / 2 + lh * (i + 0.5);
    if (!bg) g.strokeText(l, pad, y);
    g.fillStyle = color; g.globalAlpha = bg && i > 0 ? 0.8 : 1;
    g.fillText(l, pad, y);
  });
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false }));
  sprite.userData = { aspect: c.width / c.height, rows: c.height / lh, k };
  return sprite;
}

function staticLabel(lines, x, y, alt, opts = {}, center = [0.5, 0]) {
  const s = makeLabel(lines, opts);
  s.position.set(...P(x, y, alt));
  s.center.set(...center);
  staticGroup.add(s);
  staticLabels.push(s);
  return s;
}

function disposeTree(obj) {
  obj.traverse(o => {
    o.geometry?.dispose();
    if (o.isSprite) o.material.map?.dispose();
    o.material?.dispose();
  });
}

// ───────────────────────── static layers ─────────────────────────

// The page's shaded-relief image, cut to the circle and sized for a headset.
function terrainTexture(t) {
  if (t.xrTex) return t.xrTex;
  const S = Math.min(2048, t.n), c = document.createElement("canvas");
  c.width = c.height = S;
  const g = c.getContext("2d");
  g.drawImage(t.tex, 0, 0, S, S);
  g.globalCompositeOperation = "destination-in";
  g.beginPath(); g.arc(S / 2, S / 2, S / 2 * Math.min(1, R / t.half), 0, 7); g.fill();
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = 8;
  return t.xrTex = tex;
}

function buildGround() {
  if (terrain && show.TERRAIN) {
    const t = terrain, M = 200, half = t.half, n1 = M + 1;
    const pos = new Float32Array(n1 * n1 * 3), uv = new Float32Array(n1 * n1 * 2), idx = new Uint32Array(M * M * 6);
    for (let j = 0, k = 0; j <= M; j++) for (let i = 0; i <= M; i++, k++) {
      const x = -half + 2 * half * i / M, y = -half + 2 * half * j / M;
      pos.set(P(x, y, sampleTerrain(t, x, y) / 1000), k * 3);
      uv[k * 2] = i / M; uv[k * 2 + 1] = j / M;
    }
    for (let j = 0, k = 0; j < M; j++) for (let i = 0; i < M; i++, k += 6) {
      const a = j * n1 + i, b = a + 1, c = a + n1, d = c + 1;
      idx.set([a, b, d, a, d, c], k);
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    geo.setAttribute("uv", new THREE.BufferAttribute(uv, 2));
    geo.setIndex(new THREE.BufferAttribute(idx, 1));
    staticGroup.add(new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
      map: terrainTexture(t), alphaTest: 0.5, side: THREE.DoubleSide,
      polygonOffset: true, polygonOffsetFactor: 2, polygonOffsetUnits: 2 })));
  } else {
    const disc = new THREE.Mesh(new THREE.CircleGeometry(R, 96), new THREE.MeshBasicMaterial({
      color: 0x06180f, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: 2, polygonOffsetUnits: 2 }));
    disc.rotation.x = -Math.PI / 2;
    staticGroup.add(disc);
  }
}

function buildGrid(lines) {
  const up = lift(), top = CEIL_KM;
  const ring = (r, alt, step = 3) => { const c = circlePts(r, alt, step); return alt ? c : onGround(c); };
  [1 / 3, 2 / 3, 1].forEach((f, i) => {
    lines.path(i === 2 ? "edge" : "rings", { color: GREEN, opacity: i === 2 ? 0.8 : 0.35 }, ring(R * f, 0), up);
    const a = 62 * DEG, x = Math.sin(a) * R * f, y = Math.cos(a) * R * f;
    staticLabel([`${Math.round(R * f / KM_PER_MI)}mi`], x, y, groundKm(x, y), { color: css("92,255,154", 0.6), k: 0.8 });
  });
  for (const a of [0, 90, 180, 270]) {
    const s = Math.sin(a * DEG), c = Math.cos(a * DEG);
    lines.path("axes", { color: GREEN, opacity: 0.25 }, onGround(Array.from({ length: 33 }, (_, i) => [s * R * i / 32, c * R * i / 32])), up);
  }
  for (let a = 0; a < 360; a += 30) {
    const s = Math.sin(a * DEG) * R, c = Math.cos(a * DEG) * R;
    lines.path("posts", { color: GREEN, opacity: 0.16 }, [[s, c, 0], [s, c, top]]);
  }
  for (const ft of [10000, 18000, 30000, 40000, 45000]) {
    const alt = ft / FT_PER_KM, classA = ft === 18000;
    lines.path(classA ? "classA" : ft === 45000 ? "top" : "alts",
      { color: classA ? 0xffffff : GREEN, opacity: ft === 45000 ? 0.45 : classA ? 0.3 : 0.18 }, ring(R, alt));
    // the same height label on opposite sides, so one is always readable
    for (const a of [100, 280]) staticLabel([classA ? "18,000 ft · Class A above" : feet(ft)],
      Math.sin(a * DEG) * R * 1.02, Math.cos(a * DEG) * R * 1.02, alt,
      { color: classA ? "rgba(255,255,255,0.6)" : css("92,255,154", 0.55), k: 0.8 }, [0.5, 0.5]);
  }
  for (const [label, x, y] of [["N", 0, 1], ["E", 1, 0], ["S", 0, -1], ["W", -1, 0]])
    staticLabel([label], x * R * 1.08, y * R * 1.08, 0, { bold: true, k: label === "N" ? 1.7 : 1.3 }, [0.5, 0.5]);
}

function buildMap(lines) {
  const up = lift();
  if (show.MAP) for (const l of mapLines) lines.path("borders", { color: 0xaad2c0, opacity: 0.75, clip: true }, l, up);
  if (show.ROADS) {
    for (const r of roads) lines.path(r.cls === "I" ? "interstates" : "roads",
      { color: r.cls === "I" ? 0xebd7a0 : 0xcdbe96, opacity: r.cls === "I" ? 0.75 : 0.38, clip: true }, r.pts, up * 1.5);
    for (const r of roads) if (r.anchor && r.cls === "I")
      staticLabel([r.label], r.anchor[0], r.anchor[1], (r.anchor[2] || 0) + up * 2, { color: css("235,215,160", 0.95), k: 0.7 });
  }
  if (show.CITIES) {
    // The biggest places only: every label is always visible here, so the list has to stay short.
    const shown = cities.filter(c => Math.hypot(c.x, c.y) < R * 0.97).slice(0, 18);
    const dots = [];
    for (const c of shown) {
      const big = c.pop >= 100000;
      dots.push(...P(c.x, c.y, (c.z || 0) + up * 2));
      staticLabel([c.name], c.x, c.y, (c.z || 0) + up * 3, { color: css("225,240,232", big ? 0.95 : 0.75), k: big ? 0.9 : 0.72 });
    }
    if (dots.length) {
      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.Float32BufferAttribute(dots, 3));
      const pts = new THREE.Points(geo, new THREE.PointsMaterial({ color: 0xe1f0e8, size: 0.012, sizeAttenuation: true }));
      pts.userData.cityDots = true;
      staticGroup.add(pts);
    }
  }
}

function buildAirspace(lines) {
  const byClass = new Map();
  for (const v of airspace) {
    const st = AIR_STYLE[v.cls];
    if (!show[st.key || v.cls]) continue;
    const color = hex(st.rgb), open = v.hi == null;     // open: no charted ceiling, only a floor sheet
    let m = byClass.get(v.cls);
    if (!m) byClass.set(v.cls, m = { color, wall: [], cap: [], capOpacity: open ? 0.05 : 0.12 });
    const capAlt = open ? v.lo : v.hi;

    const loops = v.rings.map(r => r.map(([x, y]) => new THREE.Vector2(x, y)));
    const tris = THREE.ShapeUtils.triangulateShape(loops[0], loops.slice(1));   // also drops each loop's repeated end point
    const flat = loops.flat();
    for (const f of tris) for (const i of f) m.cap.push(...P(flat[i].x, flat[i].y, capAlt));

    for (const r of v.rings) {
      lines.path("top" + v.cls, { color, opacity: open ? 0.45 : 0.85, clip: true }, r.map(([x, y]) => [x, y, capAlt]));
      if (open) continue;
      lines.path("floor" + v.cls, { color, opacity: 0.4, clip: true }, r.map(([x, y]) => [x, y, v.lo]));
      for (let i = 1; i < r.length; i++) {
        const [ax, ay] = r[i - 1], [bx, by] = r[i];
        m.wall.push(...P(ax, ay, v.lo), ...P(bx, by, v.lo), ...P(bx, by, v.hi),
                    ...P(ax, ay, v.lo), ...P(bx, by, v.hi), ...P(ax, ay, v.hi));
      }
    }
    if (v.label) staticLabel([v.label], v.mid[0], v.mid[1], v.hi, { color: css(st.rgb, 0.95), k: 0.7 });
  }
  for (const m of byClass.values()) for (const [verts, opacity] of [[m.wall, 0.08], [m.cap, m.capOpacity]]) {
    if (!verts.length) continue;
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.Float32BufferAttribute(verts, 3));
    staticGroup.add(new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
      color: m.color, transparent: true, opacity, side: THREE.DoubleSide, depthWrite: false, clippingPlanes: clipWorld })));
  }
}

// Rebuilds everything that only changes with the location, the layer buttons or the altitude scale.
function syncStatic() {
  const key = `${staticVersion}|${vs}|${R}|${terrain ? terrain.n : 0}`;
  if (key === staticKey) return;
  staticKey = key;
  disposeTree(staticGroup);
  staticGroup.clear();
  staticLabels = [];

  // the cylinder's edge as planes, in model coordinates
  clipLocal.length = 0;
  for (let k = 0; k < 24; k++) {
    const a = k * 15 * DEG;
    clipLocal.push(new THREE.Plane(new THREE.Vector3(-Math.sin(a), 0, Math.cos(a)), R));
  }
  const lines = new LineSet();
  buildGround();
  buildGrid(lines);
  buildMap(lines);
  buildAirspace(lines);
  lines.addTo(staticGroup);

  // radar sweep: a faint vertical sheet turning once per refresh
  disposeTree(sweep); sweep.clear();
  const h = CEIL_KM * vs;
  const sheet = new THREE.BufferGeometry();
  sheet.setAttribute("position", new THREE.Float32BufferAttribute([0, 0, 0, 0, 0, -R, 0, h, -R, 0, 0, 0, 0, h, -R, 0, h, 0], 3));
  sweep.add(new THREE.Mesh(sheet, new THREE.MeshBasicMaterial({
    color: GREEN, transparent: true, opacity: 0.06, side: THREE.DoubleSide, depthWrite: false, blending: THREE.AdditiveBlending })));
  const rim = new THREE.BufferGeometry();
  rim.setAttribute("position", new THREE.Float32BufferAttribute([0, 0, -R, 0, h, -R, 0, h, -R, 0, h, 0], 3));
  sweep.add(new THREE.LineSegments(rim, new THREE.LineBasicMaterial({ color: GREEN, transparent: true, opacity: 0.5, depthWrite: false })));

  world.scale.setScalar(radiusM / R);
}

// ───────────────────────── aircraft ─────────────────────────

const arrowGeo = new THREE.ConeGeometry(0.42, 1.5, 4).rotateX(Math.PI / 2).scale(1, 0.35, 1);   // flat arrowhead, nose toward +z
const dotGeo = new THREE.SphereGeometry(0.4, 10, 8);
const craftMat = {
  normal: new THREE.MeshBasicMaterial({ color: GREEN }),
  selected: new THREE.MeshBasicMaterial({ color: 0xd6ffe6 }),
  emergency: new THREE.MeshBasicMaterial({ color: 0xffd24a }),
};
const MAX_CRAFT = 1500, TRAIL = 25;

function dynamicLines(maxVerts, coloured, opacity) {
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.BufferAttribute(new Float32Array(maxVerts * 3), 3).setUsage(THREE.DynamicDrawUsage));
  if (coloured) geo.setAttribute("color", new THREE.BufferAttribute(new Float32Array(maxVerts * 3), 3).setUsage(THREE.DynamicDrawUsage));
  const line = new THREE.LineSegments(geo, new THREE.LineBasicMaterial({
    color: coloured ? 0xffffff : GREEN, vertexColors: coloured, transparent: true, opacity, depthWrite: false,
    blending: coloured ? THREE.AdditiveBlending : THREE.NormalBlending }));
  line.frustumCulled = false;
  return line;
}

function detailLines(p, pos) {
  return [p.callsign || p.id,
    `${fl(p)}  ${knots(p)}  ${compass(p)} ${vert(p)}`,
    `${miles(Math.hypot(pos[0], pos[1]))} out` + (p.altKnown ? `  ${feet(Math.round(pos[2] * FT_PER_KM / 100) * 100)}` : ""),
    (p.squawk ? `SQ:${p.squawk}` : "SQ:----") + (isEmergency(p) ? "  " + EMERGENCY[p.squawk] : "") + (p.country ? `  ${p.country}` : "")];
}

function updateAircraft(now) {
  const seen = new Set(), s = world.scale.x;
  const size = Math.min(0.03, Math.max(0.007, 0.024 * radiusM)) / s;     // arrow length, in model units
  const sp = stalks.geometry.attributes.position, tp = trailLines.geometry.attributes.position, tc = trailLines.geometry.attributes.color;
  let si = 0, ti = 0;
  const tint = new THREE.Color();

  for (const p of planes.slice(0, MAX_CRAFT)) {
    seen.add(p.id);
    let c = craft.get(p.id);
    if (!c) {
      c = { group: new THREE.Group(), mesh: new THREE.Mesh(arrowGeo, craftMat.normal), label: null, text: "" };
      c.group.add(c.mesh);
      world.add(c.group);
      craft.set(p.id, c);
    }
    const pos = livePos(p, now), at = P(...pos);
    const sel = p.id === selectedId, emg = isEmergency(p);
    c.group.position.set(...at);
    c.mesh.geometry = p.track != null ? arrowGeo : dotGeo;
    c.mesh.material = emg ? craftMat.emergency : sel ? craftMat.selected : craftMat.normal;
    if (p.track != null) c.mesh.rotation.y = Math.PI - p.track * DEG;
    c.mesh.scale.setScalar(size * (sel ? 1.5 : 1));

    // label: the callsign, or the full details for the selected aircraft
    const lines = sel ? detailLines(p, pos) : [p.callsign || p.id];
    const text = (emg ? "!" : "") + lines.join("|");
    if (text !== c.text) {
      if (c.label) { c.group.remove(c.label); disposeTree(c.label); }
      const rgb = emg ? "255,210,74" : sel ? "214,255,230" : "92,255,154";
      c.label = makeLabel(lines, { color: css(rgb), bg: sel ? "rgba(2,16,9,0.9)" : null, bold: sel, k: sel ? 1 : 0.85 });
      c.label.center.set(-0.12, sel ? 1 : 0.5);
      c.label.renderOrder = sel ? 10 : 0;
      c.group.add(c.label);
      c.text = text;
    }

    // stalk down to the ground
    sp.setXYZ(si++, ...at);
    sp.setXYZ(si++, ...P(pos[0], pos[1], groundKm(pos[0], pos[1])));

    // trail through the reported positions up to the live one, fading toward the tail
    const trail = trails.get(p.id);
    if (trail && trail.length) {
      const pts = [...trail, pos];
      tint.setHex(emg ? 0xffd24a : GREEN);
      for (let i = 1; i < pts.length && i <= TRAIL; i++) {
        const f0 = 0.6 * (i - 1) / pts.length, f1 = 0.6 * i / pts.length;
        tp.setXYZ(ti, ...P(...pts[i - 1])); tc.setXYZ(ti++, tint.r * f0, tint.g * f0, tint.b * f0);
        tp.setXYZ(ti, ...P(...pts[i])); tc.setXYZ(ti++, tint.r * f1, tint.g * f1, tint.b * f1);
      }
    }
  }
  for (const [id, c] of craft) if (!seen.has(id)) { world.remove(c.group); if (c.label) disposeTree(c.label); craft.delete(id); }

  stalks.geometry.setDrawRange(0, si); sp.needsUpdate = true;
  trailLines.geometry.setDrawRange(0, ti); tp.needsUpdate = true; tc.needsUpdate = true;

  // title above the model
  const name = openSetup.last?.location?.name || "blip";
  const want = `${name} · ${planes.length} aircraft · ${Math.round(R / KM_PER_MI)} mi`;
  if (want !== titleText) {
    if (title) { world.remove(title); disposeTree(title); }
    title = makeLabel([want], { bold: true, k: 1.2 });
    world.add(title);
    titleText = want;
  }
  title.position.set(0, CEIL_KM * vs * 1.1, 0);
}

// Labels keep a readable size in the room however large or small the model is made.
function sizeLabels() {
  const s = world.scale.x, line = Math.min(0.06, Math.max(0.011, 0.03 * radiusM));
  const fit = sp => { const u = sp.userData, h = line * u.rows * u.k / s; sp.scale.set(h * u.aspect, h, 1); };
  staticLabels.forEach(fit);
  for (const c of craft.values()) if (c.label) fit(c.label);
  if (title) fit(title);
  for (const o of staticGroup.children) if (o.userData.cityDots) o.material.size = line * 0.3;
}

// ───────────────────────── hands ─────────────────────────

const vec = p => new THREE.Vector3(p.x, p.y, p.z);
const spaceOf = src => src.gripSpace ?? src.targetRaySpace;

function onSelectStart(e) {
  const src = e.inputSource, hand = e.frame.getPose(spaceOf(src), refSpace);
  if (!hand) return;
  const aim = e.frame.getPose(src.targetRaySpace, refSpace);
  let ray = null;
  if (aim) {
    const q = aim.transform.orientation;
    ray = { from: vec(aim.transform.position), dir: new THREE.Vector3(0, 0, -1).applyQuaternion(new THREE.Quaternion(q.x, q.y, q.z, q.w)) };
  }
  grabs.set(src, { pos: vec(hand.transform.position), t0: performance.now(), travel: 0, ray, solo: grabs.size === 0 });
  if (grabs.size > 1) for (const g of grabs.values()) g.solo = false;
}

function onSelectEnd(e) {
  const g = grabs.get(e.inputSource);
  grabs.delete(e.inputSource);
  // A short pinch that didn't move is a tap: select what was being looked at (or clear).
  if (g && g.solo && g.ray && performance.now() - g.t0 < 600 && g.travel < 0.025) select(pickAlong(g.ray), false);
}

function pickAlong(ray) {
  let best = null, bestAngle = 3 * DEG;
  const at = new THREE.Vector3();
  for (const [id, c] of craft) {
    const angle = c.group.getWorldPosition(at).sub(ray.from).angleTo(ray.dir);
    if (angle < bestAngle) { bestAngle = angle; best = id; }
  }
  return best;
}

function handleHands(frame) {
  const moved = [];
  for (const [src, g] of grabs) {
    const pose = frame.getPose(spaceOf(src), refSpace);
    if (!pose) continue;
    const now = vec(pose.transform.position);
    g.travel += now.distanceTo(g.pos);
    moved.push({ g, from: g.pos, to: now });
    g.pos = now;
  }
  if (moved.length === 1) {
    // one hand: carry the model
    const { g, from, to } = moved[0];
    if (g.travel > 0.02) world.position.add(to.clone().sub(from));
  } else if (moved.length >= 2) {
    // two hands: the model follows the midpoint, turns with the hands and scales with their spread
    const [a, b] = moved;
    const v0 = b.from.clone().sub(a.from), v1 = b.to.clone().sub(a.to);
    const m0 = a.from.clone().add(b.from).multiplyScalar(0.5), m1 = a.to.clone().add(b.to).multiplyScalar(0.5);
    let f = v0.length() > 0.02 ? v1.length() / v0.length() : 1;
    f = Math.min(30 / radiusM, Math.max(0.08 / radiusM, f));        // 8 cm … 30 m radius
    const turn = Math.atan2(v1.x, v1.z) - Math.atan2(v0.x, v0.z);
    world.position.sub(m0).multiplyScalar(f).applyAxisAngle(new THREE.Vector3(0, 1, 0), turn).add(m1);
    world.rotation.y += turn;
    radiusM *= f;
    world.scale.setScalar(radiusM / R);
  }
}

// ───────────────────────── frame loop and session ─────────────────────────

function tick(_time, frame) {
  const now = Date.now();
  syncStatic();
  if (frame && refSpace) handleHands(frame);
  world.updateMatrixWorld(true);
  clipLocal.forEach((p, i) => (clipWorld[i] ??= new THREE.Plane()).copy(p).applyMatrix4(world.matrixWorld));
  updateAircraft(now);
  sizeLabels();
  const period = refreshSeconds * 1000;
  sweep.rotation.y = -((now % period) / period) * 2 * Math.PI;
  renderer.render(scene, camera);
}

function setup(onPage = false) {
  if (renderer) return;
  renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: onPage });
  renderer.localClippingEnabled = true;
  renderer.xr.enabled = true;
  scene = new THREE.Scene();
  scene.background = new THREE.Color(0x020806);
  camera = new THREE.PerspectiveCamera(60, 1, 0.02, 200);
  const floor = new THREE.GridHelper(12, 24, 0x124a2c, 0x0a2a1a);      // something to stand on
  scene.add(floor);
  world = new THREE.Group();
  staticGroup = new THREE.Group();
  sweep = new THREE.Group();
  stalks = dynamicLines(MAX_CRAFT * 2, false, 0.3);
  trailLines = dynamicLines(MAX_CRAFT * TRAIL * 2, true, 1);
  world.add(staticGroup, sweep, stalks, trailLines);
  scene.add(world);
}

function place() {
  radiusM = START.radius;
  world.position.set(START.x, START.y, START.z);
  world.rotation.set(0, 0, 0);
  if (R) world.scale.setScalar(radiusM / R);
}

async function enter() {
  setup();
  // Must be the first await after the tap, or the browser no longer counts it as user-initiated.
  session = await navigator.xr.requestSession("immersive-vr", { optionalFeatures: ["local-floor"] });
  place();
  await renderer.xr.setSession(session);
  refSpace = renderer.xr.getReferenceSpace();
  session.addEventListener("selectstart", onSelectStart);
  session.addEventListener("selectend", onSelectEnd);
  session.addEventListener("inputsourceschange", e => e.removed.forEach(s => grabs.delete(s)));
  session.addEventListener("end", () => {
    renderer.setAnimationLoop(null);
    session = null; refSpace = null; grabs.clear();
    button?.classList.remove("live");
  });
  button?.classList.add("live");
  renderer.setAnimationLoop(tick);
}

const button = document.getElementById("vrBtn");
const supported = navigator.xr ? await navigator.xr.isSessionSupported("immersive-vr").catch(() => false) : false;
if (supported) {
  button?.classList.add("on");
  window.blipVR = {
    toggle() {
      if (session) return session.end();
      return enter().catch(e => { console.warn("VR failed to start:", e); throw e; });
    },
  };
}

// ?xrtest — draws the headset scene on the page with an ordinary camera, to check it without a headset.
const test = new URLSearchParams(location.search).get("xrtest");
if (test != null) {
  setup(true);
  place();
  renderer.setPixelRatio(window.devicePixelRatio || 1);
  renderer.setSize(window.innerWidth, window.innerHeight);
  // Shown through a 2D canvas: headless browsers used for checking don't capture a WebGL canvas directly.
  const shown = document.createElement("canvas");
  shown.width = renderer.domElement.width; shown.height = renderer.domElement.height;
  Object.assign(shown.style, { position: "fixed", inset: "0", zIndex: 50 });
  document.body.append(shown);
  const copy = () => shown.getContext("2d").drawImage(renderer.domElement, 0, 0);
  camera.aspect = window.innerWidth / window.innerHeight;
  const views = { top: [0, 2.3, -0.84], low: [0.75, 1.12, -0.2], inside: [0, 1.05, -0.5] };
  camera.position.set(...(views[test] ?? [0, 1.5, 0]));
  camera.lookAt(START.x, START.y + (test === "low" ? 0.1 : 0), START.z);
  camera.updateProjectionMatrix();
  if (test === "inside") { radiusM = 3; world.position.set(0, 0.2, -0.5); }
  tick(0, null); copy();
  renderer.setAnimationLoop(t => { tick(t, null); copy(); });
  window.blipVRTest = { renderer, world, craft };
}
