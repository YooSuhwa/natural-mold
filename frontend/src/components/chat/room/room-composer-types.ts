export interface RoomComposerParticipant {
  id: string
  kind: 'user' | 'agent'
  label: string
  canSelect: boolean
  avatarUrl?: string | null
}

export interface RoomComposerFile {
  versionId: string
  label: string
}

export interface RoomPostDraft {
  clientRequestId: string
  text: string
  audience: 'room' | 'humans'
  recipientIds: { kind: 'user' | 'agent'; id: string }[]
  fileVersionIds: string[]
  resultFileFormat?: 'text' | 'markdown'
  replyToMessageId: string | null
}

export interface RoomComposerHandle {
  mention: (participant: RoomComposerParticipant) => void
  focus: () => void
}

export interface RoomReplyTarget {
  id: string
  label: string
  excerpt?: string
}

export type Selection = { kind: 'user' | 'agent' | 'file'; id: string }
export type Option = Selection & {
  label: string
  avatarUrl?: string | null
  disabled?: 'humansReason' | 'forbidden' | 'fileLimit' | 'recipientLimit'
}

export function selectionKey(option: Selection) {
  return `${option.kind}:${option.id}`
}

export function roomOptions(
  participants: readonly RoomComposerParticipant[],
  files: readonly RoomComposerFile[],
  canRequest: boolean,
  humansOnly: boolean,
): Option[] {
  const people = participants.map((p): Option => {
    const disabled =
      p.kind === 'agent' && humansOnly
        ? 'humansReason'
        : !p.canSelect || (p.kind === 'agent' && !canRequest)
          ? 'forbidden'
          : undefined
    return { ...p, disabled }
  })
  return [
    ...people,
    ...files.map((f): Option => ({ kind: 'file', id: f.versionId, label: f.label })),
  ]
}

export type MentionQuery = { start: number; end: number; query: string }

export function composerMentionQuery(text: string, cursor: number): MentionQuery | null {
  const token = /(?:^|\s)@([^\s@]*)$/u.exec(text.slice(0, cursor))
  if (!token) return null
  return { start: cursor - token[1].length - 1, end: cursor, query: token[1] }
}
