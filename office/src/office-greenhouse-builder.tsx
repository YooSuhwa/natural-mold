import { useEffect, useId, useRef, useState } from "react";
import { useTranslations } from "use-intl";
import { ApiError } from "@moldy/room-client/api-client";
import {
  createOfficeAgent,
  inviteOfficeAgent,
  readOfficeCreationModels,
  type OfficeCreationModel,
} from "@moldy/room-client/office-staff";
import type { StaffArrival } from "./office-staff-entry";

export default function OfficeGreenhouseBuilder({ roomId, canCreate, close, onJoined, onCreationDenied }: {
  roomId: string;
  canCreate: boolean;
  close(): void;
  onJoined(arrival: StaffArrival | null): void;
  onCreationDenied(): void;
}) {
  const t = useTranslations("realRoom");
  const heading = useId();
  const writing = useRef<AbortController | null>(null);
  const [models, setModels] = useState<OfficeCreationModel[]>();
  const [loadFailed, setLoadFailed] = useState(false);
  const [load, retryLoad] = useState(0);
  const [model, setModel] = useState("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [instructions, setInstructions] = useState("");
  const [created, setCreated] = useState<string>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<"create" | "join">();
  const selectedModel = model || models?.find((item) => item.is_default)?.id || models?.[0]?.id || "";

  useEffect(() => {
    const request = new AbortController();
    void readOfficeCreationModels(request.signal).then((items) => {
      if (!request.signal.aborted) setModels(items);
    }).catch(() => { if (!request.signal.aborted) setLoadFailed(true); });
    return () => request.abort();
  }, [load]);
  useEffect(() => () => writing.current?.abort(), []);

  const ready = !!(created || (canCreate && name.trim() && instructions.trim() && selectedModel));
  async function submit() {
    if (!ready || writing.current) return;
    const request = new AbortController();
    writing.current = request;
    setSaving(true);
    setError(undefined);
    let agentId = created;
    try {
      agentId ??= await createOfficeAgent({
        name: name.trim(),
        description: description.trim(),
        system_prompt: instructions.trim(),
        model_id: selectedModel,
      }, request.signal);
      if (request.signal.aborted) return;
      setCreated(agentId);
      const result = await inviteOfficeAgent(roomId, agentId, request.signal);
      if (!request.signal.aborted) {
        onJoined(result.added ? { id: result.member.agent_id, kind: "greenhouse" } : null);
      }
    } catch (failure) {
      if (!request.signal.aborted) {
        if (!agentId && failure instanceof ApiError && failure.status === 403) onCreationDenied();
        setError(agentId ? "join" : "create");
      }
    } finally {
      if (writing.current === request) writing.current = null;
      if (!request.signal.aborted) setSaving(false);
    }
  }

  return <section className="office-side-panel office-paper" data-office-panel="greenhouse-builder" aria-labelledby={heading}
    onKeyDown={(event) => {
      if (event.key === "Escape" && !saving) { event.preventDefault(); close(); }
    }}>
    <header className="office-paper-heading">
      <h2 id={heading}>{t("greenhouseBuilder")}</h2>
      <button type="button" disabled={saving} aria-label={t("creationClose")} onClick={close}>×</button>
    </header>
    <form className="office-greenhouse-form" onSubmit={(event) => { event.preventDefault(); void submit(); }}>
      <div className="office-paper-body">
        <fieldset disabled={saving || !!created || !canCreate}>
          <label>{t("creationName")}<input required autoFocus maxLength={100} value={name} onChange={(event) => setName(event.target.value)} /></label>
          <label>{t("creationDescription")}<input maxLength={500} value={description} onChange={(event) => setDescription(event.target.value)} /></label>
          <label>{t("creationInstructions")}<textarea required rows={4} value={instructions} onChange={(event) => setInstructions(event.target.value)} /></label>
          {!!models?.length && <label>{t("creationModel")}
            <select value={selectedModel} onChange={(event) => setModel(event.target.value)}>
              {models.map((item) => <option key={item.id} value={item.id}>{item.display_name}</option>)}
            </select>
          </label>}
        </fieldset>
        {!models && !loadFailed && <p role="status">{t("creationLoading")}</p>}
        {models?.length === 0 && <p role="status">{t("creationNoModels")}</p>}
        {loadFailed && <p role="alert">{t("creationModelsFailed")} <button type="button" onClick={() => { setLoadFailed(false); retryLoad(load + 1); }}>{t("creationRetry")}</button></p>}
        {!created && !canCreate
          ? <p role="alert">{t("creationAccessLost")}</p>
          : error && <p role="alert">{t(error === "join" ? "creationJoinFailed" : "creationFailed")}</p>}
      </div>
      <footer className="office-paper-actions">
        <button type="button" disabled={saving} onClick={close}>{t("creationClose")}</button>
        <button type="submit" className="office-primary" disabled={!ready || saving}>
          {t(saving ? "creationSaving" : created ? "creationRetryJoin" : "creationSubmit")}
        </button>
      </footer>
    </form>
  </section>;
}
