import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { generate, generateScoped } from "./generate.mjs";

const source = JSON.parse(
  readFileSync(new URL("tokens.yaml", import.meta.url), "utf8"),
);

test("preserves the public CSS, dark overrides and aliases without mutating the input", () => {
  const original = structuredClone(source);
  const expected = readFileSync(new URL("tokens.css", import.meta.url), "utf8");
  assert.equal(generate(source), expected);
  assert.equal(generate(source), expected);
  assert.deepEqual(source, original);
  assert.equal(
    source.aliases["--color-primary-strong-text"],
    "var(--primary-strong-text)",
  );
  assert.equal(
    source.values["--primary-strong-text"].dark,
    "var(--primary-strong)",
  );
});

test("scopes system tokens, including dark and reduced motion overrides", () => {
  const css = generateScoped(source);
  assert.equal(
    css,
    readFileSync(new URL("scoped.css", import.meta.url), "utf8"),
  );
  assert(!/:root|@theme/.test(css));
  assert(css.includes(".dark [data-moldy-pilot]"));
  assert(generate(source).includes("--motion-base: 0ms"));
  assert(!css.includes("--motion-base:"));
  const invalid = structuredClone(source);
  invalid.scoped["--space-16"].light = "var(--missing)";
  assert.throws(() => generateScoped(invalid));
});

test("rejects missing targets, dark-only cycles, collisions and malformed declarations", () => {
  for (const change of [
    (t) => (t.aliases["--color-ring"] = "var(--missing)"),
    (t) => (t.values["--primary-strong"].dark = "var(--primary-strong-text)"),
    (t) => (t.aliases["--card"] = "var(--background)"),
    (t) => (t.values["--background"].light = "red;display:none"),
    (t) => (t.values["--card"].dim = "black"),
    (t) => delete t.values["--card"].light,
    (t) => delete t.theme["--radius-*"],
    (t) => (t.theme["--color-bg*"] = "initial"),
    (t) => (t.theme["--space-missing"] = "1rem"),
    (t) => (t.theme["--text-missing"] = "scoped"),
  ]) {
    const input = structuredClone(source);
    change(input);
    assert.throws(() => generate(input));
  }
});
