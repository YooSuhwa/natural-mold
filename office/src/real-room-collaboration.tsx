import {
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useLocale, useTranslations } from "use-intl";
import { OfficeIcon } from "./office-icon";
import type { OfficeEmployee } from "@moldy/room-client/office-room";
import type {
  OfficeRoomCollaboration,
  OfficeRoomObject,
  OfficeHandoff,
  OfficePlanStep,
} from "./room-collaboration";
import "./real-room-collaboration.css";

type Material = OfficeHandoff["materials"][number];
interface CollaborationProps {
  collaboration: OfficeRoomCollaboration;
  employees: readonly OfficeEmployee[];
  verified: boolean;
  selected: OfficeRoomObject | null;
  onSelect: (item: OfficeRoomObject, opener: HTMLButtonElement) => void;
  onClose: () => void;
  onOpen: (item: OfficeRoomObject, material?: Material) => void;
  onLoadMore: () => void;
  onDecideApproval?: (id: string) => void;
  onBoardFocus?: () => void;
  directoryVisible?: boolean;
  opening: boolean;
  openError: boolean;
}

interface DisplayRow {
  item: OfficeRoomObject;
  title: string;
  note?: string;
  openLabel: string;
  canOpen: boolean;
  materials?: Material[];
}
interface RequestGroup {
  exchanges: DisplayRow[];
  steps: OfficePlanStep[];
  results: DisplayRow[];
}

const queueSlots = 6;

