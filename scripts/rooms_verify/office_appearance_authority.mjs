import assert from "node:assert/strict";
import { createRequire } from "node:module";

const { expect } = createRequire(
  new URL("../../frontend/package.json", import.meta.url),
)("@playwright/test");

const observation = { timeout: 20_000 };

async function csrfHeaders(context, origin) {
  const cookie = (await context.cookies(origin)).find(
    (item) => item.name === "moldy_csrf",
  );
  assert.ok(cookie, "the owner session must carry its CSRF cookie");
  return { "X-CSRF-Token": cookie.value };
}

async function directGrant(manager, path, userId) {
  const result = await manager.request.get(path);
  assert.equal(result.status(), 200);
  const { items } = await result.json();
  const grants = items.filter(
    ({ principal }) => principal.type === "user" && principal.id === userId,
  );
  assert.equal(
    grants.length,
    1,
    "one direct grant is required for this isolated fixture",
  );
  return grants[0];
}

async function setLevel(
  manager,
  headers,
  path,
  grant,
  level,
  confirmDelegation,
) {
  const result = await manager.request.post(path, {
    headers,
    data: {
      principal: grant.principal,
      level,
      expires_at: grant.expires_at,
      confirm_delegation: confirmDelegation,
    },
  });
  assert.ok(
    [200, 201].includes(result.status()),
    `grant update returned ${result.status()}`,
  );
  const saved = await result.json();
  assert.equal(saved.level, level);
  assert.deepEqual(saved.principal, grant.principal);
}

async function readAppearance(context, path) {
  const result = await context.request.get(path);
  assert.equal(result.status(), 200);
  return result.json();
}

async function waitForAccess(context, path, expected) {
  await expect
    .poll(async () => {
      const result = await context.request.get(path);
      if (result.status() === 200)
        return (await result.json()).can_edit ? "editor" : "reader";
      return result.status();
    }, observation)
    .toBe(expected);
}

async function checkReaderView(page, roomId, name, appearancePath) {
  const loaded = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === appearancePath &&
      response.request().method() === "GET",
  );
  await page.goto(`/office/studio?studioRoom=${roomId}`);
  const employee = page.getByRole("button", { name, exact: true });
  await employee.click();
  assert.equal((await (await loaded).json()).can_edit, false);
  await expect(employee).toHaveAttribute("aria-pressed", "true");
  await expect(
    page.getByRole("button", { name: "몰디 꾸미기", exact: true }),
  ).toHaveCount(0);
}

async function changeDraft(dialog) {
  const shape = dialog.getByLabel("체형", { exact: true });
  const next = (await shape.inputValue()) === "mini" ? "chubby" : "mini";
  await shape.selectOption(next);
  await expect(shape).toHaveValue(next);
}

async function deniedSave(page, dialog, path, revoke, status, code) {
  // A backgrounded editor can learn about a revocation after the first Save.
  // Hold its periodic reads to exercise that ordering with the real API.
  const reads = Promise.withResolvers();
  const match = (url) => url.pathname === path;
  const delayRefresh = async (route) => {
    if (route.request().method() === "GET") await reads.promise;
    await route.fallback();
  };
  await page.route(match, delayRefresh);
  try {
    await revoke();
    const [response] = await Promise.all([
      page.waitForResponse(
        (result) =>
          new URL(result.url()).pathname === path &&
          result.request().method() === "PUT",
      ),
      dialog.getByRole("button", { name: "저장", exact: true }).click(),
    ]);
    assert.equal(response.status(), status);
    assert.equal((await response.json()).error.code, code);
    await expect(dialog).toHaveCount(0);
  } finally {
    reads.resolve();
    await page.unroute(match, delayRefresh);
  }
}

