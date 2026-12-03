import { useId, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { AtSignIcon, XIcon } from 'lucide-react'
import { useIsMobile } from '@/hooks/use-mobile'
import { Button } from '@/components/ui/button'
import { Popover, PopoverContent, PopoverTitle } from '@/components/ui/popover'
import { PreviewCard, PreviewCardContent, PreviewCardTrigger } from '@/components/ui/preview-card'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from '@/components/ui/sheet'
import type { RoomRosterEntry, RoomTimelineAuthor } from '@/lib/ag-ui/room-types'
import { RoomParticipantAvatar } from './room-author-avatar'
import { useRoomParticipantLabel, useRoomRoleLabel } from './room-author-label'

interface Props {
  roomId: string
  author: RoomTimelineAuthor
  participant?: RoomRosterEntry
  participants?: readonly RoomRosterEntry[]
  onMention?: (id: string, kind: 'user' | 'agent') => void
}

export function RoomAuthor({ roomId, author, participant, participants, onMention }: Props) {
  const t = useTranslations('roomTimeline.profile')
  const label = useRoomParticipantLabel()
  const getRoleLabel = useRoomRoleLabel()
  const mobile = useIsMobile()
  const [open, setOpen] = useState(false)
  const [preview, setPreview] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const cardId = useId()
  const name = label(author, participants)
  const postedName = author.displayName
  if ((author.kind !== 'user' && author.kind !== 'agent') || !author.id || !postedName)
    return (
      <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
        <RoomParticipantAvatar roomId={roomId} kind={author.kind} label={name} />
        {name}
      </span>
    )

  const current =
    participant?.kind === author.kind && participant.id === author.id ? participant : undefined
  const profileName = current
    ? label(current, participants)
    : label(
        { ...author, displayName: author.currentDisplayName ?? author.displayName },
        participants,
      )
  const role = getRoleLabel(current?.roleLabel ?? author.roleLabel)
  const owner = current?.ownerDisplayName ?? author.ownerDisplayName
  const description = t(author.kind === 'agent' ? 'agent' : 'human')
  const changedName =
    (current?.displayName ?? author.currentDisplayName ?? author.displayName) !== author.displayName
  const canMention = current?.canMention && (current.kind === 'user' || current.canRequest)

  const identity = (
    <>
      <RoomParticipantAvatar
        roomId={roomId}
        participantId={author.id}
        kind={author.kind}
        avatarRef={author.avatarRef}
        avatarInitials={author.avatarInitials}
        avatarColor={author.avatarColor}
        label={name}
      />
      <span className="min-w-0 break-words font-medium text-foreground">{name}</span>
      <span className="text-xs text-muted-foreground">{description}</span>
      {author.isSelf && <span className="text-xs text-muted-foreground">{t('self')}</span>}
      {author.kind === 'agent' && author.ownerDisplayName && (
        <span className="text-xs text-muted-foreground">
          {t('owner', { name: author.ownerDisplayName })}
        </span>
      )}
    </>
  )
  const triggerButton = (
    <button
      type="button"
      ref={trigger}
      data-room-participant-id={author.id}
      aria-label={t('open', { name })}
      aria-haspopup="dialog"
      aria-expanded={open}
      aria-controls={open ? cardId : undefined}
      className="inline-flex max-w-full flex-wrap items-center gap-x-1.5 gap-y-1 rounded-md text-start text-sm hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
    />
  )
  const metadata = (
    <>
      {current?.kind === 'agent' && current.description && (
        <p data-room-profile-description className="truncate text-sm" title={current.description}>
          {current.description}
        </p>
      )}
      {role && (
        <p data-room-profile-role className="text-sm text-muted-foreground">
          {role}
        </p>
      )}
      {author.kind === 'agent' && owner && (
        <p data-room-profile-owner className="text-sm text-muted-foreground">
          {t('owner', { name: owner })}
        </p>
      )}
      {changedName && (
        <p className="text-xs text-muted-foreground">{t('former', { name: postedName })}</p>
      )}
    </>
  )
  const actions = onMention && current && (
    <div className="mt-2">
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={!canMention}
        onClick={() => {
          setOpen(false)
          onMention(current.id, current.kind)
        }}
      >
        <AtSignIcon aria-hidden="true" />
        {t(current.kind === 'agent' ? 'selectAgent' : 'mention')}
      </Button>
      {!canMention && current.kind === 'agent' && (
        <p className="mt-1 text-xs text-muted-foreground">{t('cannotRequest')}</p>
      )}
    </div>
  )

  if (mobile)
    return (
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetTrigger render={triggerButton}>{identity}</SheetTrigger>
        <SheetContent
          id={cardId}
          side="bottom"
          data-room-namecard-id={author.id}
          finalFocus={trigger}
        >
          <SheetHeader>
            <SheetTitle data-room-profile-name>{profileName}</SheetTitle>
            <SheetDescription>{description}</SheetDescription>
            {metadata}
            {actions}
          </SheetHeader>
        </SheetContent>
      </Sheet>
    )

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PreviewCard open={preview && !open} onOpenChange={setPreview}>
        <PreviewCardTrigger render={triggerButton} onClick={() => setOpen((value) => !value)}>
          {identity}
        </PreviewCardTrigger>
        <PreviewCardContent className="max-w-64">
          <p className="font-medium">{profileName}</p>
          {metadata}
        </PreviewCardContent>
      </PreviewCard>
      <PopoverContent
        id={cardId}
        anchor={trigger}
        finalFocus={trigger}
        data-room-namecard-id={author.id}
        className="w-64 p-3"
      >
        <div className="flex items-start justify-between gap-2">
          <PopoverTitle data-room-profile-name className="break-words text-sm font-semibold">
            {profileName}
          </PopoverTitle>
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            aria-label={t('close')}
            onClick={() => setOpen(false)}
          >
            <XIcon aria-hidden="true" />
          </Button>
        </div>
        <p className="text-xs text-muted-foreground">{description}</p>
        {metadata}
        {actions}
      </PopoverContent>
    </Popover>
  )
}
