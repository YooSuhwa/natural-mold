import "./office-directory.css";
import { lazy, useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, Navigate, useNavigate } from "@tanstack/react-router";
import { apiFetch, ApiError } from "@moldy/room-client/api-client";
import { useTranslations } from "use-intl";
import {
  OfficeNotice,
  officeLogin,
  type ProductScope,
} from "./office-access-boundary";

const RoomRoster = lazy(() => import("./room-roster"));
const pageSize = 20;
const uuid = /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i;
type Room = { id: string; name?: string | null; archived_at: string | null; textCommandsAvailable?: boolean; response_mode?: string };
export interface DirectorySearch {
  q?: string;
  page?: number;
}

export function directorySearch(raw: Record<string, unknown>): DirectorySearch {
  const q = typeof raw.q === "string" ? raw.q.trim().slice(0, 200) : "";
  const page = Number(raw.page);
  return {
    ...(q && { q }),
    ...(Number.isSafeInteger((page - 1) * pageSize) &&
      Number.isInteger(page) &&
      page > 1 && { page }),
  };
}

async function readRooms(
  signal: AbortSignal,
  count: number,
  { q, page }: DirectorySearch = {},
) {
  const params = new URLSearchParams({ limit: String(count) });
  if (q) params.set("search", q);
  if (page && page > 1) params.set("offset", String((page - 1) * pageSize));
  return apiFetch<{ items: Room[]; has_more: boolean }>(
    "/api/rooms?" + params,
    { signal, cache: "no-store" },
  );
}

function ReadFailure({
  error,
  retry,
  room = false,
}: {
  error: Error | null;
  retry: () => void;
  room?: boolean;
}) {
  const status = error instanceof ApiError ? error.status : 0;
  useEffect(() => {
    if (status === 401) officeLogin();
  }, [status]);
  if (status === 401) return <OfficeNotice message="loading" />;
  if (status === 403 || status === 404 || status === 410)
    return (
      <OfficeNotice
        message={room ? "roomUnavailable" : "unavailable"}
        roomList={room}
      />
    );
  return <OfficeNotice message="error" retry={retry} />;
}

function Empty({ scope }: { scope: ProductScope }) {
  const t = useTranslations("directory");
  return (
    <>
      <h2>{t("empty")}</h2>
      {scope.canCreate ? (
        <a href="/projects">{t("create")}</a>
      ) : (
        <p>{t("invite")}</p>
      )}
    </>
  );
}

export function OfficeHome({ scope }: { scope: ProductScope }) {
  const t = useTranslations("directory");
  const rooms = useQuery({
    queryKey: ["office", scope.user, scope.org, "home"],
    queryFn: ({ signal }) => readRooms(signal, 2),
    refetchInterval: 15000,
  });
  if (rooms.isPending) return <OfficeNotice message="loading" />;
  if (rooms.isError)
    return (
      <ReadFailure error={rooms.error} retry={() => void rooms.refetch()} />
    );
  const [only] = rooms.data.items;
  if (only && rooms.data.items.length === 1 && !rooms.data.has_more)
    return (
      <Navigate to="/rooms/$roomId" params={{ roomId: only.id }} replace />
    );
  if (only) return <Navigate to="/rooms" search={{}} replace />;
  return (
    <main className="office-product office-directory">
      <header>
        <h1>{t("home")}</h1>
      </header>
      <article className="office-room-panel">
        <Empty scope={scope} />
      </article>
    </main>
  );
}

export function OfficeDirectory({
  scope,
  search,
}: {
  scope: ProductScope;
  search: DirectorySearch;
}) {
  const t = useTranslations("directory");
  const navigate = useNavigate();
  const { q = "", page = 1 } = search;
  const [input, setInput] = useState(q);
  useEffect(() => setInput(q), [q]);
  const rooms = useQuery({
    queryKey: ["office", scope.user, scope.org, "directory", q, page],
    queryFn: ({ signal }) => readRooms(signal, pageSize, search),
    refetchInterval: 15000,
  });
  const change = (q: string, page: number) =>
    void navigate({ to: "/rooms", search: directorySearch({ q, page }) });
  if (rooms.isError)
    return (
      <ReadFailure error={rooms.error} retry={() => void rooms.refetch()} />
    );
  return (
    <main className="office-product office-directory">
      <header>
        <h1>{t("list")}</h1>
        {scope.canCreate && (q || page > 1 || !!rooms.data?.items.length) && (
          <a href="/projects">{t("create")}</a>
        )}
      </header>
      <article className="office-room-panel">
        <form
          role="search"
          onSubmit={(event) => {
            event.preventDefault();
            change(input, 1);
          }}
        >
          <label>
            {t("search")}
            <input
              type="search"
              maxLength={200}
              value={input}
              onChange={(event) => setInput(event.currentTarget.value)}
            />
          </label>
          <button>{t("submit")}</button>
          {q && (
            <button type="button" onClick={() => change("", 1)}>
              {t("clear")}
            </button>
          )}
        </form>
        {rooms.isPending ? (
          <p role="status">{t("loading")}</p>
        ) : rooms.data.items.length ? (
          <ul className="office-room-list">
            {rooms.data.items.map((room) => (
              <li key={room.id}>
                <Link
                  className="office-room-card"
                  to="/rooms/$roomId"
                  params={{ roomId: room.id }}
                >
                  {room.name || t("unnamed")}
                </Link>
              </li>
            ))}
          </ul>
        ) : q || page > 1 ? (
          <p role="status">{t("noResults")}</p>
        ) : (
          <Empty scope={scope} />
        )}
        {(page > 1 || rooms.data?.has_more) && (
          <nav aria-label={t("list")}>
            <button disabled={page === 1} onClick={() => change(q, page - 1)}>
              {t("previous")}
            </button>
            <span>{t("page", { page })}</span>
            <button
              disabled={!rooms.data?.has_more}
              onClick={() => change(q, page + 1)}
            >
              {t("next")}
            </button>
          </nav>
        )}
      </article>
    </main>
  );
}

export function OfficeRoom({
  scope,
  roomId,
}: {
  scope: ProductScope;
  roomId: string;
}) {
  const valid = uuid.test(roomId);
  const detail = useQuery({
    queryKey: ["office", scope.user, scope.org, "room", roomId],
    enabled: valid,
    queryFn: ({ signal }) =>
      apiFetch<Room>("/api/rooms/" + encodeURIComponent(roomId), {
        signal,
        cache: "no-store",
      }),
    refetchInterval: 15000,
  });
  if (!valid) return <OfficeNotice message="roomUnavailable" roomList />;
  const failure = detail.isError && (
    <ReadFailure
      error={detail.error}
      retry={() => void detail.refetch()}
      room
    />
  );
  const status = detail.error instanceof ApiError ? detail.error.status : 0;
  if (failure && (!detail.data || [401, 403, 404, 410].includes(status)))
    return failure;
  if (!detail.data) return <OfficeNotice message="loading" />;
  const suspended = !!scope.retryAccess || (detail.isError && status !== 429);
  return (
    <RoomRoster
      key={scope.user + "/" + scope.org + "/" + roomId}
      roomId={roomId}
      identityKey={scope.user + "/" + scope.org}
      archived={Boolean(detail.data.archived_at)}
      responseMode={detail.data.response_mode}
      textCommandsAvailable={!detail.isError && detail.data.textCommandsAvailable === true}
      accessSuspended={suspended}
      onAccessRetry={scope.retryAccess ?? (() => void detail.refetch())}
    />
  );
}
