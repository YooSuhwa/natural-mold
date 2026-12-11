'use client'

import { useState } from 'react'
import { CopyIcon, KeyRoundIcon } from 'lucide-react'

import { copyTextToClipboard } from '@/components/chat/message-copy'
import {
  connectionBodyKey,
  connectionReasonCopyKey,
  hasApiKeyItem,
  skippedItemKind,
  sortConnectionRequirements,
} from '@/lib/chat/connection-requirement'
import { cn } from '@/lib/utils'

import { ConnectionActions, type ConnectionActionsProps } from './connection-actions'
import { useConnectionCopy } from './use-connection-copy'

/** What happened to the composer when a start-stage send was blocked (spec 1-4). */
export type ConnectionRestoredText =
  | { readonly kind: 'restored'; readonly hadAttachments: boolean }
  | { readonly kind: 'textNotRestored'; readonly text: string; readonly hadAttachments: boolean }

export interface ConnectionRequiredCardProps extends ConnectionActionsProps {
  readonly restored?: ConnectionRestoredText | null
  readonly className?: string
}

/**
 * The one connection card: title and body from the reason (or the multi-item layout), the
 * restored-text note of the start stage, then the shared actions.
 */
export function ConnectionRequiredCard({
  restored,
  className,
  ...actions
}: ConnectionRequiredCardProps) {
  const copy = useConnectionCopy()
  const { surface, requirements } = actions
  const items = sortConnectionRequirements(requirements)
  const [doneNames, setDoneNames] = useState<ReadonlySet<string>>(() => new Set())
  if (items.length === 0) return null
  const [first] = items
  const multi = items.length > 1

  let title: string
  let body: string | null
  if (surface === 'skipped') {
    const connectable = items.some((req) => skippedItemKind(req) === 'connect')
    if (!multi && doneNames.size > 0) {
      title = copy.skippedConnectedTitle(first.resource.name)
      body = copy.skippedConnectedBody()
    } else {
      title = multi ? copy.skippedMultiTitle() : copy.skippedTitle(first.resource.name)
      body = connectable ? (multi ? copy.skippedMultiBody() : copy.skippedBody()) : null
    }
  } else {
    title = multi
      ? copy.multiTitle(items.length)
      : copy.title(connectionReasonCopyKey(first, surface), first.resource.name)
    body = multi ? null : copy.body(connectionBodyKey(first, surface), first.resource.name)
  }

  return (
    <section
      aria-label={title}
      className={cn(
        'moldy-chat-card moldy-status-warn w-full overflow-hidden border border-border bg-card text-foreground',
        className,
      )}
    >
      <div className="flex items-center gap-2 border-b border-border/60 px-4 py-3">
        <KeyRoundIcon className="moldy-status-icon size-4 shrink-0" />
        <h3 className="text-sm font-medium break-keep">{title}</h3>
      </div>
      <div className="space-y-3 p-4 text-sm">
        {body && <p className="text-muted-foreground break-keep">{body}</p>}
        {/* A list (several items, skipped cards) shows the warning under its rows instead. */}
        {!multi && surface !== 'skipped' && hasApiKeyItem(items) && (
          <p className="text-muted-foreground break-keep">{copy.apiKeyWarning()}</p>
        )}
        {restored && <RestoredNote restored={restored} />}
        <ConnectionActions
          {...actions}
          onItemDone={(req) => {
            setDoneNames((prev) => new Set(prev).add(req.resource.name))
            actions.onItemDone?.(req)
          }}
        />
      </div>
    </section>
  )
}

function RestoredNote({ restored }: { readonly restored: ConnectionRestoredText }) {
  const copy = useConnectionCopy()
  const [copied, setCopied] = useState(false)
  return (
    <div className="space-y-2 text-xs text-muted-foreground">
      <p className="break-keep">
        {restored.kind === 'restored' ? copy.restored() : copy.textNotRestored()}
        {restored.hadAttachments && <> {copy.attachmentsNotRestored()}</>}
      </p>
      {restored.kind === 'textNotRestored' && (
        <div className="space-y-2 rounded-md border border-border bg-muted/40 p-3">
          <p className="font-medium text-foreground">{copy.sentText()}</p>
          <p className="whitespace-pre-wrap break-words text-foreground">{restored.text}</p>
          <div className="flex items-center justify-end gap-2">
            {copied && <span role="status">{copy.copied()}</span>}
            <button
              type="button"
              onClick={() => {
                void copyTextToClipboard(restored.text).then(
                  () => setCopied(true),
                  () => setCopied(false),
                )
              }}
              className="flex items-center gap-1.5 rounded-full bg-muted px-3 py-1.5 font-medium text-foreground transition-[background-color] hover:bg-muted/80"
            >
              <CopyIcon className="size-3" />
              {copy.copyText()}
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
