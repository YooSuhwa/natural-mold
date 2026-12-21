import { mainComposer } from "../scripts/moldy-composer.mjs";

export default async function ({ page, api, step, expect, messages }) {
  const t = messages.featureSettings;
  const feature = t.features.chat.moldy_main;
  const home = () => api.get("/api/moldy/home");
  const before = await home();
  expect(before.status).toBe("ready");
  const open = async () => {
    await page.goto("/settings/organization");
    const toggle = page.getByRole("switch", {
      name: feature.label,
      exact: true,
    });
    await expect(toggle).toBeVisible({ timeout: 60000 });
    await expect(
      page.getByText(feature.description, { exact: true }),
    ).toBeVisible();
    await toggle.scrollIntoViewIfNeeded();
    return toggle;
  };
  const controls = mainComposer({ page, messages, api, expect });
  const hasMain = !!before.main_conversation_id;
  if (hasMain) {
    await page.goto("/");
    await expect(page.locator("[data-main-settings]")).toBeVisible({
      timeout: 60000,
    });
    await controls.change("read_only");
  }
  const toggle = await open();
  await expect(toggle).toBeChecked();
  const row = toggle.locator("../..");
  await expect(
    row.getByText(feature.description, { exact: true }),
  ).toBeVisible();
  await expect(row.getByRole("switch", { name: feature.label })).toBeChecked();
  await step("default", "", row);
  await toggle.click();
  await expect(toggle).not.toBeChecked();
  await expect.poll(async () => (await home()).status).toBe("restricted");
  await page.goto("/");
  await expect(
    page.getByText(messages.moldyHome.restricted, { exact: true }),
  ).toBeVisible();
  await expect(page.locator("[data-main-settings]")).toHaveCount(0);
  await step("off");
  const off = await open();
  await expect(off).not.toBeChecked();
  await page
    .getByText(feature.description, { exact: true })
    .locator("..")
    .getByRole("button", { name: t.reset.organization })
    .click();
  await expect(off).toBeChecked();
  await expect.poll(async () => (await home()).status).toBe("ready");
  await page.reload();
  await expect(toggle).toBeChecked();
  await expect(
    page
      .getByText(feature.description, { exact: true })
      .locator("..")
      .getByRole("button", { name: t.reset.organization }),
  ).toHaveCount(0);
  expect((await home()).main_conversation_id).toBe(before.main_conversation_id);
  await expect(row.getByRole("switch", { name: feature.label })).toBeChecked();
  await step("restored", "", row);
  if (hasMain) {
    expect((await home()).access.effective).toBe("read_only");
    await page.goto("/");
    await controls.check("read_only");
    await step("read-only-restored");
    await controls.change("standard");
  }
}
