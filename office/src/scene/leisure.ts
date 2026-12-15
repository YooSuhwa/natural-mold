import { mannerFor } from "../manner";
import type { Daypart } from "./daypart";
import type { Place } from "./office-floor";
import type { OfficeTraffic } from "./traffic";
import type { WaterBreak, WorkState } from "./water-break";

export const leisureKeys = [
  "coffee",
  "water",
  "read",
  "window",
  "stretch",
  "nap",
  "fishtank",
  "massage",
  "jukebox",
  "plant",
  "magazine",
  "sofaChat",
  "arcade",
  "pingpong",
  "visit",
  "pantryChat",
] as const;
export type LeisureKey = (typeof leisureKeys)[number];
export const pairKeys: readonly LeisureKey[] = [
  "sofaChat",
  "arcade",
  "pingpong",
  "visit",
  "pantryChat",
];

export interface LeisureRunView {
  id: number;
  key: LeisureKey;
  actors: number[];
  phase: "queued" | "approaching" | "using";
  step: string;
  seconds: number;
  progress: number;
  places: Place[];
}

interface Stage {
  name: string;
  duration: number;
  places: Place[];
}
interface Run extends LeisureRunView {
  stages: Stage[];
  stage: number;
  ownsCanOutlet: boolean;
}

function stage(name: string, duration: number, ...places: Place[]): Stage {
  return { name, duration, places };
}

export class LeisureDirector {
  private runs = new Map<number, Run>();
  private claims = new Map<Place, number>();
  private editing = new Set<number>();
  private suggestions = new Map<number, { key: LeisureKey; actors: number[]; until: number }>();
  private nextId = 1;
  private now = 0;
  private idleWait = 3;
  private automatic = false;
  private last = new Map<number, LeisureKey>();
  private cooldown = new Map<number, Map<LeisureKey, number>>();

  constructor(
    readonly traffic: OfficeTraffic,
    readonly water: WaterBreak,
    private random = Math.random,
    private isOccupiedByWork: (slot: number) => boolean = () => false,
    private quiet = () => false,
    private winter = () => false,
  ) {}

  private atHome(i: number) {
    const m = this.traffic.members[i],
      desk = this.traffic.floor.desks[i];
    return (
      m?.active &&
      m.target === desk &&
      m.occupied === desk &&
      m.phase === "using"
    );
  }

  private free(i: number) {
    return this.traffic.members[i]?.active && this.water.work[i] === "idle" &&
      !this.isOccupiedByWork(i) && !this.editing.has(i);
  }

  private ready(i: number) {
    return (
      this.free(i) && !this.suggestions.has(i) &&
      this.atHome(i) &&
      !Array.from(this.runs.values()).some((run) => run.actors.includes(i))
    );
  }

  private plan(key: LeisureKey, i: number, j: number) {
    const floor = this.traffic.floor;
    const p = floor.leisure;
    const desk = floor.desks[i];
    const sofa = !this.claims.has(p.sofa0) ? p.sofa0 : p.sofa1;
    switch (key) {
      case "water":
        return [stage("filling", 2.4, floor.water)];
      case "coffee":
        return [stage("brewing", 3.3, p.coffee), stage("sipping", 5, desk)];
      case "read":
        return [stage("collecting", 2, p.shelf), stage("reading", 14, sofa)];
      case "plant":
        return [
          stage("lifting", 2.2, p.plant),
          stage("filling", 2.6, floor.water),
          stage("watering", 4, p.plant),
        ];
      case "window":
        return [stage("watching", 12, p.window, ...(j === undefined ? [] : [p.windowFriend]))];
      case "stretch":
        return [stage("stretching", 4.8, desk)];
      case "nap":
        return [stage("sleeping", 20, desk)];
      case "fishtank":
        return [stage("watching", 12, p.aquarium)];
      case "massage":
        return [stage("reclining", 18, p.massage)];
      case "jukebox":
        return [stage("operating", 6, p.jukebox)];
      case "magazine":
        return [stage("reading", 10, sofa)];
      case "sofaChat":
        return [stage("playing", 18, p.sofa0, p.sofa1)];
      case "arcade":
        return [stage("playing", 16, p.arcade0, p.arcade1)];
      case "pingpong":
        return [stage("playing", 18, p.pingpong0, p.pingpong1)];
      case "visit":
        return [stage("playing", 12, p["visit" + j], floor.desks[j])];
      case "pantryChat":
        return [stage("playing", 16, p.pantry0, p.pantry1)];
    }
  }

