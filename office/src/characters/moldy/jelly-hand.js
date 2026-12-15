import * as THREE from 'three';

export function createJellySkin(options = {}) {
  const material = new THREE.MeshPhongMaterial({
    color: 0xffffff,
    specular: 0x394642,
    shininess: 26,
    ...options,
  });
  material.userData.outlineParameters = { visible: false };
  // The soft internal reflection lags the shell during a turn. Only light
  // moves here, so prop contact, the silhouette and palm dimensions stay fixed.
  material.userData.gelLag = new THREE.Vector2();
  material.userData.leftPad = new THREE.Vector3(3, 3, 3);
  material.userData.rightPad = new THREE.Vector3(3, 3, 3);
  material.onBeforeCompile = (shader) => {
    for (const key of ['gelLag', 'leftPad', 'rightPad'])
      shader.uniforms[key] = { value: material.userData[key] };
    shader.vertexShader = 'varying vec3 gelLocal;\n' + shader.vertexShader.replace(
      '#include <begin_vertex>', '#include <begin_vertex>\n gelLocal = position;');
    shader.uniforms.gelPalm = { value: material.userData.palm ? 1 : 0 };
    shader.fragmentShader = 'uniform float gelPalm; uniform vec2 gelLag; uniform vec3 leftPad, rightPad; varying vec3 gelLocal;\n' + shader.fragmentShader;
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
      vec3 pigment = diffuseColor.rgb;
      float intensity = clamp(dot(outgoingLight, vec3(.22,.68,.10)), .12, 1.);
      float rim = .29 * smoothstep(.32, .95, edge) + .17 * exp(-pow(abs(edge - .58) / .13, 2.));
      vec2 glint = (reflection.xy - vec2(-.54,.54)) / vec2(.175,.071);
      softbox += .84 * exp(-dot(glint,glint)) * smoothstep(.05,.46,reflection.z);
      if (gelPalm < .5) {
        float h = gelLocal.y + dot(gelLocal.xz, gelLag);
        float pool = exp(-pow(abs(h - .125) / .085, 2.));
        float bounce = exp(-pow(abs(h - .052) / .045, 2.));
        float pad = min(distance(gelLocal,leftPad),distance(gelLocal,rightPad));
        float contact = 1. - smoothstep(.085,.215,pad);
        outgoingLight = mix(outgoingLight, pigment * (.68 + .45 * intensity), .28 * dye);
        float underlight = exp(-pow(abs(h - .185) / .032, 2.));
        float transmitted = smoothstep(.18, .79, edge) * (1. - smoothstep(.78, 1., edge));
        outgoingLight *= 1. - dye * (.24 * contact + .25 * pool);
        outgoingLight += dye * (.065 * underlight + transmitted * .19) * pigment;
        outgoingLight += dye * intensity * (pigment * (.19 * pool + .25 * edge) + .20 * bounce);
      } else {
        rim *= .32;
        softbox *= .36;
        outgoingLight = mix(outgoingLight, pigment, .28 * dye);
      }
      outgoingLight += dye * vec3(.95, .99, 1.) * (.3 + .87 * intensity) * (softbox + rim);
      #include <opaque_fragment>
    `);
  };
  material.customProgramCacheKey = () => 'moldy-soft-gel-v2';
  return material;
}

// Work in units of body width. Only the shoulder follows the proportions of the
// torso. Each cross section is swept perpendicular to a constant-length arc.
export const ARM_LENGTH = .70;
const ROOT_RADIUS = .096;
const PAD_RADIUS = .114;
export const REST_PALM = Object.freeze({ x: .46, y: .16, z: .49 });
export const SHOULDER_Y = .44;
export const ARM_ROWS = 24;
export const ARM_SIDES = 16;
const last = 1 + (ARM_ROWS - 1) * ARM_SIDES;
// Ring sizes depend only on distance along the arm, never on the pose.
const radii = Array.from({ length: ARM_ROWS }, (_, row) => {
  const t = row / ARM_ROWS;
  const radius = THREE.MathUtils.lerp(ROOT_RADIUS, PAD_RADIUS, t * t * (3 - 2 * t));
  const cap = Math.max(0, 1 - ARM_LENGTH * Math.min(t, 1 - t) / radius);
  return radius * Math.sqrt(1 - cap * cap);
});
const indices = [];
const cos = [], sin = [];
for (let j = 0; j < ARM_SIDES; j++) {
  const a = j * 2 * Math.PI / ARM_SIDES;
  cos.push(Math.cos(a)); sin.push(Math.sin(a));
  const k = (j + 1) % ARM_SIDES;
  indices.push(0, 1 + k, 1 + j, last, last - ARM_SIDES + j, last - ARM_SIDES + k);
  for (let row = 1; row < ARM_ROWS - 1; row++) {
    const start = 1 + (row - 1) * ARM_SIDES;
    const x = start + j, y = start + k;
    indices.push(x, y, x + ARM_SIDES, y, y + ARM_SIDES, x + ARM_SIDES);
  }
}

// Half the angle swept by an arc of length L satisfies sin(a)/a = chord/L.
function halfAngle(chord) {
  let low = 0, high = Math.PI;
  for (let n = 0; n < 17; n++) {
    const a = (low + high) * .5;
    if (ARM_LENGTH * Math.sin(a) > chord * a) low = a;
    else high = a;
  }
  return (low + high) * .5;
}

export function createJellyHand(material, side, character) {
  const mount = new THREE.Group();
  const geometry = new THREE.BufferGeometry();
  const points = new THREE.BufferAttribute(new Float32Array(3 * (last + 1)), 3).setUsage(THREE.DynamicDrawUsage);
  geometry.setAttribute('position', points);
  geometry.setIndex(indices);
  geometry.boundingSphere = new THREE.Sphere(new THREE.Vector3(), ARM_LENGTH + PAD_RADIUS);
  const mesh = new THREE.Mesh(geometry, material);
  material.userData.palm = true;
  if (material.isMeshPhongMaterial) {
    material.specular.setHex(0x1d2623);
    material.shininess = 13;
  }
  mesh.userData.character = character;
  mesh.castShadow = mesh.receiveShadow = true;
  mesh.matrixAutoUpdate = false;
  mount.add(mesh);
  const cuff = new THREE.Group();
  const down = new THREE.Vector3(0, -1, 0);
  mesh.add(cuff);

  const shoulder = new THREE.Vector3(side * .34, SHOULDER_Y, .276), tip = new THREE.Vector3(), axis = new THREE.Vector3();
  const bow = new THREE.Vector3(), normal = new THREE.Vector3(), tangent = new THREE.Vector3();
  const center = new THREE.Vector3(), radial = new THREE.Vector3(), vertex = new THREE.Vector3();
  const inverse = new THREE.Matrix4(), basis = new THREE.Matrix3();
  const lastTarget = new THREE.Vector3(), wrist = new THREE.Vector3(), palm = new THREE.Vector3();
  const scale = new THREE.Vector3();
  const previousAxis = new THREE.Vector3(Infinity, 0, 0), previousBow = new THREE.Vector3();
  let previousLength = 0, typing = false, underhand = 0;
  function aim(target, widthScale, reserve = 0) {
    mount.updateWorldMatrix(true, false);
    const width = widthScale || scale.setFromMatrixScale(mount.matrixWorld).x;
    basis.setFromMatrix4(mount.matrixWorld).multiplyScalar(1 / width);
    axis.subVectors(target, shoulder).applyMatrix3(basis);
    const chord = axis.length();
    if (chord < 1e-6) axis.set(side, 0, 0).applyMatrix3(basis).normalize();
    else axis.divideScalar(chord);
    const length = Math.min(chord, ARM_LENGTH - Math.max(.007, reserve));
    tip.copy(axis).multiplyScalar(length);
    return width;
  }

  function limit(target, widthScale, out, reserve = 0) {
    aim(target, widthScale, reserve);
    return out.copy(tip).applyMatrix3(basis.invert()).add(shoulder);
  }

  function sweep(length) {
    const a = halfAngle(length);
    const r = ARM_LENGTH / (2 * a);
    const mid = Math.cos(a);
    points.setXYZ(0, 0, 0, 0);
    points.setXYZ(last, tip.x, tip.y, tip.z);
    normal.crossVectors(axis, bow).normalize();
    for (let i = 1; i < ARM_ROWS; i++) {
      const t = i / ARM_ROWS;
      const theta = a * (2 * t - 1);
      const s = Math.sin(theta), c = Math.cos(theta);
      center.copy(axis).multiplyScalar(.5 * length + r * s).addScaledVector(bow, r * (c - mid));
      radial.copy(bow).multiplyScalar(c).addScaledVector(axis, s);
      if (i === ARM_ROWS / 3) {
        cuff.position.copy(center);
        cuff.quaternion.setFromUnitVectors(down, tangent.copy(axis).multiplyScalar(c).addScaledVector(bow, -s));
      }
      if (i === ARM_ROWS - 4) palm.copy(center);
      const radius = radii[i];
      for (let j = 0; j < ARM_SIDES; j++) {
        vertex.copy(center).addScaledVector(radial, radius * cos[j]).addScaledVector(normal, radius * sin[j]);
        points.setXYZ(1 + (i - 1) * ARM_SIDES + j, vertex.x, vertex.y, vertex.z);
      }
    }
    points.needsUpdate = true;
    geometry.computeVertexNormals();
  }

  function repose(widthScale) {
    const width = aim(lastTarget, widthScale);
    // Bend to the outside of the belly. Keep the leading edge of the elbow
    // behind the grip so a raised hand doesn't sweep through a held object.
    // Keep the relaxed elbow clear of the floor on the widest body.
    // Blend into a palm-up hold by rolling the bend around the same chord.
    const hang = typing ? 0 :
      THREE.MathUtils.smoothstep(lastTarget.z, .14, .43) *
      THREE.MathUtils.smoothstep(side * lastTarget.x, .24, .455) *
      (1 - THREE.MathUtils.smoothstep(lastTarget.z, .54, .72)) *
      (1 - THREE.MathUtils.smoothstep(lastTarget.y, .26, .54));
    bow.set(side, typing ? .3 : -.12 + .09 * hang, -.42 + .18 * hang).applyMatrix3(basis);
    if (underhand > 0) {
      vertex.set(side * .12, -1, .02).applyMatrix3(basis).normalize();
      bow.lerp(vertex, underhand);
    }
    bow.addScaledVector(axis, -bow.dot(axis));
    if (bow.lengthSq() < 1e-6) {
      bow.set(0, -1, 0).applyMatrix3(basis);
      bow.addScaledVector(axis, -bow.dot(axis));
    }
    bow.normalize();
    tangent.copy(shoulder).applyMatrix4(mount.matrixWorld);
    mesh.matrix.makeScale(width, width, width).setPosition(tangent);
    mesh.matrix.premultiply(inverse.copy(mount.matrixWorld).invert());
    mesh.matrixWorldNeedsUpdate = true;
    wrist.copy(tip);
    const length = tip.length();
    if (previousAxis.distanceToSquared(axis) < 1e-14 && previousBow.distanceToSquared(bow) < 1e-14 &&
        Math.abs(length - previousLength) < 1e-8) return;
    previousAxis.copy(axis);
    previousBow.copy(bow);
    previousLength = length;
    sweep(length);
  }
  function update(target, widthScale = 0, atKeyboard = false, cradle = 0) {
    underhand = cradle;
    typing = atKeyboard;
    lastTarget.copy(target);
    repose(widthScale);
  }
  function tipWorld(out) { return mount.localToWorld(out.copy(wrist).applyMatrix4(mesh.matrix)); }
  function palmWorld(out) { return mount.localToWorld(out.copy(palm).applyMatrix4(mesh.matrix)); }
  return { mount, mesh, cuff, update, repose, limit, tipWorld, palmWorld };
}
