import { readFile, writeFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";

const SLOTS = ["top", "head", "face", "neck", "hand"];
const CATEGORIES = ["office", "work", "marker", "general"];
const SOURCES = ["office", "studio", "new"];
const KEBAB = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const COLOR = /^#[0-9a-f]{6}$/;
export const DEFAULT_LOOK_CHOICES = {
  top: ["sprout"],
  head: ["none"],
  face: ["none"],
  neck: ["none", "bowtie"],
  hand: ["none"],
};

const packageRoot = new URL("../", import.meta.url);
const repositoryRoot = new URL("../../", packageRoot);
const outputs = {
  typescript: new URL("src/catalog.generated.ts", packageRoot),
  python: new URL("backend/app/schemas/office_appearance_catalog.py", repositoryRoot),
};
const messages = {
  ko: new URL("office/src/messages/appearance-ko.json", repositoryRoot),
  en: new URL("office/src/messages/appearance-en.json", repositoryRoot),
};

function fail(message) {
  throw new Error("catalog: " + message);
}

export function validate(catalog, aliases) {
  const shapes = catalog.shapes;
  if (!Array.isArray(shapes) || !shapes.length || new Set(shapes).size !== shapes.length)
    fail("shapes must be a non-empty list without duplicates");
  if (catalog.slots.map((entry) => entry.slot).join() !== SLOTS.join())
    fail("slots must be " + SLOTS.join(", ") + " in this order");
  for (const entry of catalog.slots)
    if (entry.none !== "first" && entry.none !== "last")
      fail(entry.slot + ': none must be "first" or "last"');
  for (const key of ["tints", "employeeTints"]) {
    const colors = catalog[key];
    if (!Array.isArray(colors) || !colors.length || !colors.every((color) => COLOR.test(color)))
      fail(key + " must be lowercase #rrggbb colors");
    if (new Set(colors).size !== colors.length) fail(key + " has duplicates");
  }
  const seen = new Set();
  for (const item of catalog.items) {
    const key = item.slot + "/" + item.id;
    if (!SLOTS.includes(item.slot)) fail(key + ": unknown slot");
    if (!KEBAB.test(item.id) || item.id === "none") fail(key + ": id must be kebab-case and not none");
    if (seen.has(key)) fail(key + ": duplicate");
    seen.add(key);
    if (typeof item.ko !== "string" || !item.ko || typeof item.en !== "string" || !item.en)
      fail(key + ": ko and en names are required");
    if (!CATEGORIES.includes(item.category)) fail(key + ": unknown category " + item.category);
    if (!SOURCES.includes(item.source)) fail(key + ": unknown source " + item.source);
    if (item.review !== null && typeof item.review !== "string") fail(key + ": review must be an id or null");
    if (item.hidden !== undefined && typeof item.hidden !== "boolean") fail(key + ": hidden must be boolean");
  }
  const blocked = incompatible(catalog);
  for (const [key, others] of Object.entries(blocked)) {
    if (new Set(others).size !== others.length) fail(key + ": incompatible has duplicates");
    for (const other of others) {
      if (!seen.has(other)) fail(key + ": incompatible " + other + " is not a listed slot/id");
      if (other.split("/")[0] === key.split("/")[0]) fail(key + ": incompatible " + other + " is in the same slot");
      if (!(blocked[other] ?? []).includes(key)) fail(key + ": incompatible " + other + " does not list " + key + " back");
    }
  }
  checkDefaultLooks(blocked);
  for (const alias of aliases) {
    const key = alias.slot + "/" + alias.id;
    if (!SLOTS.includes(alias.slot) || !KEBAB.test(alias.id)) fail("alias " + key + ": invalid slot or id");
    if (seen.has(key)) fail("alias " + key + ": also registered as an item");
    if (!seen.has(alias.slot + "/" + alias.target)) fail("alias " + key + ": unknown target " + alias.target);
    if (typeof alias.studio !== "string" || !alias.studio.includes("/"))
      fail("alias " + key + ": studio key must be slot/key");
  }
}

export function defaultLooks() {
  return SLOTS.reduce(
    (looks, slot) => looks.flatMap((look) => DEFAULT_LOOK_CHOICES[slot].map((id) => ({ ...look, [slot]: id }))),
    [{}],
  );
}

function checkDefaultLooks(blocked) {
  for (const look of defaultLooks()) {
    const worn = SLOTS.filter((slot) => look[slot] !== "none").map((slot) => slot + "/" + look[slot]);
    for (const key of worn)
      for (const other of blocked[key] ?? [])
        if (worn.includes(other)) fail("default look wears " + key + " with " + other + ", which is listed as incompatible");
  }
}

export function incompatible(catalog) {
  const result = {};
  for (const item of catalog.items) {
    if (item.incompatible === undefined) continue;
    const key = item.slot + "/" + item.id;
    if (!Array.isArray(item.incompatible) || !item.incompatible.every((entry) => typeof entry === "string"))
      fail(key + ": incompatible must be a list of slot/id");
    if (item.incompatible.length) result[key] = [...item.incompatible].sort();
  }
  return result;
}

export function options(catalog) {
  const result = { shape: [...catalog.shapes] };
  for (const { slot, none } of catalog.slots) {
    const ids = catalog.items.filter((item) => item.slot === slot).map((item) => item.id);
    result[slot] = none === "first" ? ["none", ...ids] : [...ids, "none"];
  }
  return result;
}

function labels(catalog) {
  const result = {};
  for (const slot of SLOTS) {
    result[slot] = {};
    for (const item of catalog.items.filter((entry) => entry.slot === slot))
      result[slot][item.id] = { ko: item.ko, category: item.category };
  }
  return result;
}

const literal = (value) => JSON.stringify(value);

export function renderTypeScript(catalog) {
  const choices = options(catalog);
  const lines = ["export const APPEARANCE_OPTIONS = {"];
  for (const [slot, ids] of Object.entries(choices))
    lines.push("  " + slot + ": [" + ids.map(literal).join(", ") + "],");
  lines.push("} as const;", "");
  lines.push("export const CATALOG_ITEMS = [");
  for (const item of catalog.items) {
    const fields = [
      "slot: " + literal(item.slot),
      "id: " + literal(item.id),
      "ko: " + literal(item.ko),
      "en: " + literal(item.en),
      "category: " + literal(item.category),
      "source: " + literal(item.source),
      "review: " + literal(item.review),
      "hidden: " + literal(item.hidden === true),
    ];
    lines.push("  { " + fields.join(", ") + " },");
  }
  lines.push("] as const;", "");
  lines.push("export const ITEM_LABELS = {");
  for (const [slot, items] of Object.entries(labels(catalog))) {
    lines.push("  " + literal(slot) + ": {");
    for (const [id, label] of Object.entries(items))
      lines.push("    " + literal(id) + ": { ko: " + literal(label.ko) + ", category: " + literal(label.category) + " },");
    lines.push("  },");
  }
  lines.push("} as const;", "");
  lines.push("export const TINT_PRESETS = [" + catalog.tints.map(literal).join(", ") + "] as const;", "");
  lines.push("export const EMPLOYEE_TINTS = [" + catalog.employeeTints.map(literal).join(", ") + "] as const;", "");
  const blocked = Object.entries(incompatible(catalog));
  const head = "export const INCOMPATIBLE: Readonly<Record<string, readonly string[]>> = {";
  if (!blocked.length) lines.push(head + "};");
  else {
    lines.push(head);
    for (const [key, others] of blocked) lines.push("  " + literal(key) + ": [" + others.map(literal).join(", ") + "],");
    lines.push("};");
  }
  return lines.join("\n") + "\n";
}

const pythonString = (value) => JSON.stringify(value);
const typeNames = { shape: "OfficeShape", top: "OfficeTop", head: "OfficeHead", face: "OfficeFace", neck: "OfficeNeck", hand: "OfficeHand" };

function pythonSequence(open, close, values, indent) {
  const pad = " ".repeat(indent + 4);
  return [open, ...values.map((value) => pad + value + ","), " ".repeat(indent) + close].join("\n");
}

export function captureVersion(source) {
  const match = /^export const CAPTURE_VERSION = (\d+);$/m.exec(source);
  if (!match || Number(match[1]) < 1) fail("src/capture.ts must export CAPTURE_VERSION as a positive integer");
  return Number(match[1]);
}

export function renderPython(catalog, version) {
  const choices = options(catalog);
  const blocks = ["from typing import Final, Literal"];
  for (const [slot, ids] of Object.entries(choices))
    blocks.push(typeNames[slot] + " = " + pythonSequence("Literal[", "]", ids.map(pythonString), 0));
  blocks.push("TINT_PRESETS: Final = " + pythonSequence("(", ")", catalog.tints.map(pythonString), 0));
  blocks.push("EMPLOYEE_TINTS: Final = " + pythonSequence("(", ")", catalog.employeeTints.map(pythonString), 0));
  const slots = Object.entries(labels(catalog)).map(([slot, items]) => {
    const rows = Object.entries(items).map(
      ([id, label]) => pythonString(id) + ": (" + pythonString(label.ko) + ", " + pythonString(label.category) + ")",
    );
    return pythonString(slot) + ": " + pythonSequence("{", "}", rows, 4);
  });
  blocks.push("ITEM_LABELS: Final[dict[str, dict[str, tuple[str, str]]]] = " + pythonSequence("{", "}", slots, 0));
  blocks.push("CAPTURE_VERSION: Final = " + version);
  const blocked = Object.entries(incompatible(catalog)).map(([key, others]) => {
    const values = others.map(pythonString);
    const row = pythonString(key) + ": (" + values.join(", ") + (values.length === 1 ? ",)" : ")");
    return row.length + 4 + 1 <= 100 ? row : pythonString(key) + ": " + pythonSequence("(", ")", values, 4);
  });
  const head = "INCOMPATIBLE: Final[dict[str, tuple[str, ...]]] = ";
  blocks.push(head + (blocked.length ? pythonSequence("{", "}", blocked, 0) : "{}"));
  return blocks.join("\n\n") + "\n";
}

export function messageProblems(catalog, names) {
  const problems = [];
  const items = new Set(catalog.items.map((item) => item.slot + "/" + item.id));
  for (const [slot, ids] of Object.entries(options(catalog)))
    for (const [language, values] of Object.entries(names))
      for (const id of Object.keys(values.items?.[slot] ?? {}))
        if (!ids.includes(id)) problems.push(language + " " + slot + "/" + id + ": message extra");
  for (const [language, values] of Object.entries(names))
    for (const slot of Object.keys(values.items ?? {}))
      if (!(slot in options(catalog))) problems.push(language + " " + slot + ": message slot extra");
  for (const [slot, ids] of Object.entries(options(catalog)))
    for (const id of ids)
      for (const [language, values] of Object.entries(names)) {
        const actual = values.items?.[slot]?.[id];
        if (!items.has(slot + "/" + id) && (typeof actual !== "string" || !actual))
          problems.push(language + " " + slot + "/" + id + ": message missing");
      }
  for (const item of catalog.items)
    for (const [language, values] of Object.entries(names)) {
      const actual = values.items?.[item.slot]?.[item.id];
      if (actual !== item[language])
        problems.push(language + " " + item.slot + "/" + item.id + ": message " + literal(actual) + ", catalog " + literal(item[language]));
    }
  return problems;
}

async function readJson(url) {
  return JSON.parse(await readFile(url, "utf8"));
}

export async function generate({ check = false } = {}) {
  const catalog = await readJson(new URL("catalog/items.json", packageRoot));
  const aliases = await readJson(new URL("catalog/aliases.json", packageRoot));
  validate(catalog, aliases);
  const problems = messageProblems(catalog, {
    ko: await readJson(messages.ko),
    en: await readJson(messages.en),
  });
  const version = captureVersion(await readFile(new URL("src/capture.ts", packageRoot), "utf8"));
  const rendered = { typescript: renderTypeScript(catalog), python: renderPython(catalog, version) };
  const stale = [];
  for (const [kind, target] of Object.entries(outputs)) {
    if (check) {
      const current = await readFile(target, "utf8").catch(() => null);
      if (current !== rendered[kind]) stale.push(target.pathname);
    } else await writeFile(target, rendered[kind]);
  }
  return { problems, stale };
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  const check = process.argv.includes("--check");
  const { problems, stale } = await generate({ check });
  for (const problem of problems) console.error("office message mismatch: " + problem);
  for (const path of stale) console.error("stale generated file: " + path + " (run bun run --cwd packages/moldy-character generate)");
  if (problems.length || stale.length) process.exit(1);
}
