'use client'

import { useState, useMemo } from 'react'
import { Handle, Position } from '@xyflow/react'
import type { NodeProps } from '@xyflow/react'
import { PencilIcon, CheckIcon, ChevronDownIcon, ExternalLinkIcon, SearchIcon } from 'lucide-react'
import Link from 'next/link'
import { useTranslations } from 'next-intl'
import { ModelSamplingSettings } from '@/components/agent/model-sampling-settings'
import { useRefusedModels } from '@/components/agent/use-refused-models'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { DialogShell } from '@/components/shared/dialog-shell'
import { getProviderIcon, formatContextWindow } from '@/lib/utils/provider'
import type { Model } from '@/lib/types'

export interface AgentNodeSettings {
  name: string
  description: string
  modelId: string
  systemPrompt: string
  temperature: number
  topP: number
  maxTokens: number
  highReasoning: boolean
}

interface AgentNodeData extends AgentNodeSettings {
  modelName: string
  models: Model[]
  fallbackIds?: string[]
  onFinishEditing: (edited: AgentNodeSettings, opened: AgentNodeSettings) => void
  [key: string]: unknown
}

export function AgentNode({ data }: NodeProps & { data: AgentNodeData }) {
  const t = useTranslations('agent.visualSettings')
  const ts = useTranslations('agent.settings')
  const tm = useTranslations('model.select')
  const ownerOnly = useRefusedModels().models

  const [dialogOpen, setDialogOpen] = useState(false)
  const [opened, setOpened] = useState<AgentNodeSettings>(data)
  const [editName, setEditName] = useState(data.name)
  const [editDesc, setEditDesc] = useState(data.description)
  const [editModelId, setEditModelId] = useState(data.modelId)
  const [editPrompt, setEditPrompt] = useState(data.systemPrompt)
  const [editTemp, setEditTemp] = useState(data.temperature)
  const [editTopP, setEditTopP] = useState(data.topP)
  const [editMaxTokens, setEditMaxTokens] = useState(data.maxTokens)
  const [editHighReasoning, setEditHighReasoning] = useState(data.highReasoning)
  const [modelSearch, setModelSearch] = useState('')

  const filteredModels = useMemo(() => {
    const q = modelSearch.toLowerCase()
    return q ? data.models.filter((m) => m.display_name.toLowerCase().includes(q)) : data.models
  }, [data.models, modelSearch])

  function handleOpenChange(open: boolean) {
    if (open) {
      setOpened(data)
      setEditName(data.name)
      setEditDesc(data.description)
      setEditModelId(data.modelId)
      setEditPrompt(data.systemPrompt)
      setEditTemp(data.temperature)
      setEditTopP(data.topP)
      setEditMaxTokens(data.maxTokens)
      setEditHighReasoning(data.highReasoning)
    }
    setDialogOpen(open)
    if (open) setModelSearch('')
  }

  function handleDone() {
    data.onFinishEditing(
      {
        name: editName,
        description: editDesc,
        modelId: editModelId,
        systemPrompt: editPrompt,
        temperature: editTemp,
        topP: editTopP,
        maxTokens: editMaxTokens,
        highReasoning: editHighReasoning,
      },
      opened,
    )
    setDialogOpen(false)
  }

  return (
    <>
      <Handle
        type="target"
        position={Position.Left}
        className="moldy-flow-handle moldy-flow-handle-agent"
      />
      <div className="moldy-flow-node nowheel w-72">
        <div className="flex items-center justify-between border-b px-3 py-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            {t('nodes.agent')}
          </span>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={t('editDialog.title')}
            onClick={() => handleOpenChange(true)}
          >
            <PencilIcon className="size-3.5" />
          </Button>
          <DialogShell open={dialogOpen} onOpenChange={handleOpenChange} size="xl" height="tall">
            <DialogShell.Header srOnly title={ts('name')} />
            <div className="min-h-14 p-4 pr-12">
              <Input
                value={editName}
                onChange={(e) => setEditName(e.target.value)}
                aria-label={ts('name')}
                placeholder={ts('name')}
                className="border-transparent bg-transparent px-0 text-base font-semibold hover:border-border focus:border-primary h-auto"
              />
              <Input
                value={editDesc}
                onChange={(e) => setEditDesc(e.target.value)}
                aria-label={ts('description')}
                placeholder={ts('descriptionPlaceholder')}
                className="border-transparent bg-transparent px-0 text-xs text-muted-foreground hover:border-border focus:border-primary h-auto mt-1"
              />
            </div>

            <div className="flex h-[600px] border-t border-border">
              <div className="flex w-1/3 min-w-0 flex-col border-r border-border">
                <div className="flex items-center gap-2 border-b border-border px-3 py-2">
                  <SearchIcon className="size-4 shrink-0 text-muted-foreground" />
                  <input
                    className="h-7 flex-1 border-0 bg-transparent text-sm shadow-none outline-hidden ring-0 placeholder:text-muted-foreground focus:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
                    aria-label={t('editDialog.searchModels')}
                    placeholder={t('editDialog.searchModels')}
                    value={modelSearch}
                    onChange={(e) => setModelSearch(e.target.value)}
                  />
                </div>
                <div className="flex-1 overflow-auto p-1.5">
                  {filteredModels.map((model) => (
                    <button
                      key={model.id}
                      type="button"
                      disabled={ownerOnly.has(model.id)}
                      onClick={() => {
                        if (model.id !== editModelId) setEditHighReasoning(false)
                        setEditModelId(model.id)
                      }}
                      className={`flex w-full items-center gap-2.5 rounded-md px-2.5 py-2.5 text-left text-sm disabled:pointer-events-none disabled:opacity-50 ${
                        editModelId === model.id ? 'bg-muted/60' : 'hover:bg-muted/30'
                      }`}
                    >
                      {editModelId === model.id ? (
                        <CheckIcon className="size-3.5 shrink-0 text-primary-strong-text" />
                      ) : (
                        <span className="size-3.5 shrink-0" />
                      )}
                      <div className="flex size-5 items-center justify-center rounded bg-muted text-xs font-bold text-muted-foreground">
                        {getProviderIcon(model.provider)}
                      </div>
                      <div className="flex min-w-0 flex-1 items-center gap-1.5">
                        <span className="min-w-0 truncate text-xs font-medium">
                          {model.display_name}
                          {ownerOnly.has(model.id) ? (
                            <span className="block text-xs font-normal text-muted-foreground">
                              {tm('ownerOnly')}
                            </span>
                          ) : null}
                        </span>
                        {model.context_window && (
                          <Badge variant="outline" className="shrink-0 text-xs px-1 py-0">
                            {formatContextWindow(model.context_window)}
                          </Badge>
                        )}
                      </div>
                    </button>
                  ))}
                </div>

                <details className="group border-t border-border">
                  <summary className="flex cursor-pointer items-center justify-between px-3 py-2.5 text-xs font-medium text-muted-foreground select-none hover:bg-muted/30">
                    {ts('modelParams')}
                    <ChevronDownIcon className="size-3.5 rotate-180 transition-transform group-open:rotate-0" />
                  </summary>
                  <div className="space-y-3 border-t border-border px-3 py-3">
                    <ModelSamplingSettings
                      model={data.models.find((m) => m.id === editModelId)}
                      fallbacks={data.fallbackIds?.map((id) =>
                        data.models.find((m) => m.id === id),
                      )}
                      highReasoning={editHighReasoning}
                      onHighReasoningChange={setEditHighReasoning}
                      temperature={
                        <div className="space-y-1">
                          <div className="flex items-center justify-between text-xs">
                            <span className="text-muted-foreground">{ts('temperatureLabel')}</span>
                            <span className="font-mono text-xs tabular-nums">
                              {editTemp.toFixed(1)}
                            </span>
                          </div>
                          <input
                            type="range"
                            min="0"
                            max="2"
                            step="0.1"
                            aria-label={ts('temperatureLabel')}
                            value={editTemp}
                            onChange={(e) => setEditTemp(Number(e.target.value))}
                            className="w-full accent-primary"
                          />
                        </div>
                      }
                      topP={
                        <div className="space-y-1">
                          <div className="flex items-center justify-between text-xs">
                            <span className="text-muted-foreground">{ts('topPLabel')}</span>
                            <span className="font-mono text-xs tabular-nums">
                              {editTopP.toFixed(1)}
                            </span>
                          </div>
                          <input
                            type="range"
                            min="0"
                            max="1"
                            step="0.1"
                            aria-label={ts('topPLabel')}
                            value={editTopP}
                            onChange={(e) => setEditTopP(Number(e.target.value))}
                            className="w-full accent-primary"
                          />
                        </div>
                      }
                    />
                    <div className="space-y-1">
                      <div className="flex items-center justify-between text-xs">
                        <span className="text-muted-foreground">{ts('maxTokensLabel')}</span>
                      </div>
                      <Input
                        type="number"
                        min="256"
                        max="32768"
                        step="256"
                        value={editMaxTokens}
                        onChange={(e) => setEditMaxTokens(Number(e.target.value) || 4096)}
                        className="h-7 text-xs"
                      />
                    </div>
                  </div>
                </details>

                <div className="border-t border-border px-3 py-2">
                  <Link
                    href="/settings/models"
                    className="flex w-full items-center justify-center gap-1.5 rounded-md border px-2 py-1.5 text-xs text-muted-foreground hover:bg-muted/50 transition-colors"
                  >
                    {ts('manageModels')}
                    <ExternalLinkIcon className="size-3.5" />
                  </Link>
                </div>
              </div>

              <div className="flex w-2/3 min-w-0 flex-col">
                <div className="relative flex min-h-0 flex-1 flex-col">
                  <div className="min-h-0 flex-1 overflow-auto px-4 py-3">
                    <Textarea
                      value={editPrompt}
                      onChange={(e) => setEditPrompt(e.target.value)}
                      aria-label={ts('systemPrompt')}
                      placeholder={ts('systemPrompt')}
                      className="min-h-full resize-none border-0 p-0 font-mono text-xs shadow-none"
                    />
                  </div>
                  <div className="absolute bottom-3 right-4">
                    <Button size="sm" onClick={handleDone}>
                      <CheckIcon className="size-3.5" />
                      {t('editDialog.done')}
                    </Button>
                  </div>
                </div>
              </div>
            </div>
          </DialogShell>
        </div>
        <div className="space-y-1.5 px-3 py-2.5">
          <p className="text-sm font-semibold truncate">{data.name}</p>
          {data.description && (
            <p className="text-xs text-muted-foreground truncate">{data.description}</p>
          )}
          <p className="text-xs text-muted-foreground">{data.modelName}</p>
          <p className="line-clamp-4 text-xs leading-relaxed text-muted-foreground/80 whitespace-pre-wrap">
            {data.systemPrompt}
          </p>
        </div>
      </div>
      <Handle
        type="source"
        position={Position.Right}
        className="moldy-flow-handle moldy-flow-handle-toolbox"
      />
    </>
  )
}
