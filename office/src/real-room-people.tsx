import { useEffect, useId, useState } from "react";
import { useTranslations } from "use-intl";
import { apiFetch } from "@moldy/room-client/api-client";
import { withOrgScopeSignal } from "@moldy/room-client/org-scope-signal";
import type {
  OfficeEmployee,
  OfficeRoster,
} from "@moldy/room-client/office-room";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import type { RoomRosterEntry } from "@moldy/room-client/room-types";
import { BreakSuggestion } from "./break-suggestion";
import type { RealRoomCameraControls } from "./real-room-canvas";
import EmployeeRecord from "./employee-record";
import type { WorkEntry } from "./work-inbox";
import { OfficeIcon } from "./office-icon";
import { representativeWork } from "./room-work";
import "./real-room-people.css";

type Staff = OfficeRoster & { assignments: readonly ActiveAssignment[] };

interface PeopleProps {
  roomId: string;
  staff?: Staff;
  entries: readonly WorkEntry[];
  selectedId: string | null;
  seats: readonly (string | null)[] | null;
  afterHours?: boolean;
  workKnown: boolean;
  verified: boolean;
  panelHidden: boolean;
  directoryVisible: boolean;
  canRequest: boolean;
  report?: { key: string; attempt: number };
  clearReport?: () => void;
  onSelect: (id: string, opener: HTMLButtonElement) => void;
  onClose: () => void;
  onEdit: (id: string) => void;
  onWork: (assignmentId: string) => void;
  suggestBreak?: RealRoomCameraControls["suggestBreak"];
  onRequest: (employee: OfficeEmployee) => void;
  onDecide?: (row: ActiveAssignment) => void;
}

function Avatar({ author }: { author: RoomRosterEntry }) {
  const [failed, setFailed] = useState<string>();
  const src = author.avatarRef;
  return (
    <span
      className="real-person-avatar"
      data-color={author.avatarColor}
      aria-hidden="true"
    >
      {src && src !== failed ? (
        <img
          src={src}
          alt=""
          width="36"
          height="36"
          onError={() => setFailed(src)}
        />
      ) : (
        author.avatarInitials ||
        Array.from(author.displayName.trim()).slice(0, 1).join("")
      )}
    </span>
  );
}