export async function verifyRevocation({
  browser,
  fixture,
  loginContext,
  openEditor,
}) {
  const manager = await loginContext(browser, fixture, "manager");
  try {
    const requester = await loginContext(browser, fixture, "requester");
    try {
      const headers = await csrfHeaders(manager, fixture.app_url);
      const agent = fixture.agent_ids[0];
      const room = fixture.room_id;
      const sibling = fixture.sibling_room_id;
      assert.notEqual(room, sibling);
      const user = fixture.accounts.requester.id;
      const agentPath = `/api/resources/agent/${agent}/grants`;
      const roomPath = `/api/resources/room/${sibling}/grants`;
      const appearance = (id) => `/api/rooms/${id}/agents/${agent}/appearance`;
      const agentGrant = await directGrant(manager, agentPath, user);
      const roomGrant = await directGrant(manager, roomPath, user);
      assert.equal(agentGrant.level, "consumer");
      assert.equal(roomGrant.level, "member");
      const info = await requester.request.get(`/api/agents/${agent}`);
      assert.equal(info.status(), 200);
      const { name } = await info.json();
      const original = await readAppearance(manager, appearance(room));
      const page = await requester.newPage();
      await checkReaderView(page, room, name, appearance(room));

      try {
        await setLevel(manager, headers, agentPath, agentGrant, "editor", true);
        await waitForAccess(requester, appearance(room), "editor");
        const editor = await openEditor(page, fixture, agent, room);
        await changeDraft(editor);
        await deniedSave(
          page,
          editor,
          appearance(room),
          async () => {
            await setLevel(
              manager,
              headers,
              agentPath,
              agentGrant,
              "consumer",
              true,
            );
            await waitForAccess(requester, appearance(room), "reader");
          },
          403,
          "permission_required",
        );
        assert.deepEqual(
          await readAppearance(manager, appearance(room)),
          original,
        );
        const employee = page.getByRole("button", { name, exact: true });
        await expect(employee).toBeVisible({ timeout: 8_000 });
        await employee.click();
        await expect(
          page.getByRole("button", { name: "몰디 꾸미기", exact: true }),
        ).toHaveCount(0);
        await checkReaderView(page, room, name, appearance(room));

        await setLevel(manager, headers, agentPath, agentGrant, "editor", true);
        await waitForAccess(requester, appearance(sibling), "editor");
        const secondEditor = await openEditor(page, fixture, agent, sibling);
        await changeDraft(secondEditor);
        try {
          await deniedSave(
            page,
            secondEditor,
            appearance(sibling),
            async () => {
              const removed = await manager.request.delete(
                `/api/grants/${roomGrant.grant_id}`,
                { headers },
              );
              assert.equal(removed.status(), 204);
              await waitForAccess(requester, appearance(sibling), 404);
              await waitForAccess(requester, appearance(room), "editor");
            },
            404,
            "ROOM_NOT_FOUND",
          );
          assert.deepEqual(
            await readAppearance(manager, appearance(sibling)),
            original,
          );
          await page.reload();
          await expect(
            page.getByText("연결한 직원의 열람 권한을 확인할 수 없습니다.", {
              exact: false,
            }),
          ).toBeVisible(observation);
          await expect(
            page.getByRole("button", { name, exact: true }),
          ).toHaveCount(0);
          await expect(
            page.getByRole("button", { name: "몰디 꾸미기", exact: true }),
          ).toHaveCount(0);
        } finally {
          await setLevel(
            manager,
            headers,
            roomPath,
            roomGrant,
            roomGrant.level,
            false,
          );
        }
      } finally {
        await setLevel(
          manager,
          headers,
          agentPath,
          agentGrant,
          agentGrant.level,
          true,
        );
      }
      await waitForAccess(requester, appearance(room), "reader");
      await waitForAccess(requester, appearance(sibling), "reader");
      assert.deepEqual(
        await readAppearance(manager, appearance(room)),
        original,
      );
      return {
        agentEditRevoked: { saveStatus: 403, entryRemoved: true },
        siblingMembershipRevoked: {
          readStatus: 404,
          saveStatus: 404,
          originalRoomEditable: true,
          rosterHiddenOnReload: true,
        },
        versionUnchanged: true,
        grantsRestored: true,
      };
    } finally {
      await requester.close();
    }
  } finally {
    await manager.close();
  }
}
