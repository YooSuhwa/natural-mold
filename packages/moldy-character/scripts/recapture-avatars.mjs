import { existsSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../../..");
const frontend = createRequire(join(root, "frontend/package.json"));
const { chromium } = frontend("@playwright/test");

const [base, storageState] = process.argv.slice(2);
if (process.argv.length !== 4 || !URL.canParse(base) || !existsSync(storageState)) {
  console.error("usage: node packages/moldy-character/scripts/recapture-avatars.mjs <office-dev-url> <storage-state.json>");
  process.exit(2);
}

const browser = await chromium.launch({
  args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
});
let report;
const errors = [];
try {
  const context = await browser.newContext({ storageState: resolve(storageState) });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/office/__moldy_avatar_recapture", (route) =>
    route.fulfill({ contentType: "text/html", body: "<!doctype html><html><body></body></html>" }),
  );
  await page.goto(new URL("/office/__moldy_avatar_recapture", base).href);
  report = await page.evaluate(async () => {
    const M = await import(new URL("/office/src/characters/capture-entry.ts", location.href).href);
    const csrf = document.cookie
      .split("; ")
      .find((part) => part.startsWith("moldy_csrf="))
      ?.slice("moldy_csrf=".length);
    const headers = csrf ? { "X-CSRF-Token": decodeURIComponent(csrf) } : {};
    const read = async (path) => {
      const response = await fetch(path, { credentials: "include", cache: "no-store" });
      if (!response.ok) throw Object.assign(new Error(`${path} ${response.status}`), { status: response.status });
      return response.json();
    };
    const result = {
      capture_version: M.CAPTURE_VERSION,
      updated: [],
      skipped_without_edit: [],
      conflicts: [],
      failed: [],
      unchanged: 0,
    };
    const agents = await read("/api/agents");
    for (const { id, name } of agents) {
      try {
        const record = M.parseAppearanceRecord(await read(`/api/agents/${id}/appearance`), id);
        if (!record.can_edit) {
          result.skipped_without_edit.push({ id, name });
          continue;
        }
        const agent = await read(`/api/agents/${id}`);
        if (agent.image_source !== "3d" || (agent.image_capture_version ?? 0) >= M.CAPTURE_VERSION) {
          result.unchanged += 1;
          continue;
        }
        if (!record.image_etag) {
          result.conflicts.push({ id, name, code: "IMAGE_ETAG_MISSING" });
          continue;
        }
        const [image] = await M.capture([{ id, appearance: record.appearance ?? M.defaultAppearance(id) }]);
        const form = new FormData();
        form.append("file", image, "avatar.png");
        form.append("appearance_version", String(record.version));
        form.append("capture_version", String(M.CAPTURE_VERSION));
        const response = await fetch(`/api/agents/${id}/image`, {
          method: "PUT",
          credentials: "include",
          headers: { ...headers, "If-Match": record.image_etag },
          body: form,
        });
        const body = await response.json().catch(() => null);
        if (response.ok) result.updated.push({ id, name, image_capture_version: body?.image_capture_version });
        else if (response.status === 409)
          result.conflicts.push({ id, name, code: body?.error?.code ?? body?.code ?? body?.detail?.code ?? "CONFLICT" });
        else result.failed.push({ id, name, status: response.status, code: body?.error?.code ?? body?.code ?? null });
      } catch (error) {
        result.failed.push({ id, name, error: String(error?.message ?? error) });
      }
    }
    return result;
  });
} finally {
  await browser.close();
}

console.log(JSON.stringify({ ...report, page_errors: errors }, null, 2));
if (report.skipped_without_edit.length) {
  console.error("skipped without edit rights:");
  for (const { id, name } of report.skipped_without_edit) console.error(`  ${id} ${name}`);
}
process.exit(report.failed.length || errors.length ? 1 : 0);
