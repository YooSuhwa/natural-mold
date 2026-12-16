'use client'

import { useEffect, useRef, useState } from 'react'
import { CopyIcon, KeyRoundIcon } from 'lucide-react'

import { copyTextToClipboard } from '@/components/chat/message-copy'
import {
  connectionBodyKey,
  connectionReasonCopyKey,
  connectionRequirementKey,
  hasApiKeyItem,
  skippedItemKind,
  sortConnectionRequirements,
} from '@/lib/chat/connection-requirement'
import { cn } from '@/lib/utils'

import { ConnectionActions, type ConnectionActionsProps } from './connection-actions'
import { useConnectionCopy } from './use-connection-copy'

export type ConnectionRestoredText =
  | { readonly kind: 'restored'; readonly hadAttachments: boolean }
  | { readonly kind: 'textNotRestored'; readonly text: string; readonly hadAttachments: boolean }

export interface ConnectionRequiredCardProps extends ConnectionActionsProps {
  readonly restored?: ConnectionRestoredText | null
  readonly className?: string
}

export function ConnectionRequiredCard({
  restored,
  className,
  ...actions
}: ConnectionRequiredCardProps) {
  const copy = useConnectionCopy()
  const { surface, requirements } = actions
  const items = sortConnectionRequirements(requirements)
  const [doneKeys, setDoneKeys] = useState<ReadonlySet<string>>(() => new Set())
  const [appliedRefusal, setAppliedRefusal] = useState(actions.refusal)
  if (actions.refusal !== appliedRefusal) {
    setAppliedRefusal(actions.refusal)
    setDoneKeys(new Set())
  }
  const sectionRef = useRef<HTMLElement>(null)
  const multi = items.length > 1
  const keyOf = (req: (typeof items)[number]) => connectionRequirementKey(req, items.indexOf(req))
  const allDone = items.length > 0 && items.every((req) => doneKeys.has(keyOf(req)))
  const [open, setOpen] = useState(items.length)
  const finished = allDone && (surface === 'noContinue' || (!multi && surface === 'skipped'))
  useEffect(() => {
    if (!finished) return
    const section = sectionRef.current
    const active = document.activeElement
    if (section && (!active || active === document.body || section.contains(active))) {
      section.focus()
    }
  }, [finished])
  if (items.length === 0) return null
  const [first] = items
  let title: string
  let body: string | null
  if (surface === 'skipped') {
    const connectable = items.some((req) => skippedItemKind(req) === 'connect')
    if (finished) {
      title = copy.skippedConnectedTitle(first.resource.name)
      body = copy.skippedConnectedBody()
    } else {
      title = multi ? copy.skippedMultiTitle() : copy.skippedTitle(first.resource.name)
      body = connectable ? (multi ? copy.skippedMultiBody() : copy.skippedBody()) : null
    }
  } else if (finished) {
    title = multi ? copy.multiConnectedTitle() : copy.skippedConnectedTitle(first.resource.name)
    body = copy.connectedNoContinueBody()
  } else {
    title = !multi
      ? copy.title(connectionReasonCopyKey(first, surface), first.resource.name)
      : open > 0
        ? copy.multiTitle(open)
        : copy.multiConnectedTitle()
    body = multi ? null : copy.body(connectionBodyKey(first, surface), first.resource.name)
  }

  return (
    <section
      ref={sectionRef}
      aria-label={title}
      tabIndex={finished ? -1 : undefined}
      className={cn(
        'moldy-chat-card moldy-status-warn w-full overflow-hidden border border-border bg-card text-foreground wrap-anywhere',
        className,
      )}
    >
      <div className="flex items-center gap-2 border-b border-border/60 px-4 py-3">
        <KeyRoundIcon className="moldy-status-icon size-4 shrink-0" />
        <h3 className="min-w-0 flex-1 text-sm font-medium break-keep">{title}</h3>
      </div>
      <div className="space-y-3 p-4 text-sm">
        {body && (
          <p role={finished ? 'status' : undefined} className="text-muted-foreground break-keep">
            {body}
          </p>
        )}
        {!multi && !finished && surface !== 'skipped' && hasApiKeyItem(items) && (
          <p className="text-muted-foreground break-keep">{copy.apiKeyWarning()}</p>
        )}
        {restored && <RestoredNote restored={restored} />}
        <ConnectionActions
          {...actions}
          onItemDone={(req) => {
            setDoneKeys((prev) => new Set(prev).add(keyOf(req)))
            actions.onItemDone?.(req)
          }}
          onOpenCountChange={(count) => {
            setOpen(count)
            actions.onOpenCountChange?.(count)
          }}
        />
      </div>
    </section>
  )
}

export function RestoredNote({ restored }: { readonly restored: ConnectionRestoredText }) {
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
          <p className="max-h-24 overflow-auto whitespace-pre-wrap wrap-anywhere text-foreground">
            {restored.text}
          </p>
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
              className="flex items-center gap-1.5 rounded-full bg-muted px-3 py-1.5 font-medium text-foreground transition-[background-color] hover:bg-muted/80 pointer-coarse:min-h-11"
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
