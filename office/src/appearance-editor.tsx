import {
  lazy,
  Suspense,
  useEffect,
  useEffectEvent,
  useId,
  useRef,
  useState,
} from "react";
import { useTranslations } from "use-intl";
import { ApiError } from "@moldy/room-client/api-client";
import {
  appearanceOptions,
  defaultAppearance,
  expressions,
  randomAppearance,
  readAppearance,
  saveAppearance,
  selectableOptions,
  tints,
  type Appearance,
  type AppearanceRecord,
  type Expression,
} from "@moldy/room-client/appearance";
const AppearancePreview = lazy(() => import("./appearance-preview"));
import { mannerFor, manners, saveManner } from "./manner";
import { syncAvatar } from "./avatar-sync";
import "./appearance-editor.css";

interface EditorProps {
  roomId: string;
  agentId: string;
  name: string;
  initial: AppearanceRecord;
  verified?: boolean;
  showPreview?: boolean;
  sidePanel?: boolean;
  onSaved: (record: AppearanceRecord) => void;
  onStored?: (record: AppearanceRecord) => void;
  onAvatarSynced?: () => void;
  onDenied: () => void;
  onClose: () => void;
}

type Choice = keyof typeof appearanceOptions;
const choices: Choice[] = ["shape", "top", "head", "face", "neck", "hand"];
type Phase = "ready" | "saving" | "capturing" | "uploading" | "checking" | "uncertain";
type Message = "notStored" | "invalid" | null;

function sameAppearance(a: Appearance | null, b: Appearance | null) {
  if (!a || !b) return a === b;
  return (
    a.tint.toLowerCase() === b.tint.toLowerCase() &&
    choices.every((choice) => a[choice] === b[choice])
  );
}

function denied(error: unknown) {
  return error instanceof ApiError && [401, 403, 404].includes(error.status);
}

