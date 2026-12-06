import * as THREE from 'three';

// The room's lights already change with time of day. A soft rim adds the thin,
// back-lit jelly edge without putting the face or the palms in a transparent pass.
export function createJellySkin(options = {}) {
  const material = new THREE.MeshPhongMaterial({
    color: 0xffffff,
    specular: 0x394642,
    shininess: 26,
    ...options,
  });
  material.userData.outlineParameters = { visible: false };
  material.onBeforeCompile = (shader) => {
    shader.uniforms.gelPalm = { value: material.userData.palm ? 1 : 0 };
    shader.fragmentShader = 'uniform float gelPalm;\n' + shader.fragmentShader;
    shader.fragmentShader = shader.fragmentShader.replace('#include <opaque_fragment>', `
      vec3 towardEye = normalize(vViewPosition);
      vec3 reflection = reflect(-towardEye, normal);
      float edge = 1.0 - clamp(dot(towardEye, normal), 0.0, 1.0);
      float dye = smoothstep(.038, .29, dot(diffuseColor.rgb, vec3(.2126, .7152, .0722)));
      vec2 sky = (reflection.xy - vec2(-.44, .63)) / vec2(.57, .36);
      vec2 panel = (reflection.xy - vec2(-.58, .58)) / vec2(.30, .15);
      float softbox = (.23 * exp(-dot(sky, sky)) + .13 * exp(-dot(panel, panel))) * smoothstep(-.13, .55, reflection.z);
      // A broad sky return over the soft pad does not draw a narrow stripe
      // along the forearm when two characters extend their hands side by side.
      float palmGlow = .10 * smoothstep(.12, 1., dot(normal, normalize(vec3(-.40, .63, .66))));
      softbox = mix(softbox, palmGlow, gelPalm);
      float rim = .17 * smoothstep(.30, 1., edge) + .08 * exp(-pow((edge - .61) / .16, 2.));
      rim = mix(rim, .080 * smoothstep(.20, .98, edge), gelPalm);
      outgoingLight = mix(outgoingLight, diffuseColor.rgb, .33 * dye);
      outgoingLight += dye * vec3(.91, .96, .94) * (softbox + rim);
      #include <opaque_fragment>
    `);
  };
  material.customProgramCacheKey = () => 'moldy-soft-gel-v1';
  return material;
}

const ROWS = 20;
const SIDES = 20;
const LAST = 1 + (ROWS - 1) * SIDES;
const cos = Float32Array.from({ length: SIDES }, (_, i) => Math.cos(i * 2 * Math.PI / SIDES));
const sin = Float32Array.from({ length: SIDES }, (_, i) => Math.sin(i * 2 * Math.PI / SIDES));
const along = Float32Array.from({ length: ROWS + 1 }, (_, i) => .5 - .5 * Math.cos(Math.PI * i / ROWS));
const indices = [];
for (let j = 0; j < SIDES; ++j) {
  const n = (j + 1) % SIDES;
  indices.push(0, 1 + n, 1 + j);
  for (let row = 0; row < ROWS - 2; ++row) {
    const start = 1 + row * SIDES;
    indices.push(start + j, start + n, start + SIDES + j,
      start + n, start + SIDES + n, start + SIDES + j);
  }
  indices.push(LAST - SIDES + j, LAST - SIDES + n, LAST);
}

