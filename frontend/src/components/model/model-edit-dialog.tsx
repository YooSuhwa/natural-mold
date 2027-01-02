'use client'

import { useEffect, useMemo, useState } from 'react'
import { useLocale } from 'next-intl'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { Activity, Loader2, Trash2, Zap } from 'lucide-react'

import { announceHealthResult } from '@/lib/health-check-toast'

import { DialogShell } from '@/components/shared/dialog-shell'
import { FormFooter } from '@/components/shared/form-footer'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Checkbox } from '@/components/ui/checkbox'
import { Separator } from '@/components/ui/separator'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { lifecycleDraftFor, modelLifecycle, ModelLifecycleFields } from './model-lifecycle-fields'
import { ModelSourceBadge } from './model-source-badge'
import { ModelConnectionTest } from './model-connection-test'
import {
  DEFAULT_DIMENSIONS_INPUT,
  ModelKindBadge,
  ModelKindFields,
  modelKindPayload,
  modelKindValid,
} from './model-kind-fields'
import { RankingsSection } from './model-rankings'
import { StatusChip } from '@/components/shared/status-chip'
import { HealthHistoryChart } from '@/components/shared/health-history-chart'
import { perMillionToTokenPrice, tokenPriceToPerMillion } from './model-format'
import { useDeleteModel, useUpdateModel } from '@/lib/hooks/use-models'
import { useCredentials, useCredentialTypes } from '@/lib/hooks/use-credentials'
import { useModelHealth, useRunHealthCheck } from '@/lib/hooks/use-health'
import {
  credentialDefinition,
  filterLlmCredentials,
  resolveCredentialForModel,
} from '@/lib/utils/credential-resolution'
import { formatDisplayDateTime } from '@/lib/utils/display-format'
import { ApiError } from '@/lib/api/client'
import type { Model, ModelKind } from '@/lib/types/model'

