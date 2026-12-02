'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { ShieldCheckIcon, UserRoundPlusIcon } from 'lucide-react'

import { ResourceShareDialog } from '@/components/sharing/resource-share-dialog'
import { Button } from '@/components/ui/button'

export function RoomShareManagement({
  roomId,
  name,
  canInvite,
}: {
  roomId: string
  name: string
  canInvite: boolean
}) {
  const t = useTranslations('roomDetail')
  const [open, setOpen] = useState(false)
  const Icon = canInvite ? UserRoundPlusIcon : ShieldCheckIcon
  return (
    <>
      <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)}>
        <Icon aria-hidden="true" />
        {canInvite ? t('manageMembers') : t('revokeAccess')}
      </Button>
      {open && (
        <ResourceShareDialog
          open
          onOpenChange={setOpen}
          resourceType="room"
          resourceId={roomId}
          resourceName={name}
        />
      )}
    </>
  )
}