function WorkList({
  roomId,
  rows,
  workKnown,
  verified,
  onDecide,
}: {
  roomId: string;
  rows: readonly ActiveAssignment[];
  workKnown: boolean;
  verified: boolean;
  onDecide?: (row: ActiveAssignment) => void;
}) {
  const t = useTranslations();
  const p = useTranslations("realRoomPeople");
  if (!workKnown)
    return <div className="real-work-empty">{p("unknownWork")}</div>;
  if (!rows.length) return <div className="real-work-empty">{t("noWork")}</div>;
  return (
    <ul className="real-work-list">
      {rows.map((row) => {
        const wait =
          row.status === "waiting" && row.detail_allowed
            ? row.wait_reason
            : undefined;
        const status =
          wait === "approval" || wait === "question" || wait === "connection"
            ? p("wait." + wait)
            : t(row.status);
        const target =
          verified &&
          row.thread_id &&
          new URLSearchParams({
            thread: row.thread_id,
            msg: row.message_id,
            ...(row.detail_allowed
              ? { panel: "assignment:" + row.assignment_id }
              : {}),
          });
        return (
          <li
            key={row.assignment_id}
            data-office-assignment-id={row.assignment_id}
          >
            <span className="real-work-status" data-status={row.status}>
              {status}
            </span>
            {target ? (
              <a href={`/projects/${roomId}?${target}`}>
                {row.message_label || t("workWithoutTitle")}
              </a>
            ) : (
              row.message_label && <span>{row.message_label}</span>
            )}
            {verified && wait && row.can_decide && onDecide && (
              <button type="button" onClick={() => onDecide(row)}>{p("respond")}</button>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function EmployeeTools({ id, visible }: { id: string; visible: boolean }) {
  const p = useTranslations("realRoomPeople");
  const [tools, setTools] = useState<readonly string[]>();
  useEffect(() => {
    if (!visible) return;
    const session = new AbortController();
    const path = "/api/agents/" + id;
    const signal = withOrgScopeSignal(path, session.signal);
    const names = (rows?: readonly { name?: string }[]) => Array.isArray(rows)
      ? rows.flatMap((row) => typeof row?.name === "string" && row.name.trim() ? [row.name] : []) : [];
    void apiFetch<{ tools?: { name?: string }[]; mcp_tools?: { name?: string }[] }>(path, { signal })
      .then((agent) => { if (!signal?.aborted) setTools([...new Set([...names(agent.tools), ...names(agent.mcp_tools)])]); })
      .catch(() => { if (!signal?.aborted) setTools([]); });
    return () => session.abort();
  }, [id, visible]);
  if (!visible) return null;
  return <section className="office-staff-tools">
    <h3>{p("toolsTitle")}</h3>
    {tools?.length ? <ul>{tools.map((name) => <li key={name}>{name}</li>)}</ul>
      : <p>{p(tools ? "noVisibleTools" : "loading")}</p>}
  </section>;
}

function EmployeeMeta({
  employee,
  afterHours,
  seats,
  id,
  work,
}: {
  employee: OfficeEmployee;
  seats: PeopleProps["seats"];
  afterHours?: boolean;
  id?: string;
  work?: ReturnType<typeof representativeWork>;
}) {
  const t = useTranslations();
  const p = useTranslations("realRoomPeople");
  const rt = useTranslations("realRoom");
  const seat = seats?.indexOf(employee.agentId);
  return (
    <span className="real-person-meta" id={id}>
      <span>{t(employee.role)}</span>
      {employee.author.isTeamLead && <span data-office-role="lead" className="office-employee-role">{rt("teamLead")}</span>}
      <span>
        {t(employee.author.canRequest ? employee.availability : "unavailable")}
      </span>
      {seat !== undefined && (
        <span>
          {seat < 0 ? afterHours && work === "idle" ? rt("hours.away") : p("outsideDesks") : p("seat", { number: seat + 1 })}
        </span>
      )}
      {work && (
        <span className="office-work-line">
          <span data-office-work={work}>
            {work === "unknown"
              ? p("unknownWork")
              : t(work === "idle" ? "noWork" : work)}
          </span>
        </span>
      )}
    </span>
  );
}

export default function RealRoomPeople({
  roomId,
  staff,
  entries,
  selectedId,
  seats,
  afterHours,
  workKnown,
  verified,
  panelHidden,
  directoryVisible,
  canRequest,
  report, clearReport,
  onSelect,
  onEdit,
  onClose,
  suggestBreak,
  onWork,
  onRequest,
  onDecide,
}: PeopleProps) {
  const t = useTranslations();
  const p = useTranslations("realRoomPeople");
  const listHeading = useId();
  const panelHeading = useId();
  const panelId = useId();
  const [tabs, setTabs] = useState<Record<string, "now" | "log">>({});
  const employees = staff?.employees ?? [];
  const rowsByAgent = new Map(
    employees.map((agent) => [agent.agentId, [] as ActiveAssignment[]]),
  );
  const unlinked: ActiveAssignment[] = [];
  for (const row of staff?.assignments ?? []) {
    const id = row.assignee.kind === "agent" && row.assignee.id;
    const rows = id && rowsByAgent.get(id);
    (rows || unlinked).push(row);
  }
  const selected = employees.find(
    (agent) => agent.agentId === selectedId,
  );
  // During a server-requested roster replacement the caller passes only the
  // selected id. Leave the panel mounted without rendering old employee data.
  const panelAgent = selected?.agentId ?? (!staff ? selectedId : null);
  const selectedWork = selected ? rowsByAgent.get(selected.agentId) ?? [] : [];
  const members = staff?.authors.filter((author) => author.kind === "user") ?? [];
  const workProps = { roomId, workKnown, verified, onDecide };
  const tab = report ? "log" : panelAgent ? tabs[panelAgent] ?? "now" : "now";
  const setTab = (next: "now" | "log") => {
    clearReport?.();
    if (selected) setTabs((previous) => ({ ...previous, [selected.agentId]: next }));
  };
  return (
    <div className="real-room-people">
      {panelAgent && (
        <section
          className="office-side-panel office-paper office-staff-card"
          data-office-panel="person"
          aria-busy={!staff || undefined}
          hidden={panelHidden}
          id={panelId}
          aria-labelledby={panelHeading}
          onKeyDown={(event) => {
            if (
              event.key === "Escape" &&
              !event.defaultPrevented &&
              !(event.target as Element).closest("dialog")
            ) {
              event.preventDefault();
              onClose();
            }
          }}
        >
          <div className="real-person-panel-heading office-paper-heading">
            {selected && <Avatar author={selected.author} />}
            <div className="office-staff-identity">
              <h2 id={panelHeading} data-office-panel-title tabIndex={-1}>{selected?.name ?? p("loading")}</h2>
              {selected?.author.description && <p className="office-staff-description">{selected.author.description}</p>}
              {selected && <EmployeeMeta afterHours={afterHours} employee={selected} seats={seats} work={representativeWork(selectedWork, selected.agentId, workKnown)} />}
            </div>
            <button type="button" className="office-paper-close" onClick={onClose} aria-label={p("close")}>
              <OfficeIcon name="close" />
            </button>
          </div>
          <div className="office-staff-tabs" role="tablist" aria-label={p("employeeTabs")}>
            {(["now", "log"] as const).map((item) => (
              <button type="button" role="tab" key={item} id={panelId + "-" + item} disabled={!selected}
                aria-selected={item === tab} aria-controls={panelId + "-contents"} tabIndex={item === tab ? 0 : -1}
                onClick={() => setTab(item)} onKeyDown={(event) => {
                  if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
                  event.preventDefault();
                  const next = item === "now" ? "log" : "now";
                  setTab(next);
                  document.getElementById(panelId + "-" + next)?.focus();
                }}>{p(item)}</button>
            ))}
          </div>
          <div className="office-paper-body" id={panelId + "-contents"} role="tabpanel" aria-labelledby={panelId + "-" + tab}>
            <EmployeeRecord onWork={onWork} initialAssignment={report}
              key={roomId + "/" + panelAgent + "/" + tab + "/" + (report?.key ?? "")}
              roomId={roomId} employeeId={panelAgent} active={selectedWork} entries={entries}
              verified={verified} tab={tab} visible={!panelHidden}>
              {tab === "now" && selectedWork.length > 0 && <WorkList {...workProps} rows={selectedWork} />}
            </EmployeeRecord>
            {selected && tab === "now" && verified && workKnown && !selectedWork.length &&
              seats?.includes(selected.agentId) && suggestBreak &&
              <BreakSuggestion key={"break/" + selected.agentId} id={selected.agentId} suggest={suggestBreak}
                partners={employees.filter(person => person.agentId !== selected.agentId &&
                  seats.includes(person.agentId) && !rowsByAgent.get(person.agentId)?.length)} />}
            {selected && tab === "now" && verified && <EmployeeTools key={"tools/" + selected.agentId} id={selected.agentId} visible={!panelHidden} />}
          </div>
          <div className="real-person-actions office-paper-actions">
            {selected?.record.can_edit && staff && !staff.readOnly && (
              <button data-office-person-edit
                type="button"
                disabled={!verified}
                onClick={() => onEdit(selected.agentId)}
              >
                {t("studioRoster.wardrobe")}
              </button>
            )}
            {verified && canRequest && selected?.author.canRequest && (
              <button type="button" data-office-person-request data-office-open-conversation onClick={() => onRequest(selected)}><OfficeIcon name="chat" />{p("directRequest")}</button>
            )}
            {verified && selected && (
              <a
                href={`/projects/${roomId}?${new URLSearchParams({ panel: "agent:" + selected.agentId })}`}
              >
                {p("roomView")}
              </a>
            )}
          </div>
        </section>
      )}
      <section className="real-people-directory" aria-labelledby={listHeading} hidden={!staff || !directoryVisible}>
        <h2 id={listHeading}>{t("people")}</h2>
        {employees.length === 0 && (
          <div className="real-work-empty">{t("noStaff")}</div>
        )}
        <ul className="real-employee-list">
          {employees.map((employee) => (
            <li key={employee.agentId}>
              <button
                type="button"
                className="real-person-select"
                data-office-roster-id={employee.agentId}
                aria-label={employee.name}
                aria-describedby={`${listHeading}-${employee.agentId}`}
                aria-expanded={selectedId === employee.agentId}
                aria-controls={
                  selectedId === employee.agentId ? panelId : undefined
                }
                onClick={(event) =>
                  onSelect(employee.agentId, event.currentTarget)
                }
              >
                <Avatar author={employee.author} />
                <span className="real-person-summary">
                  <span className="real-person-name">{employee.name}</span>
                  <EmployeeMeta
                    employee={employee}
                    seats={seats}
                    afterHours={afterHours}
                    id={`${listHeading}-${employee.agentId}`}
                    work={representativeWork(
                      rowsByAgent.get(employee.agentId)!,
                      employee.agentId,
                      workKnown,
                    )}
                  />
                </span>
              </button>
              {!selected &&
                workKnown &&
                rowsByAgent.get(employee.agentId)!.length > 0 && (
                  <WorkList
                    {...workProps}
                    rows={rowsByAgent.get(employee.agentId)!}
                  />
                )}
            </li>
          ))}
        </ul>
      </section>
      {!selected && workKnown && unlinked.length > 0 && (
        <section className="real-people-other" hidden={!directoryVisible}>
          <h3>{t("unlinkedWork")}</h3>
          <WorkList {...workProps} rows={unlinked} />
        </section>
      )}
      {members.length > 0 && (
        <section className="real-people-other" hidden={!directoryVisible}>
          <h3>{t("roomMembers")}</h3>
          <ul className="real-room-members">
            {members.map((member) => (
              <li key={member.id}>
                <Avatar author={member} />
                {member.displayName}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