// A single closed, welded surface from the buried shoulder to the contact point.
// Its profile has one soft taper. Stretch changes the path, never the number of
// lobes. Compressing the end shortens the round cap while keeping the pole pinned.
export function createJellyHand(material, side, character) {
  const geometry = new THREE.BufferGeometry();
  const points = new THREE.Float32BufferAttribute(new Float32Array((LAST + 1) * 3), 3);
  const normals = new THREE.Float32BufferAttribute(new Float32Array((LAST + 1) * 3), 3);
  points.setUsage(THREE.DynamicDrawUsage);
  normals.setUsage(THREE.DynamicDrawUsage);
  geometry.setAttribute('position', points);
  geometry.setAttribute('normal', normals);
  geometry.setIndex(indices);
  geometry.boundingSphere = new THREE.Sphere();
  const mesh = new THREE.Mesh(geometry, material);
  material.userData.palm = true;
  if (material.isMeshPhongMaterial) {
    material.specular.setHex(0x1d2623);
    material.shininess = 13;
  }
  mesh.userData.character = character;
  mesh.castShadow = mesh.receiveShadow = true;

  const root = new THREE.Vector3(side * .357, .407, .057);
  const first = new THREE.Vector3(), second = new THREE.Vector3(), axis = new THREE.Vector3();
  const bow = new THREE.Vector3();
  const u = new THREE.Vector3(), v = new THREE.Vector3();
  const oldTip = new THREE.Vector3(Infinity, 0, 0);
  let oldSqueeze = -1;
  let oldRaisedWrist = false;
  function update(tip, squeeze = 0, raisedWrist = false) {
    squeeze = THREE.MathUtils.clamp(squeeze, 0, 1);
    if (oldRaisedWrist === raisedWrist && oldTip.distanceToSquared(tip) < 1e-12 && Math.abs(squeeze - oldSqueeze) < .0001) return;
    oldTip.copy(tip);
    oldSqueeze = squeeze;
    oldRaisedWrist = raisedWrist;
    // The shoulder slides a little forward beneath the skin when reaching
    // across the belly. This keeps the exposed arm short and the bend low.
    const around = THREE.MathUtils.smoothstep(tip.z, .12, .59);
    root.set(side * (.343 - .021 * around), .384 + .065 * Math.max(0, tip.y - .39),
      .096 + .15 * around);
    const length = root.distanceTo(tip);
    mesh.visible = length > .001;
    if (!mesh.visible) return;
    const reach = THREE.MathUtils.smoothstep(length, .25, .58);
    axis.subVectors(tip, root).normalize();
    // Typing clears the near desk edge before the soft palm dips to a key.
    bow.set(side * .13, raisedWrist ? .24 : -.055 - around * .027, .036);
    // Bend across the chord only. A wrist folded close to the body must not
    // double back on its own cap and make a dimple in the outside silhouette.
    bow.addScaledVector(axis, -bow.dot(axis));
    bow.clampLength(0, length * (.07 * THREE.MathUtils.smoothstep(length, .11, .23) + (raisedWrist ? .31 : .19) * reach));
    first.lerpVectors(root, tip, 1 / 3).addScaledVector(bow, 1.30);
    second.lerpVectors(root, tip, 2 / 3).addScaledVector(bow, 1.38);
    const arcLength = .5 * (length + root.distanceTo(first) + first.distanceTo(second) + second.distanceTo(tip));
    const startCap = Math.min(.102, .35 * arcLength);
    const endCap = Math.min(.092, .38 * arcLength) * (1 - squeeze * .40);

    u.set(0, 0, 1);
    for (let row = 0; row <= ROWS; ++row) {
      const t = along[row], a = 1 - t;
      const w0 = a * a * a, w1 = 3 * a * a * t, w2 = 3 * a * t * t, w3 = t * t * t;
      const x = w0 * root.x + w1 * first.x + w2 * second.x + w3 * tip.x;
      const y = w0 * root.y + w1 * first.y + w2 * second.y + w3 * tip.y;
      const z = w0 * root.z + w1 * first.z + w2 * second.z + w3 * tip.z;
      axis.set(
        a * a * (first.x - root.x) + 2 * a * t * (second.x - first.x) + t * t * (tip.x - second.x),
        a * a * (first.y - root.y) + 2 * a * t * (second.y - first.y) + t * t * (tip.y - second.y),
        a * a * (first.z - root.z) + 2 * a * t * (second.z - first.z) + t * t * (tip.z - second.z)
      );
      if (axis.lengthSq() < 1e-12) axis.set(side, 0, 0);
      axis.normalize();
      // Transport the cross section down the curve. It cannot snap to a new
      // world axis when the wrist passes a vertical or camera-facing tangent.
      u.addScaledVector(axis, -u.dot(axis));
      if (u.lengthSq() < 1e-10) u.set(0, 1, 0).addScaledVector(axis, -axis.y);
      u.normalize();
      v.crossVectors(axis, u);
      if (row === 0 || row === ROWS) {
        const i = row === 0 ? 0 : LAST, sign = row === 0 ? -1 : 1;
        points.setXYZ(i, x, y, z);
        normals.setXYZ(i, sign * axis.x, sign * axis.y, sign * axis.z);
        continue;
      }
      const wrist = THREE.MathUtils.smoothstep(t, .16, .69);
      const pad = THREE.MathUtils.smoothstep(t, .52, .93);
      const radius = (.102 - .019 * wrist + .009 * pad) * (1 + .11 * squeeze * pad);
      // Use actual distance to the contact point. Bézier parameter speed varies
      // between the drooped and reaching poses; an axial estimate creates cones.
      const dRoot = Math.hypot(x - root.x, y - root.y, z - root.z);
      const dTip = Math.hypot(x - tip.x, y - tip.y, z - tip.z);
      const start = Math.max(0, 1 - dRoot / Math.max(.001, startCap));
      const end = Math.max(0, 1 - dTip / Math.max(.001, endCap));
      const cap = Math.sqrt(Math.max(0, 1 - Math.max(start * start, end * end)));
      // A dangling hand has a single oval profile like the drawn mitten. With
      // reach it unfolds into a gently tapering arm with a broad rounded pad.
      const egg = .111 * Math.min(1, length / .15) * Math.sqrt(4 * t * (1 - t))
        * (.90 + .19 * t) * (1 + .08 * squeeze * pad);
      const profile = egg * (1 - reach) + radius * cap * reach;
      const ru = profile * (.96 - .12 * pad - .04 * squeeze * pad);
      const rv = profile * (1 + .045 * pad);
      const base = 1 + (row - 1) * SIDES;
      for (let j = 0; j < SIDES; ++j) {
        const du = ru * cos[j], dv = rv * sin[j];
        points.setXYZ(base + j, x + u.x * du + v.x * dv,
          y + u.y * du + v.y * dv, z + u.z * du + v.z * dv);
      }
    }
    // Welded angular neighbours give uninterrupted shading over the entire palm.
    const xyz = points.array;
    for (let row = 1; row < ROWS; ++row) {
      const base = 1 + (row - 1) * SIDES;
      for (let j = 0; j < SIDES; ++j) {
        const i = base + j;
        const a = 3 * (base + (j + SIDES - 1) % SIDES), b = 3 * (base + (j + 1) % SIDES);
        const c = 3 * (row === 1 ? 0 : i - SIDES), d = 3 * (row === ROWS - 1 ? LAST : i + SIDES);
        const ax = xyz[b] - xyz[a], ay = xyz[b + 1] - xyz[a + 1], az = xyz[b + 2] - xyz[a + 2];
        const dx = xyz[d] - xyz[c], dy = xyz[d + 1] - xyz[c + 1], dz = xyz[d + 2] - xyz[c + 2];
        const nx = ay * dz - az * dy, ny = az * dx - ax * dz, nz = ax * dy - ay * dx;
        const inv = 1 / (Math.sqrt(nx * nx + ny * ny + nz * nz) || 1);
        normals.setXYZ(i, nx * inv, ny * inv, nz * inv);
      }
    }
    points.needsUpdate = normals.needsUpdate = true;
    const bounds = geometry.boundingSphere;
    bounds.center.lerpVectors(root, tip, .5);
    bounds.radius = Math.max(bounds.center.distanceTo(first), bounds.center.distanceTo(second), length * .5) + .135;
  }
  update(new THREE.Vector3(side * .51, .21, .10));
  return { mesh, update };
}
