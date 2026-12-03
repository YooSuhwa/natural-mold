import { useTranslations } from 'next-intl'
import type { RoomRosterEntry, RoomTimelineAuthor } from '@/lib/ag-ui/room-types'

const roles = ['owner', 'manager', 'editor', 'member', 'researcher', 'writer', 'reviewer'] as const

export function useRoomRoleLabel() {
  const t = useTranslations('roomTimeline.profile')
  return (role: string | null | undefined) => {
    const key = roles.find((value) => value === role)
    return key ? t(`roles.${key}`) : undefined
  }
}

/** Derive only from this reader's projection, including its public disambiguating suffix. */
export function useRoomParticipantLabel() {
  const t = useTranslations('roomTimeline.profile')
  const roleLabel = useRoomRoleLabel()
  return (author: RoomTimelineAuthor, participants: readonly RoomRosterEntry[] = []) => {
    if (author.kind === 'system') return t('system')
    if (author.kind === 'anonymous') return t('anonymous')
    if (author.kind === 'unverified' || !author.id || !author.displayName) return t('unverified')
    const name = author.displayName
    const others = participants.filter(
      (entry) =>
        (entry.id !== author.id || entry.kind !== author.kind) &&
        entry.displayName === (author.currentDisplayName ?? name),
    )
    const role = roleLabel(author.roleLabel)
    if (others.length && role && others.every((entry) => entry.roleLabel !== author.roleLabel)) {
      return t('qualified', { name, qualifier: role })
    }
    if (
      others.length &&
      author.ownerDisplayName &&
      others.every((entry) => entry.ownerDisplayName !== author.ownerDisplayName)
    ) {
      return t('qualified', { name, qualifier: t('owner', { name: author.ownerDisplayName }) })
    }
    return author.publicSuffix ? t('suffix', { name, suffix: author.publicSuffix }) : name
  }
}
