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
const ARM_LENGTH = .72;
const ELBOW_RESERVE = .015;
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

// Solve the arc length of a quadratic bend once per pose. The wrist changes
// direction inside the same length of material, including when the shoulder is hidden.
function bendForChord(chord) {
  let low = 0, high = ARM_LENGTH * 2;
  for (let step = 0; step < 14; step++) {
    const height = (low + high) / 2;
    const arc = .5 * (Math.hypot(chord, height) + chord * chord / height * Math.asinh(height / chord));
    if (arc < ARM_LENGTH) low = height;
    else high = height;
  }
  return (low + high) / 8;
}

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
  const toPose = new THREE.Matrix3(), fromPose = new THREE.Matrix3();
  const previousPose = new THREE.Matrix3();
  const forward = new THREE.Vector3(), axis = new THREE.Vector3();
  const bow = new THREE.Vector3();
  const u = new THREE.Vector3(), v = new THREE.Vector3();
  const fallback = new THREE.Vector3();
  const vertex = new THREE.Vector3();
  const tip = new THREE.Vector3(), resolved = new THREE.Vector3();
  const oldTip = new THREE.Vector3(Infinity, 0, 0);
  let oldSqueeze = -1;
  let oldRaisedWrist = false;
  function measurePose(widthScale) {
    mesh.updateWorldMatrix(true, false);
    toPose.setFromMatrix4(mesh.matrixWorld);
    const [x, y, z] = toPose.elements;
    toPose.multiplyScalar(1 / (widthScale || Math.hypot(x, y, z)));
  }
  function aim(target, roomForBend = 0) {
    // The shoulder can turn just beneath the body surface as the elbow comes forward.
    const around = THREE.MathUtils.smoothstep(target.z, .12, .59);
    root.set(side * (.357 - .045 * around), .414 + .16 * Math.max(0, target.y - .39),
      .105 + .215 * around).applyMatrix3(toPose);
    tip.copy(target).applyMatrix3(toPose);
    forward.subVectors(tip, root);
    if (forward.lengthSq() < .000001) forward.copy(fallback.set(side * .001, 0, 0).applyMatrix3(toPose));
    forward.clampLength(0, ARM_LENGTH - Math.max(ELBOW_RESERVE, roomForBend));
    tip.copy(root).add(forward);
  }
  function limit(target, widthScale, out, roomForBend = 0) {
    measurePose(widthScale);
    fromPose.copy(toPose).invert();
    aim(target, roomForBend);
    return out.copy(tip).applyMatrix3(fromPose);
  }
  function update(target, squeeze = 0, raisedWrist = false, widthScale = 0) {
    squeeze = THREE.MathUtils.clamp(squeeze, 0, 1);
    measurePose(widthScale);
    if (oldRaisedWrist === raisedWrist && oldTip.distanceToSquared(target) < 1e-12
      && previousPose.equals(toPose) && Math.abs(squeeze - oldSqueeze) < .0001) return resolved;
    oldTip.copy(target);
    previousPose.copy(toPose);
    oldSqueeze = squeeze;
    oldRaisedWrist = raisedWrist;
    fromPose.copy(toPose).invert();
    aim(target);
    const chord = forward.length();
    resolved.copy(tip).applyMatrix3(fromPose);
    axis.copy(forward).normalize();
    // Short reaches fold inward. Typing lifts the elbow to clear the desk edge.
    const extended = THREE.MathUtils.smoothstep(chord, .26, .63);
    bow.set(side * (-.50 + .45 * extended), raisedWrist ? .63 : -.15, -.32 + .19 * extended).applyMatrix3(toPose);
    bow.addScaledVector(axis, -bow.dot(axis));
    if (bow.lengthSq() < 1e-8) {
      bow.set(0, 0, 1).addScaledVector(axis, -axis.z);
      if (bow.lengthSq() < 1e-8) bow.set(0, 1, 0);
    }
    bow.setLength(bendForChord(chord));
    const startCap = .102;
    const endCap = .092;

    u.set(0, 0, 1).applyMatrix3(toPose);
    for (let row = 0; row <= ROWS; ++row) {
      const t = along[row], bend = 4 * t * (1 - t);
      const x = root.x + t * forward.x + bend * bow.x;
      const y = root.y + t * forward.y + bend * bow.y;
      const z = root.z + t * forward.z + bend * bow.z;
      axis.copy(forward).addScaledVector(bow, 4 * (1 - 2 * t)).normalize();
      // Transport the cross section down the curve. It cannot snap to a new
      // world axis when the wrist passes a vertical or camera-facing tangent.
      u.addScaledVector(axis, -u.dot(axis));
      if (u.lengthSq() < 1e-10) u.set(0, 1, 0).addScaledVector(axis, -axis.y);
      u.normalize();
      v.crossVectors(axis, u);
      if (row === 0 || row === ROWS) {
        const i = row === 0 ? 0 : LAST, sign = row === 0 ? -1 : 1;
        vertex.set(x, y, z).applyMatrix3(fromPose);
        points.setXYZ(i, vertex.x, vertex.y, vertex.z);
        normals.setXYZ(i, sign * axis.x, sign * axis.y, sign * axis.z);
        continue;
      }
      const wrist = THREE.MathUtils.smoothstep(t, .16, .69);
      const pad = THREE.MathUtils.smoothstep(t, .52, .93);
      const radius = (.108 - .016 * wrist + .014 * pad) * (1 + .11 * squeeze * pad);
      // Measure the round caps from the actual tips so bends keep their thickness.
      const dRoot = Math.hypot(x - root.x, y - root.y, z - root.z);
      const dTip = Math.hypot(x - tip.x, y - tip.y, z - tip.z);
      const start = Math.max(0, 1 - dRoot / Math.max(.001, startCap));
      const end = Math.max(0, 1 - dTip / Math.max(.001, endCap));
      const cap = Math.sqrt(Math.max(0, 1 - Math.max(start * start, end * end)));
      const profile = radius * cap;
      const ru = profile * (.96 - .12 * pad - .04 * squeeze * pad);
      const rv = profile * (1 + .045 * pad);
      const base = 1 + (row - 1) * SIDES;
      for (let j = 0; j < SIDES; ++j) {
        const du = ru * cos[j], dv = rv * sin[j];
        vertex.set(x + u.x * du + v.x * dv, y + u.y * du + v.y * dv, z + u.z * du + v.z * dv).applyMatrix3(fromPose);
        points.setXYZ(base + j, vertex.x, vertex.y, vertex.z);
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
    geometry.computeBoundingSphere();
    return resolved;
  }
  update(new THREE.Vector3(side * .51, .21, .10));
  return { mesh, update, limit };
}
