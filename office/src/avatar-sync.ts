import { ApiError } from "@moldy/room-client/api-client";
import {
  defaultAppearance,
  readAgentImage,
  uploadAgentAvatar,
  type AppearanceRecord,
} from "@moldy/room-client/appearance";

export const AVATAR_CAPTURE_LIMIT_MS = 10_000;

export type AvatarStage = "capturing" | "uploading";
export type AvatarSync =
  | { status: "synced" | "kept"; record: AppearanceRecord }
  | { status: "pending" | "denied" };

async function captureAvatar(record: AppearanceRecord) {
  const { capture, CAPTURE_VERSION } = await import("@moldy/moldy-character");
  const [image] = await capture([
    { id: record.agent_id, appearance: record.appearance ?? defaultAppearance(record.agent_id) },
  ]);
  return { image, captureVersion: CAPTURE_VERSION };
}

function withinLimit<T>(work: Promise<T>) {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("capture timeout")), AVATAR_CAPTURE_LIMIT_MS);
    work.then(resolve, reject).finally(() => clearTimeout(timer));
  });
}

export function keepImageEtag(
  record: AppearanceRecord,
  result: { image_etag: string; previous_image_etag: string },
): AppearanceRecord {
  return record.image_etag === result.previous_image_etag
    ? { ...record, image_etag: result.image_etag }
    : record;
}

async function reflected(record: AppearanceRecord, captureVersion: number, signal: AbortSignal) {
  const image = await readAgentImage(record.agent_id, signal).catch(() => null);
  return (
    !!image &&
    image.image_source === "3d" &&
    image.image_appearance_version === record.version &&
    (image.image_capture_version ?? 0) >= captureVersion
  );
}

export async function syncAvatar(
  roomId: string,
  record: AppearanceRecord,
  signal: AbortSignal,
  onStage: (stage: AvatarStage) => void,
): Promise<AvatarSync> {
  const imageEtag = record.image_etag;
  if (!imageEtag) return { status: "pending" };
  onStage("capturing");
  let captured: Awaited<ReturnType<typeof captureAvatar>>;
  try {
    captured = await withinLimit(captureAvatar(record));
  } catch {
    return { status: "pending" };
  }
  if (signal.aborted) return { status: "pending" };
  onStage("uploading");
  try {
    const result = await uploadAgentAvatar(
      roomId,
      record.agent_id,
      {
        image: captured.image,
        appearanceVersion: record.version,
        captureVersion: captured.captureVersion,
        imageEtag,
      },
      signal,
    );
    return { status: "synced", record: keepImageEtag(record, result) };
  } catch (error) {
    if (error instanceof ApiError && error.code === "GENERATED_IMAGE_KEPT")
      return { status: "kept", record };
    if (!signal.aborted && error instanceof ApiError && [401, 403, 404].includes(error.status))
      return { status: "denied" };
    if (signal.aborted || (error instanceof ApiError && error.status !== 409))
      return { status: "pending" };
    return (await reflected(record, captured.captureVersion, signal))
      ? { status: "synced", record }
      : { status: "pending" };
  }
}
