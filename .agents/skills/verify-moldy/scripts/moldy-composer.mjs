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
  async function keyboard(mode) {
    const model = bar.getByRole("combobox", { name: t.model });
    const button = access(mode);
    await expect(model).toBeEnabled();
    await model.focus();
    await page.keyboard.press("Enter");
    const choices = page.getByRole("listbox");
    await expect(choices).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(model).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(choices).toHaveCount(0);
    await expect(button).toBeFocused();
    await page.keyboard.press("Enter");
    const modes = page.getByRole("menu");
    await expect(modes).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(button).toBeFocused();
    await page.keyboard.press("Shift+Tab");
    await expect(modes).toHaveCount(0);
    await expect(model).toBeFocused();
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
      await expect(page.getByRole("dialog")).toHaveCount(0);
      await expect(access(next)).toBeFocused();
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
  async function cancelModel(input, draft) {
    const before = await api.get("/api/moldy/home");
    const current = before.models[0];
    const other = before.model_options.find((item) => item.id !== current.id);
    expect(other).toBeTruthy();
    const model = bar.getByRole("combobox", { name: t.model });
    const send = page.locator('[data-main-send] button[type="submit"]');
    const viewport = page.viewportSize();
    await page.setViewportSize({ width: 320, height: 415 });
    await page.getByRole("button", { name: t.add.label, exact: true }).click();
    const sheet = page.getByRole("dialog", { name: t.add.title });
    const [picker] = await Promise.all([
      page.waitForEvent("filechooser"),
      sheet.getByRole("button", { name: t.picker.attach, exact: true }).click(),
    ]);
    const files = ["meeting.txt", "agenda.txt"];
    await picker.setFiles(
      files.map((name) => ({
        name,
        mimeType: "text/plain",
        buffer: Buffer.from(name),
      })),
    );
    await expect(sheet).toHaveCount(0);
    const attachments = page.locator(
      "[data-main-selections] [data-composer-attachment]",
    );
    await expect(attachments).toHaveCount(files.length);
    await expect(send).toBeEnabled();
    await expect(model).toBeEnabled();
    await model.click();
    await page
      .getByRole("option", {
        name: other.display_name,
        exact: true,
      })
      .click();
    await expect(
      bar.getByRole("button", { name: t.applyModel, exact: true }),
    ).toBeEnabled();
    await expect(send).toBeDisabled();
    await expect(send).toBeInViewport({ ratio: 0.99 });
    await expect(input).toBeInViewport({ ratio: 0.99 });
    await input.press("Enter");
    await expect(input).toHaveValue(draft);
    await expect(send).toBeDisabled();
    await bar.getByRole("button", { name: t.cancelModel }).click();
    await expect(model).toBeFocused();
    await expect(model).toContainText(current.display_name);
    await expect(input).toHaveValue(draft);
    await expect(send).toBeEnabled();
    await expect(attachments).toHaveCount(files.length);
    for (let remaining = files.length; remaining > 0; remaining--) {
      const remove = attachments.last().getByRole("button");
      await expect(remove).toBeEnabled();
      const box = await remove.boundingBox();
      expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(44);
      await remove.click();
      await expect(attachments).toHaveCount(remaining - 1);
    }
    await expect(input).toHaveValue(draft);
    if (viewport) await page.setViewportSize(viewport);
    const after = await api.get("/api/moldy/home");
    expect(after.model_selection).toBe(before.model_selection);
  }
  async function checkPanel(dialog) {
    await expect(dialog).toBeVisible();
    const issues = await dialog.evaluate((root) => {
      const selectors = [
        "button",
        'a[data-slot="button"]',
        'input:not([type="hidden"])',
        "textarea",
        "select",
        '[role="combobox"]',
      ];
      const small = [...root.querySelectorAll(selectors.join(","))]
        .filter((el) => el.getClientRects().length > 0)
        .filter((el) => Math.min(el.offsetWidth, el.offsetHeight) < 44)
        .map((el) => el.dataset.slot || el.tagName);
      return { small, overflow: root.scrollWidth > root.clientWidth };
    });
    expect(issues).toEqual({ small: [], overflow: false });
  }
  return { check, change, cancelModel, keyboard, checkPanel };
}
