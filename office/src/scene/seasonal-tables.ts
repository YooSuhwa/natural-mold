import * as T from "three";
import type { ModelKit } from "./model";
import type { PostcardSeason } from "./seasonal-postcard";

export interface SeasonalTableAnchors {
  meeting: T.Group;
  lounge: T.Group;
  approvals: T.Group;
  reception: T.Group;
}

const trim = {
  christmas: { cloth: "#a8464d", stitch: "#e3b877", leaf: "#417150" },
  halloween: { cloth: "#644061", stitch: "#dfa35c", leaf: "#77615d" },
};

function runner(k: ModelKit, g: T.Group, length: number, width: number, season: PostcardSeason) {
  const { cloth, stitch } = trim[season];
  k.box(g, cloth, length, 0.021, width, 0, 0, 0, 0.008);
  for (const side of [-1, 1])
    k.box(g, stitch, length * 0.96, 0.008, 0.016, 0, 0.014, side * width * 0.41, 0);
  for (const x of [-0.43, -0.34, 0.34, 0.43])
    k.box(g, stitch, 0.055, 0.007, 0.055, x * length, 0.015, 0, 0.005).rotation.y = Math.PI / 4;
}

function candle(k: ModelKit, g: T.Group, x: number, z: number, height: number, season: PostcardSeason) {
  const hue = season === "christmas" ? "#e9d4a6" : "#bf7651";
  k.cylinder(g, "#a87a4f", 0.129, 0.139, 0.033, x, 0.02, z);
  k.cylinder(g, hue, 0.081, 0.09, height, x, height / 2 + 0.025, z);
  const flame = k.oval(g, "#ffd389", 0.030, 0.061, 0.030, x, height + 0.072, z);
  flame.material = k.surface("seasonal-candle", () => new T.MeshStandardMaterial({
    color: "#ffda8c", emissive: "#ef994e", emissiveIntensity: 0.65, roughness: 0.55,
  }));
  flame.castShadow = false;
}

function sprig(k: ModelKit, g: T.Group, x: number, z: number, length: number, season: PostcardSeason) {
  const pine = k.group(g, x, 0.018, z);
  k.box(pine, "#77523a", length, 0.023, 0.027, 0, 0, 0, 0.01);
  for (let i = -2; i <= 2; i++) {
    for (const side of [-1, 1]) {
      const leaf = k.oval(pine, trim[season].leaf, length * 0.25, 0.024, 0.041,
        length * i / 7, 0.027, side * 0.06);
      leaf.rotation.y = -side * 0.62;
    }
  }
  for (const [x, z] of [[-0.1, -0.041], [-0.04, 0.029], [0.016, -0.025]])
    k.oval(pine, season === "christmas" ? "#b44749" : "#ce813e", 0.033, 0.027, 0.033, x, 0.053, z);
}

function littlePumpkin(k: ModelKit, g: T.Group, x: number, z: number, size: number) {
  const pumpkin = k.group(g, x, 0.025, z);
  pumpkin.scale.setScalar(size);
  pumpkin.rotation.y = 0.48;
  for (let i = 0; i < 7; i++) {
    const angle = i * Math.PI * 2 / 7;
    k.oval(pumpkin, i % 2 ? "#dc8641" : "#cb743c", 0.111, 0.128, 0.111,
      Math.cos(angle) * 0.076, 0.127, Math.sin(angle) * 0.076);
  }
  k.cylinder(pumpkin, "#687052", 0.023, 0.032, 0.073, 0, 0.284, 0).rotation.z = 0.21;
  for (const x of [-0.058, 0.058])
    k.oval(pumpkin, "#694237", 0.022, 0.028, 0.009, x, 0.148, 0.174);
  k.oval(pumpkin, "#6d4136", 0.041, 0.018, 0.011, 0, 0.093, 0.180);
}

function cookies(k: ModelKit, g: T.Group) {
  k.cylinder(g, "#dfc794", 0.235, 0.222, 0.032, 0, 0.022, 0);
  for (const [x, z] of [[-0.105, -0.044], [0.052, -0.071], [0.037, 0.089]]) {
    k.cylinder(g, "#b37444", 0.079, 0.079, 0.035, x, 0.046, z);
    for (const turn of [0, Math.PI / 3, -Math.PI / 3])
      k.box(g, "#f4dec0", 0.103, 0.006, 0.013, x, 0.067, z, 0).rotation.y = turn;
  }
}