export default function RealRoomCollaboration({
  collaboration,
  employees,
  verified,
  selected,
  onSelect,
  onClose,
  onOpen,
  onLoadMore,
  onDecideApproval,
  onBoardFocus,
  directoryVisible = true,
  opening,
  openError,
}: CollaborationProps) {
  const t = useTranslations("collaboration");
  const locale = useLocale();
  const panelId = useId();
  const [allApprovals, setAllApprovals] = useState(false);
  const [collapseFocused, setCollapseFocused] = useState(false);
  const queue = useRef<HTMLElement>(null);
  const nextFocus = useRef<{ index: number; button: HTMLButtonElement } | null>(
    null,
  );
  const names = new Map(
    employees.map((employee) => [employee.agentId, employee.name]),
  );
  const name = (id?: string) => (id && names.get(id)) || t("unknownPerson");
  const groups = new Map<string, RequestGroup>();
  function group(requestId: string) {
    const current = groups.get(requestId);
    if (current) return current;
    const result: RequestGroup = { exchanges: [], steps: [], results: [] };
    groups.set(requestId, result);
    return result;
  }
  const board = collaboration.board.map((row): DisplayRow => {
    const item: DisplayRow = {
      item: { kind: "board", id: row.id },
      title: t("exchange", {
        sender: name(row.senderId),
        recipient: name(row.recipientId),
      }),
      note: t("states." + row.state),
      canOpen: row.canOpen,
      openLabel: t(row.detailAssignmentId ? "openBoard" : "openThread"),
    };
    group(row.requestId).exchanges.push(item);
    return item;
  });
  for (const step of collaboration.steps ?? [])
    group(step.requestId).steps.push(step);
  const handoffs = collaboration.handoffs.map(
    (row): DisplayRow => ({
      item: { kind: "handoff", id: row.id },
      title: t("exchange", {
        sender: name(row.fromId),
        recipient: name(row.toId),
      }),
      note: [
        t("purposes." + row.purpose),
        t("version", { version: row.resultVersion }),
      ].join(" · "),
      canOpen: row.canOpen,
      materials: row.materials,
      openLabel: t("openHandoff"),
    }),
  );
  const publicationDate = useMemo(
    () =>
      new Intl.DateTimeFormat(locale, {
        dateStyle: "medium",
        timeStyle: "medium",
      }),
    [locale],
  );
  const duplicateFiles = new Map<string, number>();
  const publications = collaboration.publications.map((row): DisplayRow => {
    const parts: string[] = [];
    if (row.kind === "result" && row.canOpen) {
      if (row.resultAuthorName) parts.push(row.resultAuthorName);
      if (row.resultOutput) parts.push(t("outputs." + row.resultOutput));
    }
    const version = row.kind === "file" ? row.version : row.resultVersion;
    if (version !== undefined) parts.push(t("version", { version }));
    if (row.kind === "file") {
      if (row.byteSize !== undefined)
        parts.push(t("bytes", { bytes: row.byteSize }));
      if (row.createdAt)
        parts.push(publicationDate.format(new Date(row.createdAt)));
    } else if (row.canOpen && row.createdAt) {
      parts.push(
        t("publishedAt", {
          date: publicationDate.format(new Date(row.createdAt)),
        }),
      );
    }
    const item: DisplayRow = {
      item: { kind: "published", id: row.id },
      title: row.name || t(row.requestId ? "finalResult" : row.kind),
      note: parts.join(" · "),
      canOpen: row.canOpen,
      openLabel: t(row.kind === "file" ? "openFile" : "openResult"),
    };
    if (row.kind === "file") {
      const label = JSON.stringify([item.title, item.note]);
      duplicateFiles.set(label, (duplicateFiles.get(label) ?? 0) + 1);
    }
    if (row.requestId) group(row.requestId).results.push(item);
    return item;
  });
  for (const [index, item] of publications.entries()) {
    const file = collaboration.publications[index];
    if (!file.fileVersionId) continue;
    const label = JSON.stringify([item.title, item.note]);
    if ((duplicateFiles.get(label) ?? 0) > 1) {
      item.note = [item.note, t("fileId", { id: file.fileVersionId })].join(
        " · ",
      );
    }
  }
  const boardVisible =
    board.length > 0 ||
    collaboration.publications.some((row) => Boolean(row.requestId));
  const { items, total, complete } = collaboration.approvals;
  const approvals = (complete ? items : []).map(
    (row): DisplayRow => ({
      item: { kind: "approval", id: row.id },
      title: row.label || t("approvalItem"),
      note: row.agentId ? names.get(row.agentId) : undefined,
      openLabel: t("openApproval"),
      canOpen: row.canOpen,
    }),
  );
  const overflow = Math.max(0, total - queueSlots);
  const morePages = complete && total > items.length;
  const selectedOverflow =
    selected?.kind === "approval" &&
    items.findIndex((item) => item.id === selected.id) >= queueSlots;
  useEffect(() => {
    if (selectedOverflow) setAllApprovals(true);
  }, [selectedOverflow]);
  useLayoutEffect(() => {
    const pending = nextFocus.current;
    if (!pending) return;
    if (
      !complete ||
      !verified ||
      !allApprovals ||
      document.activeElement !== pending.button
    ) {
      nextFocus.current = null;
      return;
    }
    const button = queue.current?.querySelectorAll<HTMLButtonElement>(
      '[data-office-collaboration-kind="approval"]',
    )[pending.index];
    if (button) {
      nextFocus.current = null;
      button.focus();
    }
  }, [allApprovals, items.length, complete, verified]);
  const current =
    selected &&
    [...board, ...handoffs, ...publications, ...approvals].find(
      (row) => row.item.id === selected.id && row.item.kind === selected.kind,
    );
  function rows(list: DisplayRow[], boardResults = false) {
    return (
      <ul className="office-collaboration-rows">
        {list.map((row) => {
          const expanded =
            current?.item.id === row.item.id &&
            current.item.kind === row.item.kind;
          return (
            <li key={row.item.id}>
              <button
                type="button"
                data-office-collaboration-kind={
                  boardResults ? undefined : row.item.kind
                }
                data-office-collaboration-id={
                  boardResults ? undefined : row.item.id
                }
                data-office-board-result-id={
                  boardResults ? row.item.id : undefined
                }
                aria-expanded={expanded}
                aria-controls={expanded ? panelId : undefined}
                onClick={(event) => onSelect(row.item, event.currentTarget)}
              >
                <span>{row.title}</span>
                {row.note && <small>{row.note}</small>}
              </button>
            </li>
          );
        })}
      </ul>
    );
  }
  return (
    <div className="real-room-collaboration">
      {current && (
        <section
          id={panelId}
          aria-labelledby={panelId + "-heading"}
          aria-describedby={current.note ? panelId + "-note" : undefined}
          className="office-collaboration-panel office-paper"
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
          <div className="office-collaboration-heading office-paper-heading">
            <span className="office-collaboration-icon"><OfficeIcon name={current.item.kind === "approval" ? "stamp" : "chat"} /></span>
            <h2
              id={panelId + "-heading"}
              aria-describedby={current.note ? panelId + "-note" : undefined}
              data-office-collaboration-heading
              tabIndex={-1}
            >
              {current.title}
            </h2>
            <button type="button" className="office-paper-close" onClick={onClose} aria-label={t("close")}>
              <OfficeIcon name="close" />
            </button>
          </div>
          {current.note && <p className="office-collaboration-note" id={panelId + "-note"}>{current.note}</p>}
          {current.canOpen && (
            <div className="office-collaboration-actions">
              {current.item.kind === "approval" && onDecideApproval && (
                <button type="button" disabled={!verified} onClick={() => onDecideApproval(current.item.id)}>
                  {t("decideApproval")}
                </button>
              )}
              <button
                type="button"
                data-office-collaboration-open
                disabled={!verified || opening}
                onClick={() => onOpen(current.item)}
              >
                {current.openLabel}
              </button>
              {current.materials?.map((material, index) => (
                <button
                  type="button"
                  key={material.resultId + ":" + material.version}
                  disabled={!verified || opening}
                  data-office-material-id={material.resultId}
                  data-office-material-version={material.version}
                  onClick={() => onOpen(current.item, material)}
                >
                  {t("openMaterial", {
                    number: index + 1,
                    version: material.version,
                  })}
                </button>
              ))}
            </div>
          )}
          {opening && <div role="status">{t("loading")}</div>}
          {openError && <div role="alert">{t("unavailable")}</div>}
        </section>
      )}
      {groups.size > 0 && (
        <section
          className="office-collaboration-group"
          hidden={!directoryVisible}
          aria-label={boardVisible ? t("board") : t("plan")}
        >
          <div className="office-collaboration-heading">
            <h2>{boardVisible ? t("board") : t("plan")}</h2>
            {onBoardFocus && boardVisible && (
              <button type="button" onClick={onBoardFocus}>
                {t("focusBoard")}
              </button>
            )}
          </div>
          {Array.from(groups, ([requestId, request], index) => (
            <div
              key={requestId}
              className="office-collaboration-request"
              data-office-request-id={requestId}
            >
              <h3>{t("request", { number: index + 1 })}</h3>
              {request.exchanges.length > 0 && rows(request.exchanges)}
              {request.steps.length > 0 && (
                <ul
                  className="office-collaboration-steps"
                  aria-label={t("plan")}
                >
                  {request.steps.map((step) => (
                    <li key={step.id} data-office-plan-step-id={step.id}>
                      {step.agentId && <span>{name(step.agentId)}</span>}
                      <span>{t("purposes." + step.purpose)}</span>
                      <span>{t("outputs." + step.output)}</span>
                      <span>{t("stepStates." + step.state)}</span>
                    </li>
                  ))}
                </ul>
              )}
              {request.results.length > 0 && rows(request.results, true)}
            </div>
          ))}
        </section>
      )}
      {handoffs.length > 0 && (
        <section
          className="office-collaboration-group"
          hidden={!directoryVisible}
          aria-label={t("handoff")}
        >
          <h2>{t("handoff")}</h2>
          {rows(handoffs)}
        </section>
      )}
      {publications.length > 0 && (
        <section
          className="office-collaboration-group"
          hidden={!directoryVisible}
          aria-label={t("published")}
        >
          <h2>{t("published")}</h2>
          {rows(publications)}
        </section>
      )}
      <section
        className="office-collaboration-group"
        hidden={!directoryVisible}
        aria-label={t("approval")}
        ref={queue}
        data-office-approval-total={complete ? total : undefined}
        data-office-approval-overflow={complete ? overflow : undefined}
      >
        <div className="office-collaboration-heading">
          <h2>{t("approval")}</h2>
          {complete && <span>{t("approvalCount", { count: total })}</span>}
        </div>
        {total === 0 && complete && <div>{t("approvalEmpty")}</div>}
        {!complete && <div role="status">{t("approvalChecking")}</div>}
        {complete &&
          approvals.length > 0 &&
          rows(allApprovals ? approvals : approvals.slice(0, queueSlots))}
        {complete && overflow > 0 && (
          <div className="office-collaboration-more">
            {(!selectedOverflow || morePages) &&
              (!allApprovals || morePages || !collapseFocused) && (
                <button
                  type="button"
                  data-office-collaboration-more={
                    !allApprovals || morePages ? "" : undefined
                  }
                  disabled={!verified && morePages}
                  aria-expanded={allApprovals}
                  onClick={(event) => {
                    if (allApprovals && !morePages) {
                      nextFocus.current = null;
                      setAllApprovals(false);
                      return;
                    }
                    if (!event.detail) {
                      nextFocus.current = {
                        index: allApprovals
                          ? items.length
                          : Math.min(queueSlots, items.length),
                        button: event.currentTarget,
                      };
                    }
                    setAllApprovals(true);
                    if (morePages && verified) onLoadMore();
                  }}
                >
                  {!allApprovals
                    ? t("more", { count: overflow })
                    : t(morePages ? "loadMore" : "collapse")}
                </button>
              )}
            {allApprovals &&
              (morePages || collapseFocused) &&
              !selectedOverflow && (
                <button
                  type="button"
                  aria-expanded
                  onFocus={() => setCollapseFocused(true)}
                  onBlur={() => setCollapseFocused(false)}
                  onClick={() => {
                    nextFocus.current = null;
                    setCollapseFocused(false);
                    setAllApprovals(false);
                    requestAnimationFrame(() => {
                      if (document.activeElement === document.body)
                        queue.current
                          ?.querySelector<HTMLButtonElement>(
                            "[data-office-collaboration-more]",
                          )
                          ?.focus();
                    });
                  }}
                >
                  {t("collapse")}
                </button>
              )}
          </div>
        )}
      </section>
    </div>
  );
}
