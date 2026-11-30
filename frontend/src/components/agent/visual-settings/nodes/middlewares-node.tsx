'use client'

import { useState } from 'react'
import { Handle, Position } from '@xyflow/react'
import { PlusIcon, TrashIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { MiddlewaresDialog } from '../dialogs/middlewares-dialog'
import type { MiddlewareRegistryItem } from '@/lib/types'

export interface MiddlewaresNodeData {
  allMiddlewares: MiddlewareRegistryItem[]
  selectedTypes: Set<string>
  onToggleMiddleware: (type: string) => void
  [key: string]: unknown
}

export function MiddlewaresNode({ data }: { data: MiddlewaresNodeData }) {
  const t = useTranslations('agent.visualSettings')
  const [dialogOpen, setDialogOpen] = useState(false)

  const { allMiddlewares = [], selectedTypes, onToggleMiddleware } = data
  const types = selectedTypes instanceof Set ? selectedTypes : new Set<string>()
  const selectedMiddlewares = allMiddlewares.filter((mw) => types.has(mw.type))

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
          {selectedMiddlewares.length === 0 ? (
            <p className="px-2 py-2 text-xs text-muted-foreground">{t('middlewares.empty')}</p>
          ) : (
            <div className="max-h-40 overflow-y-auto">
              {selectedMiddlewares.map((mw) => (
                <div
                  key={mw.type}
                  className="group flex items-center justify-between rounded-md px-2 py-1 hover:bg-muted/50"
                >
                  <span className="truncate text-xs">
                    {mw.display_name}
                    {mw.disabled_reason ? (
                      <span className="ml-1 text-muted-foreground">
                        {t('addMiddlewaresDialog.disabledShort')}
                      </span>
                    ) : null}
                  </span>
                  <button
                    onClick={() => onToggleMiddleware(mw.type)}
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