function candyBowl(k: ModelKit, g: T.Group) {
  k.cylinder(g, "#784b70", 0.223, 0.133, 0.12, 0, 0.068, 0);
  k.cylinder(g, "#dba05e", 0.224, 0.224, 0.019, 0, 0.125, 0);
  for (let i = 0; i < 5; i++) {
    const angle = i * 2.4;
    const x = Math.cos(angle) * 0.116;
    const z = Math.sin(angle) * 0.116;
    const sweet = k.group(g, x, 0.149 + (i % 3) * 0.017, z);
    sweet.rotation.y = angle;
    const wrap = ["#b679a0", "#e6a252", "#d8bc86"][i % 3];
    k.oval(sweet, wrap, 0.047, 0.032, 0.037, 0, 0, 0);
    for (const side of [-1, 1])
      k.box(sweet, wrap, 0.048, 0.017, 0.042, side * 0.052, 0, 0).rotation.y = side * 0.34;
  }
}

function counterTrim(k: ModelKit, g: T.Group, season: PostcardSeason) {
  const palette = trim[season];
  for (let i = 0; i <= 10; i++) {
    const x = 0.23 + i * 0.117;
    const y = 1.13 - Math.sin(i * Math.PI / 10) * 0.12;
    const z = -0.04 - 2.05 * Math.sqrt(1 - (x / 3.54) ** 2);
    const hanging = k.group(g, x, y, z);
    if (season === "christmas") {
      k.oval(hanging, palette.leaf, 0.11, 0.041, 0.049, 0, 0, 0).rotation.z = (5 - i) * 0.07;
      if (i % 2 === 0) k.oval(hanging, "#b5474c", 0.028, 0.028, 0.028, 0, -0.018, -0.041);
    } else {
      k.oval(hanging, palette.cloth, 0.081, 0.022, 0.022, 0, 0, 0);
      if (i % 2 === 0) {
        const flag = k.cylinder(hanging, i % 4 ? "#70506f" : "#c87d4a", 0.001, 0.074, 0.137, 0, -0.067, -0.022);
        flag.scale.z = 0.21;
        flag.rotation.z = Math.PI;
      }
    }
  }
}

export function seasonalTables(k: ModelKit, anchors: SeasonalTableAnchors, season: PostcardSeason) {
  function decorate(place: keyof SeasonalTableAnchors) {
    const decor = k.group(anchors[place]);
    decor.name = "office-" + season + "-table-" + place;
    decor.userData.officeDecoration = true;
    return decor;
  }
  const meeting = decorate("meeting");
  const lounge = decorate("lounge");
  const approvals = decorate("approvals");
  const reception = decorate("reception");
  runner(k, k.group(meeting, 0, 1.226, 0.566), 3.40, 0.23, season);
  const meetingCenter = k.group(meeting, -1.55, 1.224, -0.19);
  sprig(k, meetingCenter, 0, 0, 0.62, season);
  candle(k, meetingCenter, -0.24, -0.015, 0.255, season);
  if (season === "christmas") candle(k, meetingCenter, 0.093, -0.12, 0.18, season);
  else littlePumpkin(k, meetingCenter, 0.13, 0.04, 0.88);

  runner(k, k.group(lounge, -0.21, 0.685, 0.253), 1.16, 0.184, season);
  const snack = k.group(lounge, -0.563, 0.679, -0.034);
  if (season === "christmas") cookies(k, snack);
  else candyBowl(k, snack);

  runner(k, k.group(approvals, 0, 1.227, -0.687), 3.84, 0.165, season);
  const approvalTrim = k.group(approvals, 1.70, 1.228, 0.54);
  if (season === "christmas") {
    sprig(k, approvalTrim, -0.06, 0.01, 0.34, season);
    candle(k, approvalTrim, 0.12, -0.04, 0.17, season);
  } else {
    littlePumpkin(k, approvalTrim, 0.043, 0.01, 0.83);
  }

  const receptionBowl = k.group(reception, 0.42, 1.306, -1.62);
  if (season === "christmas") {
    sprig(k, receptionBowl, 0.016, 0.148, 0.48, season);
    candle(k, receptionBowl, -0.048, -0.013, 0.21, season);
  } else {
    candyBowl(k, receptionBowl);
  }
  counterTrim(k, reception, season);
  return [meeting, lounge, approvals, reception];
}
