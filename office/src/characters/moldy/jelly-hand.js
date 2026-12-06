import * as THREE from 'three';
import { radiusAt } from './surface';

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

// Both poles and the whole silhouette belong to one rigid, rounded mitten.
const LENGTH = .39;
const RADIUS = .12;
const EXPOSED = LENGTH - .065;
const down = new THREE.Vector3(0, -1, 0);

export function createJellyHand(material, side, character) {
  const mount = new THREE.Group();
  const geometry = new THREE.SphereGeometry(1, 24, 16);
  geometry.scale(RADIUS, LENGTH / 2, RADIUS);
  geometry.translate(0, -LENGTH / 2, 0);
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

  const surface = new THREE.Vector3(), tip = new THREE.Vector3();
  const axis = new THREE.Vector3(), base = new THREE.Vector3();
  const rotation = new THREE.Quaternion(), scale = new THREE.Vector3();
  const inverse = new THREE.Matrix4();
  function aim(target, widthScale, reserve = 0) {
    // Roll the joint around the side of the torso as the employee raises a hand
    // or brings it in front. Keep the back of the mitten seated inside the skin.
    const y = THREE.MathUtils.clamp(target.y, .23, .95);
    const angle = THREE.MathUtils.clamp(Math.atan2(target.z, Math.max(.10, side * target.x)), -.65, 1.36);
    const radius = radiusAt(y);
    surface.set(side * radius * Math.cos(angle), y, radius * Math.sin(angle));
    mount.localToWorld(surface);
    mount.localToWorld(tip.copy(target));
    axis.subVectors(tip, surface);
    const distance = axis.length();
    if (distance > .00001) axis.divideScalar(distance);
    else axis.set(side * Math.cos(angle), 0, Math.sin(angle)).transformDirection(mount.matrixWorld);
    const width = widthScale || mount.getWorldScale(scale).x;
    tip.copy(surface).addScaledVector(axis, Math.min(distance, (EXPOSED - reserve) * width));
    return width;
  }
  function limit(target, widthScale, out, reserve = 0) {
    aim(target, widthScale, reserve);
    return mount.worldToLocal(out.copy(tip));
  }
  const lastTarget = new THREE.Vector3();
  function repose(widthScale) {
    const width = aim(lastTarget, widthScale);
    base.copy(tip).addScaledVector(axis, -LENGTH * width);
    rotation.setFromUnitVectors(down, axis);
    mesh.matrix.compose(base, rotation, scale.setScalar(width));
    // Cancel nonuniform body scaling so a tall body or a turn cannot elongate the hand.
    mesh.matrix.premultiply(inverse.copy(mount.matrixWorld).invert());
    mesh.matrixWorldNeedsUpdate = true;
  }
  function update(target, widthScale = 0) {
    lastTarget.copy(target);
    repose(widthScale);
  }
  function tipWorld(out) {
    return mesh.localToWorld(out.set(0, -LENGTH, 0));
  }
  return { mount, mesh, update, repose, limit, tipWorld };
}
