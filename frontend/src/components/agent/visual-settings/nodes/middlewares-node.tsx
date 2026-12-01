'use client'

import { useState } from 'react'
import { Handle, Position } from '@xyflow/react'
import { PlusIcon, TrashIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { ErrorState } from '@/components/shared/error-state'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { MiddlewaresDialog } from '../dialogs/middlewares-dialog'
import { middlewareTypesMissingFromCatalog } from '@/lib/agents/middleware-catalog'
import { useMiddlewares } from '@/lib/hooks/use-middlewares'
import type { MiddlewareRegistryItem } from '@/lib/types'

export interface MiddlewaresNodeData {
  /** Undefined until the catalog has loaded, and after its request failed. */
  allMiddlewares?: MiddlewareRegistryItem[]
  selectedTypes: Set<string>
  onToggleMiddleware: (type: string) => void
  [key: string]: unknown
}

export function MiddlewaresNode({ data }: { data: MiddlewaresNodeData }) {
  const t = useTranslations('agent.visualSettings')
  const [dialogOpen, setDialogOpen] = useState(false)
  // The pages pass this query's data down; only the query tells a failed request from a slow one.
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
        {/* Header */}
        <div className="flex items-center justify-between border-b px-3 py-2">
          <span className="moldy-ui-micro font-semibold uppercase tracking-wider text-muted-foreground">
            {t('nodes.middlewares')}
          </span>
          <div className="flex items-center gap-0.5">
            <Button variant="ghost" size="icon-xs" onClick={() => setDialogOpen(true)}>
              <PlusIcon className="size-3" />
            </Button>
          </div>
        </div>

        {/* Content */}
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
                  <button
                    onClick={() => onToggleMiddleware(row.type)}
                    className="invisible shrink-0 p-0.5 text-muted-foreground hover:text-destructive group-hover:visible"
                    aria-label={t('middlewares.remove')}
                  >
                    <TrashIcon className="size-3" />
                  </button>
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
