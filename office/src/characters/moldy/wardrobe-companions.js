// The original 3d-moldy sewn cushion and felt coaster. The drinking cup belongs to its scene action.
import * as THREE from "three";
import { RoundedBoxGeometry } from "three/addons/geometries/RoundedBoxGeometry.js";
const felt = {
  roughness: 0.96,
  sheen: 0.36,
  sheenColor: "#c5cd98",
  sheenRoughness: 0.91,
};
export function buildCompanionProp(kit, id) {
  if (id !== "pea-pod-cushion" && id !== "leaf-coaster") return null;
  function surface(color, finish) {
    return kit.surface(
      "wardrobe-companion:" + color,
      () =>
        new THREE.MeshPhysicalMaterial({ color, roughness: 0.8, ...finish }),
    );
  }
  function add(parent, geo, material, x = 0, y = 0, z = 0) {
    const obj = new THREE.Mesh(geo, material);
    obj.position.set(x, y, z);
    obj.castShadow = obj.receiveShadow = true;
    parent.add(obj);
    return obj;
  }
  function ellipsoid(parent, xyz, radii, material) {
    const m = add(
      parent,
      new THREE.SphereGeometry(1, 28, 20),
      material,
      ...xyz,
    );
    m.scale.set(...radii);
    return m;
  }
  function roundBox(parent, xyz, dims, radius, material) {
    return add(
      parent,
      new RoundedBoxGeometry(...dims, 3, radius),
      material,
      ...xyz,
    );
  }
  function thread(parent, points, radius, material) {
    const curve = new THREE.CatmullRomCurve3(
      points.map((v) => new THREE.Vector3(...v)),
    );
    return add(
      parent,
      new THREE.TubeGeometry(
        curve,
        Math.max(8, points.length * 3),
        radius,
        6,
        false,
      ),
      material,
    );
  }
  function relief(parent, shape, depth, bevel, material) {
    const geo = new THREE.ExtrudeGeometry(shape, {
      depth,
      bevelEnabled: true,
      bevelThickness: bevel,
      bevelSize: bevel,
      bevelSegments: 3,
      curveSegments: 16,
    });
    return add(parent, geo, material);
  }

  // The pale peas and the green shell are sewn panels of ONE inflated form. At
  // the middle, a fabric dart pinches the two humps together underneath the piping.
  function pod() {
    const g = new THREE.Group(),
      rings = 48,
      panelSteps = [15, 15],
      positions = [],
      colors = [],
      uvs = [],
      indices = [];
    const fill = new THREE.Color("#afd8a5"),
      wrap = new THREE.Color("#73ac83");
    const piping = surface("#94bea0", felt),
      threadColor = surface("#c5d7aa", felt);
    const dye = new THREE.Color(),
      rimFront = [],
      rimBack = [];
    function section(u, angle) {
      const end = Math.pow(Math.max(0, 1 - u * u), 0.63),
        top = Math.sin(angle),
        front = Math.cos(angle);
      const dart = Math.exp(-Math.pow((u - 0.02) / 0.17, 2));
      const base = 0.026 * u * u - 0.003 + 0.0035 * u;
      const back = 0.081 * end * (1 - 0.1 * dart),
        nose = 0.074 * end * (1 - 0.07 * dart);
      const depth = front > 0 ? nose : back;
      const loft =
        top > 0 ? 0.082 * end * (1 - 0.38 * dart + 0.03 * u) : 0.064 * end;
      return [0.2 * u, base + top * loft, -0.012 * u * u + front * depth];
    }
    for (let i = 0; i <= rings; i++) {
      const u = -Math.cos((Math.PI * i) / rings),
        end = Math.abs(u);
      // Wrapped tips rise around the filling. A lower lip on one side keeps the
      // two plush bulges readable without turning the front into a rigid bowl.
      const gather = end * end * end;
      const frontRim = -0.17 + 0.99 * gather + 0.12 * u,
        backRim = 2.95 - 0.78 * gather;
      rimFront.push(section(u, frontRim));
      rimBack.push(section(u, backRim));
      const limits = [frontRim, backRim, frontRim + 2 * Math.PI];
      for (let panel = 0; panel < 2; panel++) {
        for (let j = 0; j <= panelSteps[panel]; j++) {
          const t = j / panelSteps[panel],
            angle = limits[panel] + (limits[panel + 1] - limits[panel]) * t;
          const pos = section(u, angle);
          positions.push(...pos);
          const shade =
            panel === 0
              ? 0.045 * Math.exp(-Math.pow((u - 0.02) / 0.15, 2))
              : 0.045 * (1 - Math.sin(Math.PI * t));
          dye.copy(panel === 0 ? fill : wrap).multiplyScalar(1 - shade);
          colors.push(dye.r, dye.g, dye.b);
          uvs.push((u + 1) * 3, angle * 1.3);
          if (i < rings && j < panelSteps[panel]) {
            const k = positions.length / 3 - 1,
              next = k + panelSteps[0] + panelSteps[1] + 2;
            indices.push(k, next, k + 1, k + 1, next, next + 1);
          }
        }
      }
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute(
      "position",
      new THREE.Float32BufferAttribute(positions, 3),
    );
    geometry.setAttribute("color", new THREE.Float32BufferAttribute(colors, 3));
    geometry.setAttribute("uv", new THREE.Float32BufferAttribute(uvs, 2));
    geometry.setIndex(indices);
    geometry.computeVertexNormals();
    const cloth = new THREE.MeshPhysicalMaterial({
      color: "#ffffff",
      roughness: 0.96,
      ...felt,
      vertexColors: true,
    });
    // A fine knitted nap is only apparent in close-up. Mipmapping averages the
    // fibers at office scale; the stitched outline still reads from across the room.
    const w = 48,
      h = 48,
      data = new Uint8Array(w * h * 4);
    for (let y = 0; y < h; y++)
      for (let x = 0; x < w; x++) {
        const weave = Math.sin(
          ((x + 1.9 * Math.cos((y * Math.PI) / 6)) * Math.PI) / 3,
        );
        const v = Math.round(
          140 + 36 * weave + 18 * Math.sin((y * Math.PI) / 3),
        );
        data.set([v, v, v, 255], (y * w + x) * 4);
      }
    const nap = new THREE.DataTexture(data, w, h, THREE.RGBAFormat);
    nap.wrapS = nap.wrapT = THREE.RepeatWrapping;
    nap.generateMipmaps = true;
    nap.minFilter = THREE.LinearMipmapLinearFilter;
    nap.magFilter = THREE.LinearFilter;
    nap.needsUpdate = true;
    cloth.bumpMap = nap;
    cloth.bumpScale = 0.00064;
    cloth.specularIntensity = 0.11;
    cloth.sheenColor.set("#a1c8a7");
    // Felt keeps a little of its green in the warm room even under the actor's arms.
    cloth.emissive.set("#376b4b");
    cloth.emissiveIntensity = 0.28;
    add(g, geometry, cloth);
    thread(g, rimFront, 0.0034, piping);
    thread(g, rimBack, 0.0028, piping);
    for (const u of [-0.72, -0.54, -0.36, -0.18, 0, 0.18, 0.36, 0.54, 0.72]) {
      const angle = -0.26 + 0.99 * Math.pow(Math.abs(u), 3) + 0.12 * u;
      const first = section(u - 0.028, angle),
        last = section(u + 0.028, angle);
      first[2] += 0.0008;
      last[2] += 0.0008;
      thread(g, [first, last], 0.00125, threadColor);
    }
    thread(
      g,
      [
        [-0.188, 0.01, -0.007],
        [-0.206, 0.03, -0.014],
        [-0.213, 0.038, -0.024],
      ],
      0.0055,
      surface("#70916c", felt),
    );
    const tag = roundBox(
      g,
      [0.151, 0.001, 0.053],
      [0.025, 0.023, 0.008],
      0.0025,
      surface("#d8c79e", felt),
    );
    tag.rotation.z = 0.4;
    tag.rotation.y = 0.58;
    const embroidered = ellipsoid(
      tag,
      [0, 0.001, 0.004],
      [0.005, 0.006, 0.0012],
      surface("#728f6c", felt),
    );
    embroidered.rotation.z = -0.52;
    return g;
  }

  function leafShape(length, width) {
    const s = new THREE.Shape();
    s.moveTo(0, 0);
    s.bezierCurveTo(
      length * 0.24,
      width * 0.52,
      length * 0.65,
      width * 0.65,
      length,
      0,
    );
    s.bezierCurveTo(
      length * 0.65,
      -width * 0.6,
      length * 0.18,
      -width * 0.51,
      0,
      0,
    );
    return s;
  }
  function leafPad(g, length, width, x, z, yaw, color, upper) {
    const stem = new THREE.Group();
    stem.position.set(x, upper ? 0.007 : 0.003, z);
    stem.rotation.y = yaw;
    g.add(stem);
    const shape = relief(
      stem,
      leafShape(length, width),
      0.0055,
      0.002,
      surface(color, felt),
    );
    shape.rotation.x = -Math.PI / 2;
    const veinMat = surface(upper ? "#a8b698" : "#9da68b", felt);
    thread(
      stem,
      [
        [0.013, 0.007, 0],
        [length * 0.48, 0.007, -0.001],
        [length * 0.9, 0.007, 0],
      ],
      0.0012,
      veinMat,
    );
    for (const t of [0.4, 0.64])
      for (const s of [-1, 1]) {
        thread(
          stem,
          [
            [length * t, 0.007, 0],
            [length * (t + 0.06), 0.007, s * width * 0.1],
            [length * (t + 0.13), 0.007, s * width * 0.22],
          ],
          0.00095,
          veinMat,
        );
      }
  }

  const prop = id === "pea-pod-cushion" ? pod() : new THREE.Group();
  if (id === "leaf-coaster") {
    leafPad(prop, 0.184, 0.135, 0.022, -0.012, 2.92, "#799680", false);
    leafPad(prop, 0.121, 0.075, 0.01, -0.023, -0.27, "#8eaa8d", true);
  }
  prop.name = id;
  return prop;
}
export function releaseCompanionProp(prop) {
  if (prop.name !== "pea-pod-cushion" && prop.name !== "leaf-coaster") return;
  prop.traverse((node) => {
    if (!node.isMesh) return;
    node.geometry.dispose();
    if (node.material.bumpMap) {
      node.material.bumpMap.dispose();
      node.material.dispose();
    }
  });
}
