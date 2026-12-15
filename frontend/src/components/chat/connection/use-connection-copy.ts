'use client'

import { useMemo } from 'react'
import { useTranslations } from 'next-intl'

import type {
  ConnectionBodyKey,
  ConnectionPrimaryAction,
  ConnectionReasonCopyKey,
  SkippedItemKind,
} from '@/lib/chat/connection-requirement'
import type { ConnectionWaitEnding } from '@/lib/chat/connection-wait'

export type ConnectionStatus =
  | 'popupOpen'
  | 'dialogOpen'
  | 'popupClosed'
  | 'dialogClosed'
  | 'popupBlocked'
  | 'startFailed'
  | 'checking'
  | 'connected'
  | 'checkFailedOauth'
  | 'checkFailedSetup'
  | 'checkFailedOwner'
  | 'checkUnavailable'
  | 'keyCheckUnavailable'
  | 'continueUnavailable'
  | 'connectedEdited'
  | 'connectedSend'
  | 'retrying'
  | 'skipping'
  | 'otherSlots'
  | 'sent'
  | 'resumeFailed'
  | 'alreadyContinuing'
  | 'canceling'
  | 'cancelFailed'

export type ConnectionSecondaryAction = 'recheck' | 'retry' | 'cancel' | 'skip'

export type SkillKeyContinuation = 'onSave' | 'onClose' | 'none'