function EditSession({
  roomId,
  agentId,
  name,
  initial,
  verified = true,
  showPreview = true,
  sidePanel = false,
  onClose,
  onSaved,
  onStored,
  onAvatarSynced,
  onDenied,
}: EditorProps) {
  const t = useTranslations("appearanceEditor");
  const title = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const session = useRef<AbortController | null>(null);
  const [base, setBase] = useState(initial);
  const [draft, setDraft] = useState<Appearance | null>(initial.appearance);
  const [expression, setExpression] = useState<Expression>("neutral");
  const [latest, setLatest] = useState<AppearanceRecord | null>(null);
  const [phase, setPhase] = useState<Phase>("ready");
  const [message, setMessage] = useState<Message>(null);
  const [readFailed, setReadFailed] = useState(false);
  const [syncPending, setSyncPending] = useState(false);
  const writing = useRef(false);
  const responseLost = useRef(false);
  const readSequence = useRef(0);
  const look = draft ?? defaultAppearance(agentId);
  const [original, setOriginal] = useState(() => mannerFor(agentId));
  const [manner, setManner] = useState(original);
  const changedAppearance = !sameAppearance(draft, base.appearance);
  const dirty = changedAppearance || manner !== original;

  function finish(record: AppearanceRecord) {
    if (manner !== original) saveManner(agentId, manner);
    onSaved(record);
  }

  async function store(record: AppearanceRecord, signal: AbortSignal) {
    setBase(record);
    setDraft(record.appearance);
    onStored?.(record);
    const result = await syncAvatar(roomId, record, signal, setPhase);
    if (signal.aborted) return;
    if (result.status === "denied") {
      if (manner !== original) saveManner(agentId, manner);
      return revoke();
    }
    if (result.status === "synced") onAvatarSynced?.();
    if (result.status === "synced" || result.status === "kept") return finish(result.record);
    if (manner !== original) {
      saveManner(agentId, manner);
      setOriginal(manner);
    }
    setSyncPending(true);
    setPhase("ready");
  }

  function revoke() {
    session.current?.abort();
    onDenied();
  }

  function observe(record: AppearanceRecord) {
    if (!record.can_edit) return revoke();
    if (record.version <= base.version) return;
    setLatest(record);
    setMessage(null);
  }

  const refresh = useEffectEvent(async () => {
    const signal = session.current?.signal;
    if (!signal || signal.aborted || writing.current || document.hidden) return;
    const sequence = ++readSequence.current;
    try {
      const record = await readAppearance(roomId, agentId, signal);
      if (signal.aborted || sequence !== readSequence.current) return;
      setReadFailed(false);
      observe(record);
    } catch (error) {
      if (signal.aborted || sequence !== readSequence.current) return;
      if (denied(error)) revoke();
      else setReadFailed(true);
    }
  });

  useEffect(() => {
    const controller = new AbortController();
    session.current = controller;
    const node = dialog.current!;
    const opener = document.activeElement;
    if (sidePanel) node.show();
    else node.showModal();
    const check = () => void refresh();
    check();
    window.addEventListener("focus", check);
    window.addEventListener("online", check);
    document.addEventListener("visibilitychange", check);
    const timer = window.setInterval(check, 5000);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      window.removeEventListener("focus", check);
      window.removeEventListener("online", check);
      document.removeEventListener("visibilitychange", check);
      node.close();
      if (opener instanceof HTMLElement && opener.isConnected)
        opener.focus({ preventScroll: true });
    };
  }, [sidePanel]);

  useEffect(() => {
    if (!initial.can_edit) revoke();
  }, [initial.can_edit]);

  async function checkWrite() {
    const signal = session.current?.signal;
    if (!signal || signal.aborted) return;
    writing.current = true;
    ++readSequence.current;
    setPhase("checking");
    try {
      const record = await readAppearance(roomId, agentId, signal);
      if (signal.aborted) return;
      if (!record.can_edit) return revoke();
      setReadFailed(false);
      if (
        responseLost.current &&
        record.version > base.version &&
        sameAppearance(record.appearance, draft)
      ) {
        await store(record, signal);
        return;
      }
      if (record.version > base.version) observe(record);
      else setMessage("notStored");
      setPhase("ready");
    } catch (error) {
      if (signal.aborted) return;
      if (denied(error)) revoke();
      else setPhase("uncertain");
    } finally {
      writing.current = false;
    }
  }

  async function save() {
    const signal = session.current?.signal;
    if (
      !signal ||
      signal.aborted ||
      writing.current ||
      latest ||
      !verified ||
      phase !== "ready" ||
      !dirty
    )
      return;
    if (!changedAppearance) {
      finish(base);
      return;
    }
    writing.current = true;
    ++readSequence.current;
    setPhase("saving");
    setMessage(null);
    setSyncPending(false);
    try {
      const record = await saveAppearance(
        roomId,
        agentId,
        base.version,
        draft,
        signal,
      );
      if (!signal.aborted) {
        if (!record.can_edit) revoke();
        else await store(record, signal);
      }
    } catch (error) {
      if (signal.aborted) return;
      if (denied(error)) return revoke();
      if (error instanceof ApiError && [400, 422].includes(error.status)) {
        setMessage("invalid");
        setPhase("ready");
      } else {
        responseLost.current = !(
          error instanceof ApiError && error.status === 409
        );
        await checkWrite();
      }
    } finally {
      writing.current = false;
    }
  }

  function edit(next: Appearance | null) {
    setMessage(null);
    setSyncPending(false);
    setDraft(next);
  }

  function resolve(useLatest: boolean) {
    if (!latest) return;
    ++readSequence.current;
    setBase(latest);
    if (useLatest) setDraft(latest.appearance);
    setLatest(null);
    setPhase("ready");
    setMessage(null);
  }

  const pending = phase !== "ready" && phase !== "uncertain";
  const locked = pending || phase === "uncertain";
  return (
    <dialog
      ref={dialog}
      className={sidePanel ? "appearance-dialog appearance-side office-side-panel office-paper" : "appearance-dialog"}
      data-office-panel={sidePanel ? "wardrobe" : undefined}
      aria-labelledby={title}
      onKeyDown={(event) => {
        if (sidePanel && event.key === "Escape" && !event.defaultPrevented) {
          event.preventDefault();
          if (!pending) onClose();
        }
      }}
      onCancel={(event) => {
        event.preventDefault();
        if (!pending) onClose();
      }}
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <div className="appearance-heading">
          <h2 id={title} tabIndex={-1} autoFocus>
            {t("title", { name })}
          </h2>
          <button
            type="button"
            className="appearance-x"
            aria-label={t("close")}
            disabled={pending}
            onClick={onClose}
          >
            ×
          </button>
        </div>
        <div
          className={
            showPreview
              ? "appearance-scroll"
              : "appearance-scroll appearance-text"
          }
        >
          {showPreview && (
            <div className="appearance-stage">
              <Suspense>
                <AppearancePreview
                  agentId={agentId}
                  appearance={look}
                  expression={expression}
                  label={t("preview", { name })}
                  errorLabel={t("noPreview")}
                />
              </Suspense>
              <label className="appearance-choice">
                {t("expression")}
                <select
                  aria-label={t("expression")}
                  value={expression}
                  onChange={(event) =>
                    setExpression(event.target.value as Expression)
                  }
                >
                  {expressions.map((id) => (
                    <option key={id} value={id}>
                      {t("options." + id)}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          )}
          <fieldset className="appearance-fields" disabled={locked}>
            <legend className="appearance-visually-hidden">
              {t("wardrobe")}
            </legend>
            <div
              className="appearance-tints"
              role="group"
              aria-label={t("presets")}
            >
              <div className="appearance-color-head">
                <label>
                  {t("tint")}
                  <input
                    type="color"
                    aria-label={t("tint")}
                    value={look.tint}
                    onChange={(event) =>
                      edit({ ...look, tint: event.target.value })
                    }
                  />
                </label>
                <span>{look.tint.toUpperCase()}</span>
              </div>
              <div className="appearance-samples">
                {tints.map((color) => (
                  <button
                    type="button"
                    key={color}
                    aria-label={t("chooseTint", { color })}
                    aria-pressed={
                      look.tint.toLowerCase() === color.toLowerCase()
                    }
                    style={{ backgroundColor: color }}
                    onClick={() => edit({ ...look, tint: color })}
                  />
                ))}
              </div>
            </div>
            <div className="appearance-slots">
              {choices.map((key) => (
                <label key={key} className="appearance-choice">
                  {t("fields." + key)}
                  <select
                    aria-label={t("fields." + key)}
                    value={look[key]}
                    onChange={(event) =>
                      edit({ ...look, [key]: event.target.value })
                    }
                  >
                    {selectableOptions(key, look[key], look).map((option) => (
                      <option key={option} value={option}>
                        {t("items." + key + "." + option)}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            </div>
            <label className="appearance-choice">
              {t("manner.label")}
              <select value={manner} onChange={(event) => {
                const next = manners.find((item) => item === event.target.value);
                if (next) setManner(next);
              }}>
                {manners.map((option) => (
                  <option key={option} value={option}>{t("manner." + option)}</option>
                ))}
              </select>
            </label>
            <div className="appearance-variations">
              <button type="button" onClick={() => edit(randomAppearance())}>
                {t("random")}
              </button>
              <button
                type="button"
                disabled={!verified}
                onClick={() => edit(null)}
              >
                {t("reset")}
              </button>
            </div>
          </fieldset>
        </div>
        <div className="appearance-footer">
          {latest && phase === "ready" && (
            <div className="appearance-notice" role="alert">
              <p>{t("conflict")}</p>
              <button type="button" onClick={() => resolve(true)}>
                {t("useLatest")}
              </button>
              <button type="button" onClick={() => resolve(false)}>
                {t("keepDraft")}
              </button>
            </div>
          )}
          {phase === "uncertain" && (
            <div className="appearance-notice" role="alert">
              <p>{t("uncertain")}</p>
              <button type="button" onClick={() => void checkWrite()}>
                {t("verify")}
              </button>
            </div>
          )}
          {message && (
            <p role="status" className="appearance-feedback">
              {t(message)}
            </p>
          )}
          {syncPending && !message && phase === "ready" && (
            <p role="status" className="appearance-feedback">
              {t("syncPending")}
            </p>
          )}
          {(!verified || readFailed) &&
            !message &&
            !latest &&
            phase === "ready" && (
              <p role="status" className="appearance-feedback">
                {t("readFailed")}
              </p>
            )}
          <div className="appearance-actions">
            <p>{t("scope")}</p>
            <div>
              <button type="button" disabled={pending} onClick={onClose}>
                {t("cancel")}
              </button>
              <button
                type="submit"
                className="appearance-save"
                disabled={locked || !dirty || !verified || Boolean(latest)}
              >
                {t(pending ? phase : "save")}
              </button>
            </div>
          </div>
        </div>
      </form>
    </dialog>
  );
}
export default function AppearanceEditor(props: EditorProps) {
  return <EditSession key={props.roomId + "/" + props.agentId} {...props} />;
}
