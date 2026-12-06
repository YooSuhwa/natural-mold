import { useEffect, useState } from "react";
import { useTranslations } from "use-intl";
import { apiFetch } from "@moldy/room-client/api-client";

interface RoomPage {
  items: { id: string; name: string | null }[];
  has_more: boolean;
}

export function StudioRoomPicker({ linked }: { linked: boolean }) {
  const t = useTranslations("studioRoster");
  const [open, setOpen] = useState(false);
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<RoomPage | null>(null);
  const [id, setId] = useState("");
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!open) return;
    let current: AbortController;
    const load = () => {
      current?.abort();
      current = new AbortController();
      const { signal } = current;
      setPage(null);
      setId("");
      setFailed(false);
      void apiFetch<RoomPage>(`/api/rooms?limit=20&offset=${offset}`, {
        signal,
        cache: "no-store",
      })
        .then((rooms) => {
          if (signal.aborted) return;
          setPage(rooms);
          setId(rooms.items[0]?.id ?? "");
        })
        .catch(() => {
          if (!signal.aborted) setFailed(true);
        });
    };
    load();
    window.addEventListener("focus", load);
    return () => {
      current?.abort();
      window.removeEventListener("focus", load);
    };
  }, [open, offset, retry]);
  function navigate(id: string | null) {
    const url = new URL(window.location.href);
    if (id) url.searchParams.set("studioRoom", id);
    else url.searchParams.delete("studioRoom");
    window.location.assign(url);
  }
  return (
    <div className="traffic-panel">
      <button aria-expanded={open} onClick={() => setOpen(!open)}>
        {t("chooseRoom")}
      </button>
      {linked && (
        <button onClick={() => navigate(null)}>{t("disconnect")}</button>
      )}
      {open && (
        <div>
          {failed ? (
            <>
              <span role="status">{t("listFailed")}</span>
              <button onClick={() => setRetry(retry + 1)}>{t("retry")}</button>
            </>
          ) : !page ? (
            <span role="status">{t("loading")}</span>
          ) : (
            <>
              {page.items.length > 0 ? (
                <>
                  <label>
                    {t("room")}{" "}
                    <select
                      value={id}
                      onChange={(e) => setId(e.currentTarget.value)}
                    >
                      {page.items.map((room) => (
                        <option key={room.id} value={room.id}>
                          {room.name || t("unnamedRoom")}
                        </option>
                      ))}
                    </select>
                  </label>
                  <button disabled={!id} onClick={() => navigate(id)}>
                    {t("connect")}
                  </button>
                </>
              ) : (
                <span role="status">{t("noRooms")}</span>
              )}
              {offset > 0 && (
                <button onClick={() => setOffset(offset - 20)}>
                  {t("previous")}
                </button>
              )}
              {page.has_more && (
                <button onClick={() => setOffset(offset + 20)}>
                  {t("next")}
                </button>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
