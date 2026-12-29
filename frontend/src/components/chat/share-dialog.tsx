'use client'

import { useEffect, useRef, useState } from 'react'
import { CheckIcon, CopyIcon, GlobeIcon, RefreshCwIcon, Trash2Icon } from 'lucide-react'
import { useLocale, useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { useApiErrorMessage } from '@/components/shared/api-error-state'
import { DialogShell } from '@/components/shared/dialog-shell'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ApiError } from '@/lib/api/client'
import { useActiveOrganization, useOrganizationInfo } from '@/lib/hooks/use-organizations'
import {
  useActiveShare,
  useCreateShare,
  useRevokeShare,
  useUpdateShare,
} from '@/lib/hooks/use-share'
import { cn } from '@/lib/utils'
import { formatSessionTime } from '@/lib/utils/format-relative-time'

interface ShareDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  conversationId: string
}

function buildShareUrl(token: string): string {
  if (typeof window === 'undefined') return ''
  return `${window.location.origin}/shared/${token}`
}

export function ShareDialog({ open, onOpenChange, conversationId }: ShareDialogProps) {
  const t = useTranslations('share')
  return (
    <DialogShell open={open} onOpenChange={onOpenChange} size="md" height="auto">
      <DialogShell.Header
        icon={<GlobeIcon className="size-5" />}
        title={t('title')}
        description={t('description')}
      />
      {open ? <ShareDialogBody conversationId={conversationId} /> : null}
    </DialogShell>
  )
}

function ShareDialogBody({ conversationId }: { conversationId: string }) {
  const t = useTranslations('share')
  const locale = useLocale()
  const active = useActiveShare(conversationId)
  const { isLoading, isFetching, isError } = active
  const link = isError || isFetching ? null : active.data
  const create = useCreateShare(conversationId)
  const update = useUpdateShare(conversationId)
  const revoke = useRevokeShare(conversationId)
  const errorMessage = useApiErrorMessage()
  const { activeOrganization } = useActiveOrganization()
  const organization = useOrganizationInfo(activeOrganization?.id)
  const publicLinksOff = organization.data?.settings.allow_public_share_links === false
  const [copied, setCopied] = useState(false)
  const copiedTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(
    () => () => {
      if (copiedTimerRef.current) clearTimeout(copiedTimerRef.current)
    },
    [],
  )

  if (isError || isFetching || isLoading)
    return (
      <DialogShell.Body>
        <p role="status">{isError ? t('accessLost') : t('loading')}</p>
      </DialogShell.Body>
    )
  const isShared = link != null
  const url = isShared ? buildShareUrl(link.share_token) : ''

  async function handleCopy() {
    if (!url) return
    try {
      await navigator.clipboard.writeText(url)
      setCopied(true)
      toast.success(t('toast.copied'))
      if (copiedTimerRef.current) clearTimeout(copiedTimerRef.current)
      copiedTimerRef.current = setTimeout(() => setCopied(false), 2000)
    } catch {
      toast.error(t('toast.copyFailed'))
    }
  }

  function shareErrorMessage(error: unknown, fallback: string) {
    return error instanceof ApiError && error.code === 'PUBLIC_SHARE_LINKS_DISABLED'
      ? t('publicLinksDisabled')
      : errorMessage(error, fallback)
  }

  async function handleCreate() {
    try {
      await create.mutateAsync()
      toast.success(t('toast.created'))
    } catch (e) {
      toast.error(shareErrorMessage(e, t('toast.createFailed')))
    }
  }

  async function handleUpdate() {
    try {
      await update.mutateAsync()
      toast.success(t('toast.updated'))
    } catch (e) {
      toast.error(shareErrorMessage(e, t('toast.updateFailed')))
      if (e instanceof ApiError && e.status === 404) void active.refetch()
    }
  }

  async function handleRevoke() {
    try {
      await revoke.mutateAsync()
      toast.success(t('toast.revoked'))
    } catch (e) {
      toast.error(errorMessage(e, t('toast.revokeFailed')))
    }
  }

  return (
    <>
      <DialogShell.Body>
        {isLoading ? (
          <p className="text-sm text-muted-foreground">{t('loading')}</p>
        ) : isShared ? (
          <div className="space-y-3">
            <div className="flex items-center gap-2">
              <Input
                readOnly
                value={url}
                aria-label={t('linkLabel')}
                className="font-mono text-xs"
              />
              <Button variant="outline" onClick={handleCopy} aria-label={t('copyLink')}>
                {copied ? (
                  <>
                    <CheckIcon className="size-4" />
                    {t('copied')}
                  </>
                ) : (
                  <>
                    <CopyIcon className="size-4" />
                    {t('copy')}
                  </>
                )}
              </Button>
            </div>
            {publicLinksOff ? (
              <p role="note" className="text-sm text-muted-foreground">
                {t('publicLinksDisabled')}
              </p>
            ) : link.has_unpublished_changes ? (
              <div className="moldy-status-surface moldy-status-info moldy-status-card flex flex-wrap items-center justify-between gap-2">
                <p className="text-sm break-keep">{t('conversationChanged')}</p>
                <Button size="sm" onClick={handleUpdate} disabled={update.isPending}>
                  <RefreshCwIcon className={cn('size-3.5', update.isPending && 'animate-spin')} />
                  {t('update')}
                </Button>
              </div>
            ) : null}
            <p className="text-xs break-keep text-muted-foreground">
              {t('sharedHint', { date: formatSessionTime(link.published_at, locale).long })}
            </p>
          </div>
        ) : (
          <div className="space-y-3">
            <p className="text-sm text-muted-foreground">{t('privateHint')}</p>
            {publicLinksOff ? (
              <p role="note" className="text-sm text-muted-foreground">
                {t('publicLinksDisabled')}
              </p>
            ) : null}
          </div>
        )}
      </DialogShell.Body>
      <DialogShell.Footer>
        {isShared ? (
          <Button
            variant="outline"
            onClick={handleRevoke}
            disabled={revoke.isPending}
            className="text-destructive hover:text-destructive"
          >
            <Trash2Icon className="size-4" />
            {t('revoke')}
          </Button>
        ) : (
          <Button onClick={handleCreate} disabled={create.isPending || publicLinksOff}>
            <GlobeIcon className="size-4" />
            {t('create')}
          </Button>
        )}
      </DialogShell.Footer>
    </>
  )
}
