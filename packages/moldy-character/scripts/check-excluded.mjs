import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const SLOTS = ["top", "head", "face", "neck", "hand"];
const STUDIO_SLOTS = { hat: "head", top: "top", face: "face", neck: "neck", hand: "hand" };
const CATEGORIES = ["work", "marker", "general"];
const SOURCES = ["studio", "new"];
const CRITERIA = ["material", "size", "overlap", "hand", "small", "motion", "performance", "name"];
const KEBAB = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const COMMIT = /^[0-9a-f]{40}$/;
const DATE = /^\d{4}-\d{2}-\d{2}$/;
const STUDIO_FILES = { hat: "hats.js", face: "faces.js", neck: "necks.js", top: "tops.js", hand: "hands.js" };
const SLOT_FILES = Object.values(STUDIO_FILES);

const packageRoot = resolve(fileURLToPath(new URL("..", import.meta.url)));

export const packageId = (id) => id.replace(/([a-z0-9])([A-Z])/g, "$1-$2").toLowerCase();

export function studioKeys(recipes = join(packageRoot, "legacy/recipes")) {
  const window = {};
  new Function("window", readFileSync(join(recipes, "_shared/mesh.js"), "utf8"))(window);
  for (const name of SLOT_FILES) new Function("window", readFileSync(join(recipes, name), "utf8"))(window);
  return new Set(window.MoldyWardrobe.list().map(({ slot, id }) => slot + "/" + id));
}

function filesUnder(dir) {
  if (!existsSync(dir)) return [];
  return readdirSync(dir).flatMap((name) => {
    if (name.startsWith(".")) return [];
    const path = join(dir, name);
    return statSync(path).isDirectory() ? filesUnder(path) : [path];
  });
}

const text = (value) => typeof value === "string" && value.trim().length > 0;

export function excludedProblems({ records, catalog, studio, files }) {
  const problems = [];
  if (!records || !Array.isArray(records.items)) return ["excluded.json must be an object with an items list"];
  const listed = new Set(catalog.items.map((item) => item.slot + "/" + item.id));
  const seen = new Set();
  const expectedFiles = new Set();
  for (const [index, record] of records.items.entries()) {
    const key = record.slot + "/" + record.id;
    const at = (message) => problems.push((record.slot && record.id ? key : "item " + index) + ": " + message);
    if (!SLOTS.includes(record.slot)) at("unknown slot " + JSON.stringify(record.slot));
    if (!KEBAB.test(record.id ?? "") || record.id === "none") at("id must be kebab-case");
    if (seen.has(key)) at("recorded twice");
    seen.add(key);
    if (listed.has(key)) at("also listed in catalog/items.json");
    if (!text(record.ko)) at("ko name is required");
    if (!CATEGORIES.includes(record.category)) at("category must be one of " + CATEGORIES.join(", "));
    if (!SOURCES.includes(record.source)) at("source must be studio or new");
    if (!COMMIT.test(record.commit ?? "")) at("commit must be a 40 character origin/main hash");
    if (record.source === "studio") {
      if (!text(record.studio) || !record.studio.includes("/")) at("studio key must be slot/key");
      else {
        if (!studio.has(record.studio)) at("studio key " + record.studio + " is not built by legacy/recipes/");
        const [slot, id] = record.studio.split("/");
        if (STUDIO_SLOTS[slot] !== record.slot || packageId(id) !== record.id)
          at("studio key " + record.studio + " does not match " + key);
        if (record.file !== "legacy/recipes/" + STUDIO_FILES[slot])
          at("file must be legacy/recipes/" + STUDIO_FILES[slot]);
      }
    }
    if (record.source === "new") {
      const file = "props/excluded/" + key + ".ts";
      expectedFiles.add(file);
      if (record.file !== file) at("file must be " + file);
      if (!files.includes(file)) at(file + " is missing");
      if (record.studio !== undefined) at("new items have no studio key");
    }
    const review = record.review ?? {};
    if (!DATE.test(review.date ?? "")) at("review.date must be YYYY-MM-DD");
    if (!Array.isArray(review.failed) || !review.failed.length || !review.failed.every((name) => CRITERIA.includes(name)))
      at("review.failed must list criteria from " + CRITERIA.join(", "));
    for (const field of ["first", "second", "attempts"]) if (!text(review[field])) at("review." + field + " is required");
    const captures = record.captures ?? {};
    for (const field of ["first", "second", "pr", "commit"]) if (!text(captures[field])) at("captures." + field + " is required");
    if (!text(record.reintroduce)) at("reintroduce condition is required");
  }
  for (const file of files) if (!expectedFiles.has(file)) problems.push(file + ": no record in props/excluded.json");
  return problems;
}

export function checkExcluded(root = packageRoot) {
  const records = JSON.parse(readFileSync(join(root, "props/excluded.json"), "utf8"));
  const catalog = JSON.parse(readFileSync(join(packageRoot, "catalog/items.json"), "utf8"));
  const files = filesUnder(join(root, "props/excluded")).map((path) => relative(root, path).split("\\").join("/"));
  return excludedProblems({ records, catalog, studio: studioKeys(), files });
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  const flag = process.argv.indexOf("--root");
  const problems = checkExcluded(flag > 0 ? resolve(process.argv[flag + 1]) : packageRoot);
  for (const problem of problems) console.error("excluded props: " + problem);
  if (problems.length) process.exit(1);
}