export function useConnectionCopy() {
  const t = useTranslations('chat.connection')
  return useMemo(
    () => ({
      title(key: ConnectionReasonCopyKey, name: string): string {
        switch (key) {
          case 'missing':
            return t('missing.title', { name })
          case 'missingKey':
            return t('missingKey.title', { name })
          case 'expired':
            return t('expired.title', { name })
          case 'expiredKey':
            return t('expiredKey.title', { name })
          case 'scopeUpgrade':
            return t('scopeUpgrade.title', { name })
          case 'ownerRepair':
            return t('ownerRepair.title', { name })
          case 'ownerRepairManual':
            return t('ownerRepairManual.title', { name })
          case 'ownerSetup':
            return t('ownerSetup.title', { name })
          case 'transient':
            return t('transient.title', { name })
          case 'optional':
            return t('optional.title', { name })
        }
      },
      body(key: ConnectionBodyKey, name: string): string {
        switch (key) {
          case 'missing':
            return t('missing.body', { name })
          case 'missingKey':
            return t('missingKey.body', { name })
          case 'expired':
            return t('expired.body')
          case 'expiredKey':
            return t('expiredKey.body')
          case 'scopeUpgrade':
            return t('scopeUpgrade.body')
          case 'ownerRepair':
            return t('ownerRepair.body')
          case 'ownerRepairManual':
            return t('ownerRepairManual.body')
          case 'ownerSetup':
            return t('ownerSetup.body')
          case 'transient':
            return t('transient.body')
          case 'optional':
            return t('optional.body')
          case 'noContinue':
            return t('noContinue.body', { name })
          case 'noContinueKey':
            return t('noContinueKey.body', { name })
          case 'noContinueOwner':
            return t('noContinueOwner.body')
          case 'noContinueTransient':
            return t('noContinueTransient.body')
        }
      },
      multiTitle: (count: number) => t('multi.title', { count }),
      multiConnectedTitle: () => t('multi.connectedTitle'),
      skippedTitle: (name: string) => t('skipped.title', { name }),
      skippedBody: () => t('skipped.body'),
      skippedMultiTitle: () => t('skippedMulti.title'),
      skippedMultiBody: () => t('skippedMulti.body'),
      skippedItem(kind: Exclude<SkippedItemKind, 'connect'>, name: string): string {
        return kind === 'skippedTransient'
          ? t('skippedTransient.item', { name })
          : t('skippedOwner.item', { name })
      },
      skippedConnectedTitle: (name: string) => t('status.skippedConnected.title', { name }),
      skippedConnectedBody: () => t('status.skippedConnected.body'),
      connectedNoContinueBody: () => t('status.connectedNoContinue.body'),
      apiKeyWarning: () => t('apiKeyWarning'),
      skillKeyDialogTitle: (name: string) => t('skillKey.title', { name }),
      skillKeyDialogBody(continuation: SkillKeyContinuation): string {
        switch (continuation) {
          case 'onSave':
            return t('skillKey.bodyOnSave')
          case 'onClose':
            return t('skillKey.body')
          case 'none':
            return t('skillKey.bodyNoContinue')
        }
      },
      sentText: () => t('sentText'),
      copyText: () => t('action.copyText'),
      closeNotice: () => t('action.closeNotice'),
      primary(action: ConnectionPrimaryAction, name: string): string {
        switch (action) {
          case 'oauth':
            return t('action.oauth', { name })
          case 'oauthReconnect':
            return t('action.oauthReconnect')
          case 'oauthScope':
            return t('action.oauthScope')
          case 'binding':
            return t('action.binding', { name })
          case 'apiKey':
            return t('action.apiKey')
          case 'recheck':
            return t('action.recheck')
          case 'retry':
            return t('action.retry')
        }
      },
      secondary(action: ConnectionSecondaryAction): string {
        switch (action) {
          case 'recheck':
            return t('action.recheck')
          case 'retry':
            return t('action.retry')
          case 'cancel':
            return t('action.cancel')
          case 'skip':
            return t('action.skip')
        }
      },
      status(
        status: ConnectionStatus,
        name: string,
        { canCancel = true }: { readonly canCancel?: boolean } = {},
      ): string {
        switch (status) {
          case 'popupOpen':
            return t('status.popupOpen')
          case 'dialogOpen':
            return t('status.dialogOpen')
          case 'popupClosed':
            return canCancel ? t('status.popupClosed') : t('status.popupClosedRetry')
          case 'dialogClosed':
            return canCancel ? t('status.dialogClosed') : t('status.dialogClosedRetry')
          case 'popupBlocked':
            return t('status.popupBlocked')
          case 'startFailed':
            return t('status.startFailed')
          case 'checking':
            return t('status.checking')
          case 'connected':
            return t('status.connected')
          case 'checkFailedOauth':
            return t('status.checkFailedOauth')
          case 'checkFailedSetup':
            return t('status.checkFailedSetup')
          case 'checkFailedOwner':
            return t('status.checkFailedOwner')
          case 'checkUnavailable':
            return t('status.checkUnavailable')
          case 'keyCheckUnavailable':
            return t('status.keyCheckUnavailable')
          case 'continueUnavailable':
            return t('status.continueUnavailable')
          case 'connectedEdited':
            return t('status.connectedEdited')
          case 'connectedSend':
            return t('status.connectedSend')
          case 'retrying':
            return t('status.retrying')
          case 'skipping':
            return t('status.skipping', { name })
          case 'otherSlots':
            return t('status.otherSlots')
          case 'sent':
            return t('status.sent')
          case 'resumeFailed':
            return t('status.resumeFailed')
          case 'alreadyContinuing':
            return t('status.alreadyContinuing')
          case 'canceling':
            return t('status.canceling')
          case 'cancelFailed':
            return t('status.cancelFailed')
        }
      },
      endedTitle(ending: ConnectionWaitEnding): string {
        switch (ending) {
          case 'canceled':
            return t('status.canceled.title')
          case 'superseded':
            return t('status.superseded.title')
          case 'supersededInput':
            return t('status.supersededInput.title')
          case 'supersededRetry':
            return t('status.supersededRetry.title')
          case 'expiredInput':
            return t('status.expiredInput.title')
          case 'expiredRun':
            return t('status.expiredRun.title')
        }
      },
      endedBody(ending: Exclude<ConnectionWaitEnding, 'superseded'>): string {
        switch (ending) {
          case 'canceled':
            return t('status.canceled.body')
          case 'supersededInput':
            return t('status.supersededInput.body')
          case 'supersededRetry':
            return t('status.supersededRetry.body')
          case 'expiredInput':
            return t('status.expiredInput.body')
          case 'expiredRun':
            return t('status.expiredRun.body')
        }
      },
      textRestored: () => t('status.textRestored'),
      queueWaiting: () => t('status.queueWaiting'),
      queueBlocked: () => t('status.queueBlocked'),
      restored: () => t('status.restored'),
      textNotRestored: () => t('status.textNotRestored'),
      attachmentsNotRestored: () => t('status.attachmentsNotRestored'),
      copied: () => t('status.copied'),
    }),
    [t],
  )
}

export type ConnectionCopy = ReturnType<typeof useConnectionCopy>
