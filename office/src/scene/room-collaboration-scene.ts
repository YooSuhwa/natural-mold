import type {
  OfficeBoardExchange,
  OfficeHandoff,
  OfficeRoomCollaboration,
  OfficeRoomObject,
} from "../room-collaboration";
import { findRoomObject } from "../room-collaboration";
import { ApprovalArrival, type ApprovalReading } from "../approval-arrival";
import type { createEmployee } from "../characters/moldy/model";
import type { ModelKit } from "./model";
import type { createRoom } from "./room";
import type { OfficeTraffic } from "./traffic";
import { createPeerMeeting } from "./peer-meeting";
import { createLiveHandoff, type CompletedReport } from "./live-handoff";
import { createReviewStations } from "./room-review-stations";
import { ReviewTraffic } from "./review-traffic";
import { approvalPose, type ApprovalPose } from "./approval-pose";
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
  const line = new ReviewTraffic(traffic, room.approvals.point("paper"), true);
  const stages = new ApprovalArrival();
  const poses = traffic.members.map(() => approvalPose(kit, room));
  const stamped = new Set<string>();
  let stampAt = -Infinity;
  let lastApproval: string | undefined;
  let stampCount = 0;
  let stampMark = false;
  let data: OfficeRoomCollaboration | undefined;
  let finishingId: string | undefined;
  let animated = false;
  let ready = false;
  const waiting = new Set<string>();
  const history = new RoomAnimationCues();
  const waiter = (id: string, slot: number) =>
    waiting.has(id) && workAt(slot) === "waiting";
  const raised = (id: string, slot: number) =>
    ready && waiter(id, slot) && Boolean(stages.notice(id));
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
    (row, cue) => {
      const slots = [cue.senderId, cue.recipientId].map((id) =>
        traffic.members.findIndex((member) => member.active && member.id === id),
      );
      if (slots.every((slot) => slot >= 0 && available(slot, row) && !handoff.owns(slot)))
        slots.forEach(releaseLeisure);
    },
  );
  const handoff = createLiveHandoff(
    room,
    traffic,
    actorAt,
    (slot, row): boolean => available(slot, row) && !meeting.owns(slot) && !hasIdleActivity(slot),
    stations,
  );
  return {
    sync(
      projection: OfficeRoomCollaboration | undefined,
      synchronized: boolean,
      replacingRoster: boolean,
      reduced: boolean,
      reading?: ApprovalReading,
      approvedIds?: readonly string[],
      reports?: readonly CompletedReport[],
    ) {
      data = synchronized ? projection : undefined;
      ready = Boolean(data);
      animated = ready && !reduced;
      const now = performance.now();
      if (!synchronized) {
        stages.clear();
        stampAt = -Infinity;
        lastApproval = undefined;
      }
      const approvals =
        ready && data?.approvals.complete ? data.approvals : undefined;
      waiting.clear();
      for (const item of approvals?.items ?? []) {
        if (item.agentId) waiting.add(item.agentId);
      }
      for (const id of synchronized ? approvedIds ?? [] : []) {
        if (stamped.has(id)) continue;
        stamped.add(id);
        stampAt = now;
        lastApproval = id;
        stampCount++;
      }
      stages.sync(approvals, reading, now);
      stages.tick(now);
      const cues = history.consume(data, animated);
      finishingId = animated ? handoff.finishing(data, reports) : undefined;
      stations.sync(data, stages.queue, finishingId);
      line.update(animated ? stages.queue.items : [], waiter);
      // A server re-read deliberately has no projection and therefore cannot be animated.
      meeting.sync(data?.board ?? [], cues, animated, replacingRoster && !reduced);
      if (animated && data) {
        for (const cue of cues) {
          if (cue.kind !== "handoff") continue;
          const row = data.handoffs.find((item) => item.id === cue.id);
          if (!row?.canOpen || row.fromId !== cue.fromId || row.toId !== cue.toId ||
            !["queued", "running", "waiting"].includes(row.status)) continue;
          const slots = [row.fromId, row.toId].map((id) =>
            traffic.members.findIndex((member) => member.active && member.id === id));
          if (slots.every((slot) => slot >= 0 && available(slot, row) && !meeting.owns(slot)))
            slots.forEach(releaseLeisure);
        }
      }
      handoff.sync(data && { ...data, cues }, animated, finishingId, replacingRoster && !reduced);
    },
    tick(dt: number, now: number, reduced: boolean) {
      if (stages.tick(now)) {
        stations.sync(data, stages.queue, finishingId);
        line.update(animated ? stages.queue.items : [], waiter);
      }
      line.tick();
      meeting.tick(dt);
      handoff.tick(dt);
      for (const [slot, member] of traffic.members.entries()) {
        const actor = actorAt(slot);
        if (!actor) continue;
        const pose: ApprovalPose | undefined = line.owns(slot)
          ? line.arrived(slot) ? "queued" : "walking"
          : member.active && raised(member.id, slot)
            ? "raised" : undefined;
        traffic.hold(slot, pose === "raised" && animated);
        poses[slot].apply(actor, pose, now, reduced);
        actor.root.userData.officeApprovalPose = pose;
      }
      stampMark = room.approvals.stamp((now - stampAt) / 1000, reduced);
    },
    owns(slot: number) {
      const member = traffic.members[slot];
      return line.owns(slot) || meeting.owns(slot) || handoff.owns(slot) ||
        (member.active && raised(member.id, slot));
    },
    blocksLeisure: (slot: number) => meeting.reservesTime(slot) || handoff.owns(slot) || line.owns(slot),
    meetingState: () => meeting.state(),
    handoffState: () => handoff.snapshot(),
    stampTime: (id: string) => id === lastApproval ? stampAt : -Infinity,
    approvalState: () => ({
      line: line.snapshot(),
      slots: Math.min(stages.queue.items.length, traffic.floor.approval.length),
      overflow: Math.max(0, stages.queue.total - traffic.floor.approval.length),
      stamps: stampCount,
      stampMark,
    }),
    setSelected: (target: OfficeRoomObject | null) =>
      stations.setSelected(target),
    dispose() {
      traffic.members.forEach((_, slot) => traffic.hold(slot, false));
      line.clear();
      handoff.dispose();
      meeting.dispose();
      stations.dispose();
    },
  };
}
