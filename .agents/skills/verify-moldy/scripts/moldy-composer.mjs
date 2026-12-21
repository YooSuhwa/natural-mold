export function mainComposer({ page, messages, api, expect }) {
  const t = messages.moldyHome;
  const a = t.access;
  const bar = page.locator("[data-main-settings]");
  const access = (mode) =>
    bar.getByRole("button", {
      name: a.name + " · " + a[mode],
      exact: true,
    });
  const option = (mode) =>
    page.getByRole("menuitem").filter({
      has: page.getByText(a[mode], { exact: true }),
    });
  async function check(mode) {
    await expect(bar).toHaveCount(1);
    await expect(bar.getByRole("combobox", { name: t.model })).toBeVisible();
    await expect(access(mode)).toBeVisible({ timeout: 15000 });
    await expect(bar).toHaveAttribute("aria-busy", "false", { timeout: 15000 });
  }
  async function change(next) {
    const previous = next === "read_only" ? "standard" : "read_only";
    const home = () => api.get("/api/moldy/home");
    const before = await home();
    await check(previous);
    await access(previous).click();
    if (previous === "read_only") await expect(option("full")).toBeDisabled();
    await option(next).click();
    if (next === "standard") {
      const confirm = page.getByRole("dialog", { name: a.toStandard });
      await confirm
        .getByRole("button", { name: a.switch, exact: true })
        .click();
      await expect(confirm).toBeHidden();
    }
    await check(next);
    const after = await home();
    expect(after.main_conversation_id).toBe(before.main_conversation_id);
    expect(after.main_generation).toBe(before.main_generation);
    if (before.main_conversation_id) {
      expect(after.access.effective).toBe(next);
      expect(after.access.preferred).toBe(next);
      expect(after.access.revision).not.toBe(before.access.revision);
    }
  }
  return { check, change };
}
