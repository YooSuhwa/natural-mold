import { guardAccessChanges } from "@moldy/room-client/access-change";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, apiFetch } from "@moldy/room-client/api-client";
import { officeAccess } from "@moldy/room-client/office-access";
import { useTranslations } from "use-intl";
import { readOfficeIdentity, type OfficeIdentity } from "./office-identity";

export interface ProductScope extends OfficeIdentity {
  canCreate: boolean;
  retryAccess?: () => void;
}

export function officeLogin() {
  window.location.replace(
    "/login?" +
      new URLSearchParams({ callbackUrl: location.pathname + location.search }),
  );
}

export function OfficeNotice({
  message,
  retry,
  roomList = false,
}: {
  message: "loading" | "error" | "roomUnavailable" | "unavailable";
  retry?: () => void;
  roomList?: boolean;
}) {
  const t = useTranslations("directory");
  return (
    <main className="office-product office-directory">
      <header>
        <h1>{t("home")}</h1>
      </header>
      <article className="office-room-panel">
        <p role="status">{t(message)}</p>
        {retry && <button onClick={retry}>{t("retry")}</button>}
        {roomList ? (
          <a href="/office/rooms">{t("list")}</a>
        ) : (
          message === "unavailable" && <a href="/projects">{t("projects")}</a>
        )}
      </article>
    </main>
  );
}

export function OfficeAccessCover({
  notice,
  children,
}: {
  notice?: ReactNode;
  children: ReactNode;
}) {
  return (
    <>
      {notice}
      <div
        className="office-scope"
        hidden={Boolean(notice)}
        inert={Boolean(notice)}
      >
        {children}
      </div>
    </>
  );
}

async function readAccess(signal: AbortSignal) {
  const identity = await readOfficeIdentity(signal);
  if (!identity) return null;
  const result = await apiFetch<{
    settings: { key: string; value: unknown; reason?: string | null }[];
  }>("/api/me/settings", { signal, cache: "no-store" });
  const access = officeAccess(result.settings);
  return { ...identity, ...access };
}

export function OfficeAccessBoundary({
  children,
  room = false,
}: {
  children: (scope: ProductScope) => ReactNode;
  room?: boolean;
}) {
  const client = useQueryClient();
  useEffect(() => guardAccessChanges(() => client.clear()), [client]);
  const [covered, setCovered] = useState(document.hidden);
  const previous = useRef<string | null>(null);
  const access = useQuery({
    queryKey: ["office-access"],
    queryFn: ({ signal }) => readAccess(signal),
    refetchInterval: 15000,
    refetchOnWindowFocus: false,
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
  const identity = access.data && access.data.user + "/" + access.data.org;
  const switched =
    identity && previous.current && identity !== previous.current;
  useEffect(() => {
    if (switched) {
      client.clear();
      location.replace("/office/");
    } else if (identity) previous.current = identity;
  }, [switched, identity, client]);
  const revision = useRef(0);
  const waitForAdmission = useRef(false);
  const editor = useRef<WeakRef<HTMLElement> | null>(null);
  const hide = useCallback(() => {
    ++revision.current;
    const active = document.activeElement;
    if (active instanceof HTMLElement && active.closest(".office-scope") &&
        active.matches("textarea, input[type=text], input[type=search], select")) {
      editor.current = new WeakRef(active);
    }
    setCovered(true);
  }, []);
  // The inert access cover clears keyboard focus on window activation. Restore
  // only the original live control after reauthorization, never its contents.
  useLayoutEffect(() => {
    if (covered) return;
    const control = editor.current?.deref();
    editor.current = null;
    if (!control?.isConnected || switched || !access.isSuccess || !access.data?.canRead ||
        document.hidden || document.activeElement !== document.body ||
        control.closest("[hidden], [inert]") || !control.getClientRects().length) return;
    control.focus({ preventScroll: true });
  }, [access.data, access.isSuccess, covered, switched]);
  const refetch = access.refetch;
  const recheck = useCallback(async () => {
    hide();
    if (document.hidden) return;
    const current = revision.current;
    const checked = await refetch();
    if (current !== revision.current || document.hidden) return;
    waitForAdmission.current =
      checked.error instanceof ApiError && checked.error.status === 429;
    if (waitForAdmission.current) return;
    const scope = checked.data;
    if (!checked.isError && scope?.canRead) {
      if (previous.current && previous.current !== scope.user + "/" + scope.org)
        return;
      await client.refetchQueries({
        queryKey: ["office", scope.user, scope.org],
        type: "active",
      });
    }
    if (current === revision.current && !document.hidden) setCovered(false);
  }, [client, hide, refetch]);
  useEffect(() => {
    if (access.isSuccess && waitForAdmission.current && !document.hidden) {
      waitForAdmission.current = false;
      void recheck();
    }
  }, [access.isSuccess, recheck]);
  useEffect(() => {
    document.addEventListener("visibilitychange", recheck);
    window.addEventListener("focus", recheck);
    window.addEventListener("pagehide", hide);
    window.addEventListener("pageshow", recheck);
    return () => {
      ++revision.current;
      document.removeEventListener("visibilitychange", recheck);
      window.removeEventListener("focus", recheck);
      window.removeEventListener("pagehide", hide);
      window.removeEventListener("pageshow", recheck);
    };
  }, [hide, recheck]);
  const status =
    access.error instanceof ApiError ? access.error.status : undefined;
  const expired = status === 401;
  useEffect(() => {
    if (expired) officeLogin();
  }, [expired]);
  if (switched || expired || access.isPending)
    return <OfficeNotice message="loading" />;
  if (status === 403 || status === 404 || status === 410)
    return <OfficeNotice message="unavailable" />;
  const failure = access.isError && (
    <OfficeNotice message="error" retry={recheck} />
  );
  if (failure && !access.data?.canRead) return failure;
  if (!access.data?.canRead) return <OfficeNotice message="unavailable" />;
  const suspendRoom = room && access.isError && status !== 429;
  const retainRoom = room && access.isError && status === 429 && !covered;
  return (
    <OfficeAccessCover
      notice={
        !suspendRoom &&
        !retainRoom &&
        (failure || (covered && <OfficeNotice message="loading" />))
      }
    >
      {children(
        suspendRoom ? { ...access.data, retryAccess: recheck } : access.data,
      )}
    </OfficeAccessCover>
  );
}