interface ModelEditDialogProps {
  model: Model | null
  models?: readonly Model[]
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function ModelEditDialog({ model, models = [], open, onOpenChange }: ModelEditDialogProps) {
  const t = useTranslations('model')
  const te = useTranslations('model.editDialog')
  const update = useUpdateModel()
  const remove = useDeleteModel()
  const { data: credentials } = useCredentials()
  const { data: definitions } = useCredentialTypes()

  const [displayName, setDisplayName] = useState('')
  const [kind, setKind] = useState<ModelKind>('chat')
  const [dimensions, setDimensions] = useState(DEFAULT_DIMENSIONS_INPUT)
  const [inputPriceM, setInputPriceM] = useState<string>('')
  const [outputPriceM, setOutputPriceM] = useState<string>('')
  const [lifecycleDraft, setLifecycleDraft] = useState(() => lifecycleDraftFor(model))
  const [contextWindow, setContextWindow] = useState<string>('')
  const [maxOutputTokens, setMaxOutputTokens] = useState<string>('')
  const [image, setImage] = useState(false)
  const [supportsVision, setSupportsVision] = useState<boolean | null>(null)
  const [supportsTools, setSupportsTools] = useState<boolean | null>(null)
  const [supportsReasoning, setSupportsReasoning] = useState<boolean | null>(null)
  const [isDefault, setIsDefault] = useState(false)
  const [isVisible, setIsVisible] = useState(true)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [testCredId, setTestCredId] = useState<string>('')
  const [testOpen, setTestOpen] = useState(false)

  const definition = credentialDefinition(model?.provider ?? '')
  const llmCredentials = useMemo(() => {
    if (!credentials || !definitions) return []
    const llmKeys = new Set(definitions.filter((d) => d.category === 'llm').map((d) => d.key))
    return credentials.filter(
      (c) => llmKeys.has(c.definition_key) && c.definition_key === definition,
    )
  }, [credentials, definitions, definition])

  const effectiveTestCredId =
    llmCredentials.find((c) => c.id === testCredId)?.id ??
    (definition === 'openai_compatible' ? '' : (llmCredentials[0]?.id ?? ''))

  /* eslint-disable react-hooks/set-state-in-effect */
  useEffect(() => {
    if (!model) return
    setDisplayName(model.display_name)
    setKind(model.kind)
    setDimensions(
      model.embedding_dimensions === null
        ? DEFAULT_DIMENSIONS_INPUT
        : String(model.embedding_dimensions),
    )
    const ip = tokenPriceToPerMillion(model.cost_per_input_token)
    const op = tokenPriceToPerMillion(model.cost_per_output_token)
    setInputPriceM(ip === '' ? '' : String(ip))
    setOutputPriceM(op === '' ? '' : String(op))
    setLifecycleDraft(lifecycleDraftFor(model))
    setContextWindow(model.context_window === null ? '' : String(model.context_window))
    setMaxOutputTokens(model.max_output_tokens === null ? '' : String(model.max_output_tokens))
    setImage(Boolean(model.output_modalities?.includes('image')))
    setSupportsVision(model.supports_vision)
    setSupportsTools(model.supports_function_calling)
    setSupportsReasoning(model.supports_reasoning)
    setIsDefault(model.is_default)
    setIsVisible(model.is_visible)
    setConfirmDelete(false)
    setTestOpen(false)
    setTestCredId('')
  }, [model])
  /* eslint-enable react-hooks/set-state-in-effect */

  if (!model) return null

  const isEmbedding = kind === 'embedding'
  const lifecycle = modelLifecycle(model.id, models, kind, lifecycleDraft)
  const valid = modelKindValid(kind, dimensions) && lifecycle.valid

  async function handleSave() {
    if (!model || !valid) return
    try {
      await update.mutateAsync({
        id: model.id,
        version: model.version,
        data: {
          display_name: displayName.trim() || model.display_name,
          cost_per_input_token: perMillionToTokenPrice(inputPriceM),
          cost_per_output_token: perMillionToTokenPrice(outputPriceM),
          ...lifecycle.payload,
          context_window: contextWindow ? Number(contextWindow) : null,
          max_output_tokens: maxOutputTokens ? Number(maxOutputTokens) : null,
          ...(image !== Boolean(model.output_modalities?.includes('image'))
            ? {
                output_modalities: image
                  ? [...(model.output_modalities ?? []), 'image']
                  : model.output_modalities?.filter((m) => m !== 'image'),
              }
            : {}),
          supports_vision: supportsVision,
          supports_function_calling: supportsTools,
          supports_reasoning: supportsReasoning,
          ...modelKindPayload(kind, dimensions),
          is_default: isEmbedding ? false : isDefault,
          is_visible: isVisible,
        },
      })
      toast.success(te('toast.updated'))
      onOpenChange(false)
    } catch (e) {
      if (e instanceof ApiError && e.code === 'stale_version') {
        toast.error(te('toast.stale'))
        onOpenChange(false)
        return
      }
      if (e instanceof ApiError && e.status === 409 && kind !== model.kind) {
        toast.error(te('toast.kindInUse'))
        return
      }
      toast.error(e instanceof Error ? e.message : te('toast.saveFailed'))
    }
  }

  async function handleDelete() {
    if (!model) return
    try {
      await remove.mutateAsync(model.id)
      toast.success(te('toast.deleted'))
      onOpenChange(false)
    } catch (e) {
      const err = e as { status?: number; message?: string }
      if (err.status === 409) {
        toast.error(te('toast.deleteInUse'))
      } else {
        toast.error(err.message ?? te('toast.deleteFailed'))
      }
    }
  }

  return (
    <DialogShell open={open} onOpenChange={onOpenChange} size="md" height="fixed">
      <DialogShell.Header
        title={
          <span className="flex items-center gap-2">
            {model.display_name}
            <ModelSourceBadge source={model.source} />
            <ModelKindBadge kind={model.kind} dimensions={model.embedding_dimensions} />
          </span>
        }
        description={
          <span className="font-mono text-xs">
            {model.provider} · {model.model_name}
          </span>
        }
      />
      <DialogShell.Body className="flex flex-col">
        <Tabs defaultValue="info" className="flex min-h-0 w-full flex-1 flex-col">
          <TabsList>
            <TabsTrigger value="info">{te('tabs.info')}</TabsTrigger>
            <TabsTrigger value="health" data-testid="health-tab">
              {te('tabs.health')}
            </TabsTrigger>
          </TabsList>

          <TabsContent value="info" className="flex-1 space-y-4 overflow-y-auto pt-3">
            <RankingsSection
              rankings={model.rankings}
              emptyHint={model.source === 'manual' ? te('customIdBenchmarkHint') : undefined}
            />

            <>
              <div className="flex items-center justify-between gap-2 rounded-md border bg-muted/30 p-2">
                <span className="text-xs text-muted-foreground">{te('testHint')}</span>
                {!testOpen ? (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setTestOpen(true)}
                    disabled={llmCredentials.length === 0}
                    data-testid="edit-test-button"
                  >
                    <Zap className="size-3.5" /> {te('testConnection')}
                  </Button>
                ) : (
                  <Button variant="ghost" size="sm" onClick={() => setTestOpen(false)}>
                    {te('hideTest')}
                  </Button>
                )}
              </div>

              {testOpen && llmCredentials.length > 0 && (
                <div className="space-y-2">
                  <Select value={effectiveTestCredId} onValueChange={(v) => v && setTestCredId(v)}>
                    <SelectTrigger className="w-full">
                      <SelectValue placeholder={te('selectCredential')}>
                        {(selected) =>
                          llmCredentials.find((c) => c.id === selected)?.name ??
                          te('selectCredential')
                        }
                      </SelectValue>
                    </SelectTrigger>
                    <SelectContent>
                      {llmCredentials.map((c) => (
                        <SelectItem key={c.id} value={c.id}>
                          {c.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  {effectiveTestCredId && (
                    <ModelConnectionTest
                      key={`${model.id}-${effectiveTestCredId}`}
                      mode="registered"
                      modelId={model.id}
                      credentialId={effectiveTestCredId}
                      modelLabel={model.display_name}
                      autoStart
                    />
                  )}
                </div>
              )}
            </>

            <div className="space-y-4">
              <ModelKindFields
                idPrefix="e"
                kind={kind}
                dimensions={dimensions}
                onKindChange={setKind}
                onDimensionsChange={setDimensions}
              />
              <div className="space-y-1.5">
                <label htmlFor="e-display" className="text-xs font-medium">
                  {te('fields.displayName')}
                </label>
                <Input
                  id="e-display"
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                />
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <label htmlFor="e-input-price" className="text-xs font-medium">
                    {te('fields.inputPrice')}
                  </label>
                  <Input
                    id="e-input-price"
                    type="number"
                    step="0.01"
                    min="0"
                    value={inputPriceM}
                    onChange={(e) => setInputPriceM(e.target.value)}
                  />
                </div>
                <div className="space-y-1.5">
                  <label htmlFor="e-output-price" className="text-xs font-medium">
                    {te('fields.outputPrice')}
                  </label>
                  <Input
                    id="e-output-price"
                    type="number"
                    step="0.01"
                    min="0"
                    value={outputPriceM}
                    onChange={(e) => setOutputPriceM(e.target.value)}
                  />
                </div>
              </div>

              <ModelLifecycleFields {...lifecycle.fields} onChange={setLifecycleDraft} />

              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <label htmlFor="e-context" className="text-xs font-medium">
                    {te('fields.contextWindow')}
                  </label>
                  <Input
                    id="e-context"
                    type="number"
                    step="1024"
                    min="0"
                    aria-describedby={isEmbedding ? undefined : 'e-context-hint'}
                    value={contextWindow}
                    onChange={(e) => setContextWindow(e.target.value)}
                  />
                  {!isEmbedding && (
                    <p id="e-context-hint" className="text-xs text-muted-foreground">
                      {te('fields.contextWindowHint')}
                    </p>
                  )}
                </div>
                <div className="space-y-1.5">
                  <label htmlFor="e-max-out" className="text-xs font-medium">
                    {te('fields.maxOutputTokens')}
                  </label>
                  <Input
                    id="e-max-out"
                    type="number"
                    step="256"
                    min="0"
                    value={maxOutputTokens}
                    onChange={(e) => setMaxOutputTokens(e.target.value)}
                  />
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3">
                {!isEmbedding && (
                  <Toggle
                    id="e-image"
                    label={t('connection.output')}
                    checked={image}
                    onChange={setImage}
                  />
                )}
                <Toggle
                  id="e-vision"
                  label={te('fields.vision')}
                  checked={supportsVision ?? true}
                  onChange={setSupportsVision}
                />
                <Toggle
                  id="e-tools"
                  label={te('fields.functionCalling')}
                  checked={supportsTools ?? true}
                  onChange={setSupportsTools}
                />
                <Toggle
                  id="e-reasoning"
                  label={te('fields.reasoning')}
                  checked={supportsReasoning ?? true}
                  onChange={setSupportsReasoning}
                />
                <Toggle
                  id="e-default"
                  label={te('fields.setDefault')}
                  checked={isEmbedding ? false : isDefault}
                  disabled={isEmbedding}
                  onChange={setIsDefault}
                />
                <Toggle
                  id="e-visible"
                  label={t('visibleToUsers')}
                  checked={isVisible}
                  onChange={setIsVisible}
                />
              </div>
              {isEmbedding ? (
                <p className="text-xs text-muted-foreground">{t('kind.defaultDisabled')}</p>
              ) : null}

              <Separator />

              <div className="flex items-center justify-between text-xs text-muted-foreground">
                {model.agent_count_scope === 'company' && (
                  <span>{te('usage', { count: model.agent_count })}</span>
                )}
                {!confirmDelete ? (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setConfirmDelete(true)}
                    className="text-destructive hover:text-destructive"
                  >
                    <Trash2 className="size-3.5" />
                    {te('delete')}
                  </Button>
                ) : (
                  <div className="flex items-center gap-2">
                    <span className="text-destructive">{te('deleteConfirm')}</span>
                    <Button size="sm" variant="outline" onClick={() => setConfirmDelete(false)}>
                      {te('cancel')}
                    </Button>
                    <Button
                      size="sm"
                      variant="destructive"
                      onClick={handleDelete}
                      disabled={remove.isPending}
                    >
                      {te('confirm')}
                    </Button>
                  </div>
                )}
              </div>
            </div>
          </TabsContent>

          <TabsContent value="health" className="flex-1 space-y-3 overflow-y-auto pt-3">
            <ModelHealthPanel
              modelId={model.id}
              provider={model.provider}
              defaultCredentialId={model.default_credential_id}
            />
          </TabsContent>
        </Tabs>
      </DialogShell.Body>
      <DialogShell.Footer>
        <FormFooter
          onCancel={() => onOpenChange(false)}
          onSubmit={handleSave}
          submitLabel={te('save')}
          pending={update.isPending}
          disabled={!valid}
        />
      </DialogShell.Footer>
    </DialogShell>
  )
}

function ModelHealthPanel({
  modelId,
  provider,
  defaultCredentialId,
}: {
  modelId: string
  provider: string
  defaultCredentialId: string | null
}) {
  const locale = useLocale()

  const t = useTranslations('model.editDialog')
  const { data: healthEntries } = useModelHealth()
  const { data: credentials } = useCredentials()
  const runHealthCheck = useRunHealthCheck()

  const llmCredentials = useMemo(
    () =>
      filterLlmCredentials(credentials).filter(
        (c) => c.definition_key === credentialDefinition(provider),
      ),
    [credentials, provider],
  )
  const matchedDefault = useMemo(
    () =>
      resolveCredentialForModel(
        { default_credential_id: defaultCredentialId, provider },
        llmCredentials,
      ) ?? '',
    [llmCredentials, provider, defaultCredentialId],
  )
  const [override, setOverride] = useState<string>('')
  const credentialId = llmCredentials.find((c) => c.id === override)?.id ?? matchedDefault

  const latest = useMemo(
    () => (healthEntries ?? []).find((h) => h.target_id === modelId),
    [healthEntries, modelId],
  )

  async function handleCheck() {
    if (!credentialId) {
      toast.error(t('toast.noCredential'))
      return
    }
    try {
      const result = await runHealthCheck.mutateAsync({
        targetKind: 'model',
        targetId: modelId,
        credentialId,
      })
      announceHealthResult(result)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : t('toast.healthCheckFailed'))
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border bg-muted/30 p-3">
        <div className="min-w-0 flex-1 space-y-1">
          <p className="text-xs font-semibold">{t('health.latestProbe')}</p>
          {latest?.status && latest.checked_at ? (
            <div className="flex flex-wrap items-center gap-2">
              <StatusChip variant={latest.status} />
              {typeof latest.latency_ms === 'number' && (
                <span className="text-xs text-muted-foreground">{latest.latency_ms} ms</span>
              )}
              <span className="text-xs text-muted-foreground">
                {formatDisplayDateTime(latest.checked_at, { locale })}
              </span>
            </div>
          ) : (
            <p className="text-xs text-muted-foreground">{t('health.empty')}</p>
          )}
          {latest?.error_message && (
            <p className="line-clamp-2 break-words text-xs text-destructive">
              {latest.error_kind}: {latest.error_message}
            </p>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Select value={credentialId} onValueChange={(v) => setOverride(v ?? '')}>
            <SelectTrigger size="sm" className="w-48">
              <SelectValue placeholder={t('selectCredential')}>
                {(selected) =>
                  llmCredentials.find((c) => c.id === selected)?.name ?? t('selectCredential')
                }
              </SelectValue>
            </SelectTrigger>
            <SelectContent>
              {llmCredentials.map((c) => (
                <SelectItem key={c.id} value={c.id}>
                  {c.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button
            size="sm"
            variant="outline"
            onClick={handleCheck}
            disabled={runHealthCheck.isPending || !credentialId}
            data-testid="health-check-now"
          >
            {runHealthCheck.isPending ? (
              <Loader2 className="size-3.5 animate-spin" />
            ) : (
              <Activity className="size-3.5" />
            )}
            {t('health.checkNow')}
          </Button>
        </div>
      </div>

      <HealthHistoryChart targetKind="model" targetId={modelId} />
    </div>
  )
}

function Toggle({
  id,
  label,
  checked,
  disabled,
  onChange,
}: {
  id: string
  label: string
  checked: boolean
  disabled?: boolean
  onChange: (next: boolean) => void
}) {
  return (
    <label
      htmlFor={id}
      className={`inline-flex items-center gap-2 rounded-md border px-3 py-2 text-sm ${
        disabled ? 'opacity-60' : ''
      }`}
    >
      <Checkbox
        id={id}
        checked={checked}
        disabled={disabled}
        onCheckedChange={(next) => onChange(Boolean(next))}
      />
      {label}
    </label>
  )
}