  request(key: LeisureKey, i: number, partner?: number) {
    if (key === "water" && !this.water.outletFree) return false;
    return this.admit(key, i, partner);
  }

  pending(i: number) {
    return this.suggestions.get(i)?.key;
  }

  suggest(key: LeisureKey, i: number, partner?: number) {
    const actors = [i];
    if (pairKeys.includes(key)) {
      if (partner === undefined || partner === i) return false;
      actors.push(partner);
    }
    if (!leisureKeys.includes(key) || !actors.every(slot => this.free(slot))) return false;
    for (const slot of actors) this.cancel(slot);
    const suggestion = { key, actors, until: this.now + 60 };
    for (const slot of actors) this.suggestions.set(slot, suggestion);
    this.startSuggestions();
    return true;
  }

  private startSuggestions() {
    if (!this.suggestions.size) return;
    for (const item of new Set(this.suggestions.values())) {
      const { actors, key, until } = item;
      for (const slot of actors) this.suggestions.delete(slot);
      if (this.now >= until || !actors.every(slot => this.free(slot))) continue;
      if (!this.request(key, actors[0], actors[1])) {
        for (const slot of actors) this.suggestions.set(slot, item);
      }
    }
  }

  requestWaterBreak(i: number) {
    return this.admit("water", i);
  }

  private admit(key: LeisureKey, i: number, partner?: number) {
    if (!leisureKeys.includes(key) || !this.ready(i)) return false;
    const actors = [i];
    if (pairKeys.includes(key)) {
      const j =
        partner ??
        this.traffic.members.findIndex((_, n) => n !== i && this.ready(n));
      if (i === j || !this.ready(j)) return false;
      actors.push(j);
    }

    if (key === "window" && this.winter() && this.traffic.floor.leisure.windowFriend &&
        !this.claims.has(this.traffic.floor.leisure.windowFriend)) {
      const j = partner ?? this.traffic.members.findIndex((_, n) => n !== i && this.ready(n) &&
        (this.cooldown.get(n)?.get("window") ?? 0) <= this.now);
      if (j >= 0 && i !== j && this.ready(j)) actors.push(j);
    }
    const stages = this.plan(key, i, actors[1]);
    const required = new Set(stages.flatMap((s) => s.places));
    const first = stages[0];
    let queue: Place | undefined;
    if (key === "coffee" && this.claims.has(first.places[0])) {
      const p = this.traffic.floor.leisure;
      queue = [p.coffeeQueue0, p.coffeeQueue1, p.coffeeQueue2].find(
        (place) => !this.claims.has(place),
      );
      if (!queue) return false;
      required.delete(first.places[0]);
      required.add(queue);
    }
    if (key === "water") required.clear();
    for (const place of required)
      if (!place || this.claims.has(place)) return false;
    if (key === "water" && !this.water.request(i)) return false;
    if (key === "plant" && !this.water.reserveForCan()) return false;
    const run: Run = {
      id: this.nextId++,
      key,
      actors,
      stages,
      stage: 0,
      ownsCanOutlet: key === "plant",
      phase: queue ? "queued" : "approaching",
      step: first.name,
      seconds: 0,
      progress: 0,
      places: queue ? [queue] : first.places,
    };
    this.runs.set(run.id, run);
    for (const place of required) this.claims.set(place, run.id);
    for (const actor of actors) this.last.set(actor, key);
    if (key !== "water") this.move(run);
    this.syncDrinking();
    return true;
  }

