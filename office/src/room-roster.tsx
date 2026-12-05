import { useEffect, useMemo, useSyncExternalStore } from "react";
import { useTranslations } from "use-intl";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import { OfficeRoomReader } from "./room-reader";

function Work({ roomId, row }: { roomId: string; row: ActiveAssignment }) {
  const t = useTranslations();
  const title = row.message_label || t("workWithoutTitle");
  const target =
    row.thread_id &&
    new URLSearchParams({
      thread: row.thread_id,
      msg: row.message_id,
      ...(row.detail_allowed
        ? { panel: "assignment:" + row.assignment_id }
        : {}),
    });
  return (
    <li>
      <span>{t(row.status)}</span>{" "}
      {target ? <a href={`/projects/${roomId}?${target}`}>{title}</a> : title}
    </li>
  );
}

export default function RoomRoster({ roomId }: { roomId: string }) {
  const t = useTranslations();
  const reader = useMemo(() => new OfficeRoomReader(roomId), [roomId]);
  const state = useSyncExternalStore(reader.subscribe, reader.getSnapshot);
  useEffect(() => reader.open(), [reader]);
  const staff = state.staff;
  const members = new Map(
    staff?.agents.map((agent) => [agent.agent_id, agent]),
  );
  const agents = staff?.authors.filter(
    (author) => author.kind === "agent" && members.has(author.id),
  );
  const visible = new Set(agents?.map((agent) => agent.id));
  const unlinked = staff?.assignments.filter(
    (row) => !row.assignee.id || !visible.has(row.assignee.id),
  );
  return (
    <main className="room-roster">
      <header>
        <h1>{t("title")}</h1>
        <a href="/projects">{t("roomList")}</a>
      </header>
      <article aria-busy={state.status === "loading"}>
        <h2>{t("people")}</h2>
        {state.status !== "ready" && <p role="status">{t(state.status)}</p>}
        {agents && !agents.length && <p>{t("noStaff")}</p>}
        {agents?.map((agent) => {
          const tasks = staff!.assignments.filter(
            (row) =>
              row.assignee.kind === "agent" && row.assignee.id === agent.id,
          );
          const member = members.get(agent.id)!;
          return (
            <section key={agent.id} aria-label={agent.displayName}>
              <h3>{agent.displayName}</h3>
              <small>
                {agent.roleLabel || t(member.role)} · {t(member.availability)}
              </small>
              {tasks.length ? (
                <ul>
                  {tasks.map((row) => (
                    <Work key={row.assignment_id} roomId={roomId} row={row} />
                  ))}
                </ul>
              ) : (
                <div>{t("noWork")}</div>
              )}
            </section>
          );
        })}
        {!!unlinked?.length && (
          <section>
            <h3>{t("unlinkedWork")}</h3>
            <ul>
              {unlinked.map((row) => (
                <Work key={row.assignment_id} roomId={roomId} row={row} />
              ))}
            </ul>
          </section>
        )}
        {staff?.authors.some((author) => author.kind === "user") && (
          <section>
            <h3>{t("roomMembers")}</h3>
            <ul>
              {staff.authors
                .filter((author) => author.kind === "user")
                .map((author) => (
                  <li key={author.id}>{author.displayName}</li>
                ))}
            </ul>
          </section>
        )}
      </article>
    </main>
  );
}
