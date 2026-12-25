'use client'

import { useState } from 'react'
import { Handle, Position } from '@xyflow/react'
import { LockIcon, PlusIcon, TrashIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { useAgentAccess } from '@/components/agent/agent-access-context'
import { ErrorState } from '@/components/shared/error-state'
import { IconButton } from '@/components/shared/icon-button'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { MiddlewaresDialog } from '../dialogs/middlewares-dialog'
import { middlewareTypesMissingFromCatalog } from '@/lib/agents/middleware-catalog'
import { useMiddlewares } from '@/lib/hooks/use-middlewares'
import type { MiddlewareRegistryItem } from '@/lib/types'

export interface MiddlewaresNodeData {
  allMiddlewares?: MiddlewareRegistryItem[]
  selectedTypes: Set<string>
  onToggleMiddleware: (type: string) => void
  [key: string]: unknown
}

export function MiddlewaresNode({ data }: { data: MiddlewaresNodeData }) {
  const t = useTranslations('agent.visualSettings')
  const tl = useTranslations('agent.settings.ownerOnly')
  const { ownerOnly } = useAgentAccess()
  const [dialogOpen, setDialogOpen] = useState(false)
  const { isError: catalogFailed, refetch: refetchCatalog } = useMiddlewares()

  const { allMiddlewares, selectedTypes, onToggleMiddleware } = data
  const types = selectedTypes instanceof Set ? selectedTypes : new Set<string>()
  const rows = [
    ...(allMiddlewares ?? [])
      .filter((mw) => types.has(mw.type))
      .map((mw) => ({
        type: mw.type,
        name: mw.display_name,
        note: mw.disabled_reason ? t('addMiddlewaresDialog.disabledShort') : null,
      })),
    ...middlewareTypesMissingFromCatalog(types, allMiddlewares).map((type) => ({
      type,
      name: type,
      note: t('addMiddlewaresDialog.missingShort'),
    })),
  ]

  return (
    <>
      <Handle
        type="target"
        position={Position.Left}
        className="moldy-flow-handle moldy-flow-handle-middlewares"
      />
      <div className="moldy-flow-node nowheel w-56">
        <div className="flex items-center justify-between border-b px-3 py-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            {t('nodes.middlewares')}
          </span>
          <div className="flex items-center gap-0.5">
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label={t('addMiddlewaresDialog.title')}
              onClick={() => setDialogOpen(true)}
            >
              <PlusIcon className="size-3" />
            </Button>
          </div>
        </div>

        <div className="px-1 py-1">
          {!allMiddlewares ? (
            catalogFailed ? (
              <ErrorState
                title={t('addMiddlewaresDialog.loadFailed')}
                onRetry={() => void refetchCatalog()}
              />
            ) : (
              <Skeleton className="m-1 h-6" />
            )
          ) : rows.length === 0 ? (
            <p className="px-2 py-2 text-xs text-muted-foreground">{t('middlewares.empty')}</p>
          ) : (
            <div className="max-h-40 overflow-y-auto">
              {rows.map((row) => (
                <div
                  key={row.type}
                  className="group flex items-center justify-between rounded-md px-2 py-1 hover:bg-muted/50"
                >
                  <span className="truncate text-xs">
                    {row.name}
                    {row.note ? (
                      <span className="ml-1 text-muted-foreground">{row.note}</span>
                    ) : null}
                  </span>
                  {ownerOnly.has(row.type) ? (
                    <span title={tl('note')}>
                      <LockIcon className="size-3 text-muted-foreground" aria-hidden />
                      <span className="sr-only">{tl('note')}</span>
                    </span>
                  ) : (
                    <IconButton
                      size="icon-sm"
                      onClick={() => onToggleMiddleware(row.type)}
                      className="shrink-0 text-muted-foreground hover:text-destructive pointer-coarse:size-11"
                      label={t('middlewares.remove') + ' · ' + row.name}
                    >
                      <TrashIcon className="size-3" />
                    </IconButton>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      <MiddlewaresDialog
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        allMiddlewares={allMiddlewares}
        selectedTypes={types}
        onToggleMiddleware={onToggleMiddleware}
      />
    </>
  )
}