  private move(run: Run) {
    run.actors.forEach((i, n) => this.traffic.send(i, run.places[n]));
  }

  private promoteCoffee() {
    const machine = this.traffic.floor.leisure.coffee;
    if (this.claims.has(machine)) return;
    const next = Array.from(this.runs.values()).find(
      (r) => r.key === "coffee" && r.phase === "queued",
    );
    if (!next) return;
    this.claims.delete(next.places[0]);
    this.claims.set(machine, next.id);
    next.places = next.stages[0].places;
    next.phase = "approaching";
    this.move(next);
  }

  private syncDrinking() {
    for (const r of this.runs.values()) {
      if (r.key !== "water") continue;
      const i = r.actors[0];
      if (this.water.owner === i) {
        r.places = [this.traffic.floor.water];
        r.step = this.water.phase;
        r.phase = this.water.phase === "approaching" ? "approaching" : "using";
        r.seconds = this.water.elapsed;
        r.progress = Math.min(
          1,
          r.seconds / (r.step === "filling" ? 2.4 : 3.2),
        );
      } else if (this.water.waiting.includes(i)) {
        r.phase = "queued";
        r.step = "waiting";
        r.places = [this.traffic.members[i].target];
      } else this.finish(r);
    }
  }

  private finish(run: Run) {
    this.runs.delete(run.id);
    if (run.key === "water") this.water.cancel(run.actors[0]);
    if (run.ownsCanOutlet) this.water.releaseCan();
    for (const [place, owner] of this.claims)
      if (owner === run.id) this.claims.delete(place);
    const duration = run.stages.reduce((total, s) => total + s.duration, 0);
    for (const actor of run.actors) {
      this.traffic.send(actor, this.traffic.floor.desks[actor]);
      const times = this.cooldown.get(actor) ?? new Map<LeisureKey, number>();
      times.set(
        run.key,
        this.now + (run.key === "coffee" ? 35 : Math.max(60, duration * 3)),
      );
      this.cooldown.set(actor, times);
    }
    this.promoteCoffee();
  }

  cancel(index: number) {
    for (const slot of this.suggestions.get(index)?.actors ?? []) this.suggestions.delete(slot);
    for (const run of this.runs.values())
      if (run.actors.includes(index)) this.finish(run);
    this.syncDrinking();
  }

  updateWork(index: number, state: WorkState, continueBreak = false) {
    if (!this.traffic.members[index]?.active) return;
    if (state === "unknown" && continueBreak && this.water.work[index] === "idle" &&
      this.views().some(run => run.actors.includes(index))) return;
    this.water.updateWork(index, state);
    if (state !== "idle") this.cancel(index);
  }

  retire(index: number) {
    this.updateWork(index, "unknown");
    this.editing.delete(index);
    this.last.delete(index);
    this.cooldown.delete(index);
  }

  setEditing(index: number, editing: boolean) {
    if (editing) this.editing.add(index);
    else this.editing.delete(index);
  }

  cancelAll() {
    this.suggestions.clear();
    for (const run of [...this.runs.values()]) this.finish(run);
    this.water.reset();
    this.idleWait = 3;
  }

  reset() {
    this.cancelAll();
    this.water.work.fill("unknown");
    this.last.clear();
    this.cooldown.clear();
  }

  setAutomatic(enabled: boolean) {
    this.automatic = enabled;
    this.idleWait = 2 + this.random() * 4;
  }

  idleAtDesk(i: number) {
    return this.automatic && !this.quiet() && this.ready(i);
  }

