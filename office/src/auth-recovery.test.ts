import { afterEach, expect, it, vi } from "vitest";
import {
  apiFetchResponse,
  apiUpload,
  resetRefreshBackoff,
  resetSessionExpiredFlag,
  setSessionExpiredHandler,
  subscribeAuthRecovery,
} from "@moldy/room-client/api-client";
import {
  beginOrgSwitch,
  finishOrgSwitch,
} from "@moldy/room-client/org-scope-signal";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

const cleanup: (() => void)[] = [];
afterEach(() => {
  while (cleanup.length) cleanup.pop()!();
  setSessionExpiredHandler(null);
  resetSessionExpiredFlag();
  resetRefreshBackoff();
  vi.unstubAllGlobals();
});

it("announces one shared 401 recovery before the refresh is sent and retries both callers", async () => {
  const started = deferred<void>();
  const finish = deferred<Response>();
  const trace: string[] = [];
  const sent = new Map<string, number>();
  const unsubscribe = subscribeAuthRecovery((s) => trace.push(s));
  cleanup.push(unsubscribe);
  vi.stubGlobal("fetch", async (url: string) => {
    if (url.endsWith("/api/auth/refresh")) {
      trace.push("fetch");
      started.resolve();
      return finish.promise;
    }
    const count = sent.get(url) ?? 0;
    sent.set(url, count + 1);
    return new Response(null, { status: count ? 204 : 401 });
  });
  const one = apiFetchResponse("/api/rooms/first");
  const two = apiUpload("/api/rooms/second", new FormData());
  await started.promise;
  expect(trace).toEqual(["refreshing", "fetch"]);
  const late = vi.fn();
  const stop = subscribeAuthRecovery(late);
  expect(late).toHaveBeenCalledWith("refreshing");
  stop();
  finish.resolve(new Response(null, { status: 204 }));
  expect((await one).status).toBe(204);
  await expect(two).resolves.toBeUndefined();
  expect(late).toHaveBeenCalledTimes(1);
  expect([...sent.values()]).toEqual([2, 2]);
  expect(trace).toEqual(["refreshing", "fetch", "recovered"]);
});

it("publishes denied once and preserves the session-expired latch and refresh backoff", async () => {
  const states: string[] = [];
  cleanup.push(subscribeAuthRecovery((s) => states.push(s)));
  const expired = vi.fn();
  setSessionExpiredHandler(expired);
  const fetcher = vi.fn(async () => new Response(null, { status: 401 }));
  vi.stubGlobal("fetch", fetcher);
  expect((await apiFetchResponse("/api/auth/login")).status).toBe(401);
  expect(states).toEqual([]);
  const responses = await Promise.all([
    apiFetchResponse("/api/a"),
    apiFetchResponse("/api/b"),
  ]);
  expect(responses.map((res) => res.status)).toEqual([401, 401]);
  expect((await apiFetchResponse("/api/c")).status).toBe(401);
  expect(states).toEqual(["refreshing", "denied"]);
  expect(expired).toHaveBeenCalledTimes(1);
  expect(fetcher).toHaveBeenCalledTimes(5);
});

it("an invalidated reader and its late org-scoped 401 cannot replay or start another flight", async () => {
  const late = deferred<Response>();
  const states: string[] = [];
  const controller = new AbortController();
  cleanup.push(finishOrgSwitch);
  cleanup.push(
    subscribeAuthRecovery((state) => {
      states.push(state);
      if (state === "refreshing") {
        controller.abort();
        beginOrgSwitch();
      }
    }),
  );
  const fetcher = vi.fn(async (url: string) => {
    if (url.endsWith("/api/auth/refresh"))
      return new Response(null, { status: 204 });
    if (url.endsWith("/late")) return late.promise;
    return new Response(null, { status: 401 });
  });
  vi.stubGlobal("fetch", fetcher);
  const outdated = apiFetchResponse("/api/rooms/late");
  // Organization-independent requests are still bound to the caller's own signal.
  const first = apiFetchResponse("/api/auth/me", { signal: controller.signal });
  await expect(first).rejects.toMatchObject({ name: "AbortError" });
  expect(states).toEqual(["refreshing", "recovered"]);
  late.resolve(new Response(null, { status: 401 }));
  await expect(outdated).rejects.toMatchObject({ name: "AbortError" });
  expect(fetcher).toHaveBeenCalledTimes(3);
  expect(states).toEqual(["refreshing", "recovered"]);
});
