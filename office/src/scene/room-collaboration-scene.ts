import type {
  OfficeBoardExchange,
  OfficeHandoff,
  OfficeRoomCollaboration,
  OfficeRoomObject,
} from "../room-collaboration";
import { findRoomObject } from "../room-collaboration";
import type { createEmployee } from "../characters/moldy/model";
import type { ModelKit } from "./model";
import type { createRoom } from "./room";
import type { OfficeTraffic } from "./traffic";
import { createPeerMeeting } from "./peer-meeting";
import { createLiveHandoff } from "./live-handoff";
import { createReviewStations } from "./room-review-stations";
import { ReviewTraffic } from "./review-traffic";
import {
  canJoinWork,
  RoomAnimationCues,
  type SceneAssignment,
} from "./room-activity-eligibility";

export function pickRoomObject(
  data: OfficeRoomCollaboration | undefined,
  target: OfficeRoomObject,
): boolean {
  return Boolean(
    data &&
    (target.kind !== "approval" || data.approvals.complete) &&
    findRoomObject(data, target),
  );
}

export function createRoomCollaborationScene(
  kit: ModelKit,
  room: ReturnType<typeof createRoom>,
  traffic: OfficeTraffic,
  actorAt: (slot: number) => ReturnType<typeof createEmployee> | null,
  workAt: (
    slot: number,
  ) => "running" | "queued" | "waiting" | "unknown" | "idle" | null,
  assignmentsAt: (slot: number) => readonly SceneAssignment[] | undefined,
  hasIdleActivity: (slot: number) => boolean,
  releaseLeisure: (slot: number) => void,
) {
  const stations = createReviewStations(kit, room, traffic.floor);
  const line = new ReviewTraffic(traffic, room.approvals.point("paper"));
  let ready = false;
  const waiting = new Set<string>();
  const history = new RoomAnimationCues();
  const waiter = (id: string, slot: number) =>
    waiting.has(id) && workAt(slot) === "waiting";
  function available(
    slot: number,
    origin: OfficeBoardExchange | OfficeHandoff,
  ) {
    return (
      ready &&
      canJoinWork(workAt(slot), assignmentsAt(slot), origin) &&
      !waiter(traffic.members[slot].id, slot) &&
      !line.owns(slot)
    );
  }
  const meeting = createPeerMeeting(
    kit,
    room,
    traffic,
    actorAt,
    (slot, row): boolean => available(slot, row) && !handoff.owns(slot) && !hasIdleActivity(slot),
  );
  const handoff = createLiveHandoff(
    room,
    traffic,
    actorAt,
    (slot, row): boolean => available(slot, row) && !meeting.owns(slot) && !hasIdleActivity(slot),
    stations,
  );
  return {
    sync(data: OfficeRoomCollaboration | undefined, synchronized: boolean) {
      ready = Boolean(synchronized && data);
      const approvals =
        ready && data?.approvals.complete ? data.approvals.items : [];
      waiting.clear();
      for (const item of approvals.slice(0, traffic.floor.approval.length)) {
        if (item.agentId) waiting.add(item.agentId);
      }
      // Reconnecting restores current objects, including existing conversations and envelopes.
      // Only a subsequent confirmed change starts a new movement.
      const cues = history.consume(data, ready);
      stations.sync(data);
      line.update(approvals, waiter);
      for (const cue of cues) {
        if (cue.kind === "handoff") continue;
        const row = data?.board.find((entry) => entry.id === cue.id);
        if (!row) continue;
        const slots = [cue.senderId, cue.recipientId].map((id) =>
          traffic.members.findIndex((member) => member.active && member.id === id),
        );
        if (slots.every((slot) => slot >= 0 && available(slot, row) && !handoff.owns(slot)))
          slots.forEach(releaseLeisure);
      }
      meeting.sync(data?.board ?? [], cues, ready);
      handoff.sync(data && { ...data, cues }, ready);
    },
    tick(dt: number) {
      line.tick();
      meeting.tick(dt);
      handoff.tick(dt);
    },
    owns(slot: number) {
      return line.owns(slot) || meeting.owns(slot) || handoff.owns(slot);
    },
    blocksLeisure: (slot: number) => meeting.reservesTime(slot),
    meetingState: () => meeting.state(),
    setSelected: (target: OfficeRoomObject | null) =>
      stations.setSelected(target),
    dispose() {
      line.clear();
      handoff.dispose();
      meeting.dispose();
      stations.dispose();
    },
  };
}