  private choose(day: Daypart) {
    if (this.quiet()) return;
    const members = this.traffic.members;
    const offset = Math.floor(this.random() * members.length);
    for (let n = 0; n < members.length; n++) {
      const i = (n + offset) % members.length;
      if (!this.ready(i)) continue;
      const eligible = (key: LeisureKey, actor: number) =>
        this.last.get(actor) !== key &&
        (this.cooldown.get(actor)?.get(key) ?? 0) <= this.now;
      const style = mannerFor(members[i].id);
      const options = leisureKeys
        .filter((key) => eligible(key, i))
        .map((key) => {
          let weight = key === "coffee" ? 8 : 3;
          if ((style === "sleepy" && ["nap", "coffee", "massage"].includes(key)) ||
              (style === "social" && pairKeys.includes(key)) ||
              (style === "thoughtful" && ["read", "fishtank"].includes(key)) ||
              (style === "bouncy" && ["pingpong", "arcade"].includes(key)) ||
              (style === "tidy" && key === "plant")) weight += 4;
          if (this.winter() && key === "window") weight += 5;
          if (day === "morning" && (key === "coffee" || key === "stretch"))
            weight += 2;
          if (
            (day === "evening" || day === "night") &&
            (key === "nap" || key === "massage")
          )
            weight += 2;
          return {
            key,
            score: -Math.log(Math.max(this.random(), 1e-9)) / weight,
          };
        })
        .sort((a, b) => a.score - b.score);
      for (const { key } of options) {
        const mate = pairKeys.includes(key)
          ? members.findIndex(
              (_, j) => j !== i && this.ready(j) && eligible(key, j),
            )
          : undefined;
        if (mate === -1) continue;
        if (this.request(key, i, mate)) return;
      }
    }
  }

  tick(seconds: number, day: Daypart) {
    const dt = Math.max(0, Math.min(seconds, 0.2));
    this.now += dt;
    this.water.tick(dt);
    this.syncDrinking();
    for (const r of this.runs.values()) {
      if (r.key === "water" || r.phase === "queued") continue;
      const s = r.stages[r.stage];
      const arrived = r.actors.every((i, n) => {
        const m = this.traffic.members[i];
        return m.phase === "using" && m.occupied === s.places[n];
      });
      if (!arrived) continue;
      r.phase = "using";
      for (const [n, place] of s.places.entries()) {
        const actor = this.traffic.members[r.actors[n]];
        if (place.lookAt)
          actor.heading = Math.atan2(
            place.lookAt.x - place.use.x,
            place.lookAt.z - place.use.z,
          );
      }
      r.seconds += dt;
      r.progress = Math.min(1, r.seconds / s.duration);
      if (r.progress < 1) continue;
      const subsequent = r.stages.slice(r.stage + 1);
      if (!subsequent.length) {
        this.finish(r);
        continue;
      }
      const remaining = new Set(subsequent.flatMap((next) => next.places));
      for (const place of s.places)
        if (!remaining.has(place)) this.claims.delete(place);
      if (r.key === "plant" && s.name === "filling") {
        r.ownsCanOutlet = false;
        this.water.releaseCan();
      }
      r.stage++;
      r.places = r.stages[r.stage].places;
      r.phase = "approaching";
      r.seconds = 0;
      r.progress = 0;
      r.step = r.stages[r.stage].name;
      this.move(r);
      this.promoteCoffee();
    }
    this.startSuggestions();
    if (this.automatic) {
      this.idleWait -= dt;
      if (this.idleWait <= 0) {
        this.choose(day);
        this.idleWait = 2 + this.random() * 4;
      }
    }
  }

  views(): LeisureRunView[] {
    return [...this.runs.values()];
  }

  snapshot() {
    return {
      automatic: this.automatic,
      work: [...this.water.work],
      claims: [...this.claims].map(([place, id]) => ({
        place: place.id,
        run: id,
      })),
      runs: this.views().map(
        ({ id, key, actors, phase, step, seconds, progress, places }) => ({
          id,
          key,
          actors: [...actors],
          phase,
          step,
          seconds,
          progress,
          places: places.map((p) => p.id),
        }),
      ),
    };
  }
}
