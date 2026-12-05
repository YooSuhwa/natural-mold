import { useEffect, useRef, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, apiFetch } from "@moldy/room-client/api-client";
import { officeAccess } from "@moldy/room-client/office-access";
import { useTranslations } from "use-intl";
import { readOfficeIdentity, type OfficeIdentity } from "./office-identity";

export interface ProductScope extends OfficeIdentity {
  canCreate: boolean;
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
}: {
  children: (scope: ProductScope) => ReactNode;
}) {
  const client = useQueryClient();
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
  useEffect(() => {
    let active = true;
    let revision = 0;
    function hide() {
      ++revision;
      setCovered(true);
    }
    async function recheck() {
      hide();
      if (document.hidden) return;
      const current = revision;
      const checked = await access.refetch();
      if (!active || current !== revision || document.hidden) return;
      const scope = checked.data;
      if (!checked.isError && scope?.canRead) {
        if (
          previous.current &&
          previous.current !== scope.user + "/" + scope.org
        )
          return;
        await client.refetchQueries({
          queryKey: ["office", scope.user, scope.org],
          type: "active",
        });
      }
      if (active && current === revision && !document.hidden) setCovered(false);
    }
    document.addEventListener("visibilitychange", recheck);
    window.addEventListener("focus", recheck);
    window.addEventListener("pagehide", hide);
    window.addEventListener("pageshow", recheck);
    return () => {
      active = false;
      document.removeEventListener("visibilitychange", recheck);
      window.removeEventListener("focus", recheck);
      window.removeEventListener("pagehide", hide);
      window.removeEventListener("pageshow", recheck);
    };
  }, [access.refetch, client]);
  const expired =
    access.error instanceof ApiError && access.error.status === 401;
  useEffect(() => {
    if (expired) officeLogin();
  }, [expired]);
  if (switched || expired || access.isPending)
    return <OfficeNotice message="loading" />;
  if (access.isError)
    return <OfficeNotice message="error" retry={() => void access.refetch()} />;
  if (!access.data?.canRead) return <OfficeNotice message="unavailable" />;
  return (
    <>
      {covered && <OfficeNotice message="loading" />}
      <div className="office-scope" hidden={covered} inert={covered}>
        {children(access.data)}
      </div>
    </>
  );
}
