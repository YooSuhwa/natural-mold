import assert from "node:assert/strict";
import { readFile, writeFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";

function validateReferences(values) {
  const resolved = new Set();
  function visit(name, path) {
    if (resolved.has(name)) return;
    assert(Object.hasOwn(values, name), "Unknown design token: " + name);
    assert(
      !path.includes(name),
      "Circular design tokens: " + [...path, name].join(" → "),
    );
    for (const [, target] of values[name].matchAll(/var\(\s*(--[\w-]+)/g)) {
      if (target === "--font-app" && values[name].includes("var(--font-app,"))
        continue;
      visit(target, [...path, name]);
    }
    resolved.add(name);
  }
  for (const name of Object.keys(values)) visit(name, []);
}

function declaration(name, value) {
  assert(/^--[a-z0-9-]+$/.test(name), "Invalid token name: " + name);
  assert(
    typeof value === "string" && value.trim() && !/[;{}\r\n]/.test(value),
    name,
  );
  return "  " + name + ": " + value + ";";
}

function block(selector, entries) {
  const lines = Object.entries(entries).map(([name, value]) =>
    declaration(name, value),
  );
  return [selector + " {", ...lines, "}\n"].join("\n");
}

function themeBlock(theme, scoped) {
  const lines = ["@theme {"];
  const groups = ["color", "shadow", "radius", "text"];
  for (const name of Object.keys(theme)) {
    assert(
      groups.some((group) => name.startsWith("--" + group + "-")),
      "Unexpected theme token: " + name,
    );
    if (name.includes("*")) assert(/^--[a-z]+-\*$/.test(name), name);
  }
  for (const group of groups) {
    const prefix = "--" + group + "-";
    assert.equal(theme[prefix + "*"], "initial");
    lines.push("  " + prefix + "*: initial;");
    for (const [name, value] of Object.entries(theme)) {
      if (!name.startsWith(prefix) || name.endsWith("*")) continue;
      const resolved = value === "scoped" ? scoped[name]?.light : value;
      lines.push(declaration(name, resolved));
    }
  }
  lines.push("}\n");
  return lines.join("\n");
}

export function generate({ aliases, values, theme, scoped }) {
  const light = Object.create(null);
  const dark = Object.create(null);
  for (const [name, modes] of Object.entries(values)) {
    assert(!Object.hasOwn(aliases, name), "Duplicate name: " + name);
    assert(
      Object.keys(modes).every((k) => k === "light" || k === "dark"),
      name,
    );
    light[name] = modes.light;
    if (Object.hasOwn(modes, "dark")) dark[name] = modes.dark;
  }
  const css = [
    themeBlock(theme, scoped),
    block("@theme inline", aliases),
    block(":root", light),
    block(".dark", dark),
    "@media (prefers-reduced-motion: reduce) {\n" +
      block(
        ":root",
        Object.fromEntries(
          Object.keys(light)
            .filter((key) => key.startsWith("--motion-"))
            .map((key) => [key, "0ms"]),
        ),
      ) +
      "}\n",
  ];
  for (const theme of [light, { ...light, ...dark }]) {
    validateReferences(theme);
    validateReferences({ ...theme, ...aliases });
  }
  return css.join("\n");
}

export function generateScoped({ values, scoped }) {
  const light = {},
    dark = {};
  for (const [key, mode] of Object.entries(scoped)) {
    assert(!Object.hasOwn(values, key) || key.startsWith("--moldy-"), key);
    assert(
      Object.keys(mode).every((k) => k === "light" || k === "dark"),
      key,
    );
    light[key] = mode.light;
    if (mode.dark !== undefined) dark[key] = mode.dark;
  }
  for (const theme of [light, { ...light, ...dark }]) {
    validateReferences({
      ...Object.fromEntries(
        Object.entries(values).map(([name, mode]) => [name, mode.light]),
      ),
      ...theme,
      "--font-app": "system-ui",
    });
  }
  const selector = "[data-moldy-pilot]";
  return [
    block(selector, light),
    block(selector + ".dark, .dark " + selector, dark),
  ].join("\n");
}

if (
  process.argv[1] &&
  pathToFileURL(process.argv[1]).href === import.meta.url
) {
  const source = JSON.parse(
    await readFile(new URL("tokens.yaml", import.meta.url), "utf8"),
  );
  for (const [name, css] of [
    ["tokens.css", generate(source)],
    ["scoped.css", generateScoped(source)],
  ]) {
    const target = new URL(name, import.meta.url);
    if (process.argv.includes("--check")) {
      if (css !== (await readFile(target, "utf8")))
        throw Error(
          "Run node packages/design-tokens/generate.mjs and review the CSS diff.",
        );
    } else {
      await writeFile(target, css);
    }
  }
}
