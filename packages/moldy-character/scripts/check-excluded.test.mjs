import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it } from "vitest";
import { checkExcluded, excludedProblems, studioKeys } from "./check-excluded.mjs";

const script = fileURLToPath(new URL("./check-excluded.mjs", import.meta.url));
const catalog = JSON.parse(readFileSync(new URL("../catalog/items.json", import.meta.url), "utf8"));
const studio = studioKeys();
const COMMIT = "85ef03a2465caed5a8af935565fdc1e8aa9cddde";

const review = {
  date: "2026-12-21",
  failed: ["performance"],
  first: "삼각형 10,720개로 기준 9,032개 초과",
  second: "골 수를 줄인 뒤에도 9,500개",
  attempts: "골 간격 확대, 접힌 단 단순화",
};
const captures = { first: "records/5c/first.png", second: "records/5c/second.png", pr: "#1234", commit: "5c-2" };
const studioRecord = {
  slot: "head",
  id: "ribbed-beanie",
  ko: "골지 비니",
  category: "general",
  source: "studio",
  studio: "hat/ribbedBeanie",
  file: "legacy/recipes/hats.js",
  commit: COMMIT,
  review,
  captures,
  reintroduce: "삼각형 9,032개 이하로 형상 재제작",
};
const newRecord = {
  slot: "hand",
  id: "laptop",
  ko: "노트북",
  category: "work",
  source: "new",
  file: "props/excluded/hand/laptop.ts",
  commit: COMMIT,
  review,
  captures,
  reintroduce: "손 위치 조정",
};
const problems = (items, files = ["props/excluded/hand/laptop.ts"]) =>
  excludedProblems({ records: { items }, catalog, studio, files });

const temporary = [];
afterEach(() => {
  for (const dir of temporary.splice(0)) rmSync(dir, { recursive: true, force: true });
});

function packageCopy(items, files = []) {
  const root = mkdtempSync(join(tmpdir(), "moldy-excluded-"));
  temporary.push(root);
  mkdirSync(join(root, "props"), { recursive: true });
  writeFileSync(join(root, "props/excluded.json"), JSON.stringify({ items }));
  for (const file of files) {
    mkdirSync(dirname(join(root, file)), { recursive: true });
    writeFileSync(join(root, file), "export {};\n");
  }
  return root;
}

describe("excluded prop records", () => {
  it("accept a studio record with its legacy key and a new record with its file", () => {
    expect(studio.has("hat/ribbedBeanie")).toBe(true);
    expect(problems([studioRecord, newRecord])).toEqual([]);
    expect(checkExcluded()).toEqual([]);
  });

  it("refuse a studio key that legacy/recipes/ does not build or that names another item", () => {
    expect(problems([{ ...studioRecord, studio: "hat/ribbedBeret" }, newRecord])).toEqual([
      "head/ribbed-beanie: studio key hat/ribbedBeret is not built by legacy/recipes/",
      "head/ribbed-beanie: studio key hat/ribbedBeret does not match head/ribbed-beanie",
    ]);
    expect(problems([{ ...studioRecord, id: "ribbedBeanie" }, newRecord])).toContain(
      "head/ribbedBeanie: id must be kebab-case",
    );
    expect(problems([{ ...studioRecord, file: "legacy/recipes/tops.js" }, newRecord])).toEqual([
      "head/ribbed-beanie: file must be legacy/recipes/hats.js",
    ]);
  });

  it("refuse a new record whose file is missing and a file without a record", () => {
    expect(problems([newRecord], [])).toEqual(["hand/laptop: props/excluded/hand/laptop.ts is missing"]);
    expect(problems([], ["props/excluded/hand/laptop.ts"])).toEqual([
      "props/excluded/hand/laptop.ts: no record in props/excluded.json",
    ]);
  });

  it("refuse an item that is still listed in the catalog or recorded twice", () => {
    const listed = { ...studioRecord, slot: "head", id: "crown", studio: undefined, source: "new", file: "props/excluded/head/crown.ts" };
    expect(problems([listed], ["props/excluded/head/crown.ts"])).toEqual(["head/crown: also listed in catalog/items.json"]);
    expect(problems([studioRecord, studioRecord], [])).toEqual(["head/ribbed-beanie: recorded twice"]);
  });

  it("refuse records without the review fields", () => {
    const { reintroduce: _, ...bare } = studioRecord;
    expect(
      problems([{ ...bare, commit: "85ef03a", review: { ...review, failed: ["shine"] }, captures: { ...captures, pr: "" } }], []),
    ).toEqual([
      "head/ribbed-beanie: commit must be a 40 character origin/main hash",
      "head/ribbed-beanie: review.failed must list criteria from material, size, overlap, hand, small, motion, performance, name",
      "head/ribbed-beanie: captures.pr is required",
      "head/ribbed-beanie: reintroduce condition is required",
    ]);
  });

  it("exits with an error for a broken record set and passes the committed one", () => {
    const broken = packageCopy([{ ...studioRecord, studio: "hat/missing" }], ["props/excluded/hand/stray.ts"]);
    const failed = spawnSync(process.execPath, [script, "--root", broken], { encoding: "utf8" });
    expect(failed.status).toBe(1);
    expect(failed.stderr).toContain("studio key hat/missing is not built by legacy/recipes/");
    expect(failed.stderr).toContain("props/excluded/hand/stray.ts: no record in props/excluded.json");
    const good = packageCopy([studioRecord, newRecord], ["props/excluded/hand/laptop.ts"]);
    expect(spawnSync(process.execPath, [script, "--root", good], { encoding: "utf8" }).status).toBe(0);
    expect(spawnSync(process.execPath, [script], { encoding: "utf8" }).status).toBe(0);
  });
});
