'use client'

import { useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { ModelRouteState, ResetModelHealth } from '@/components/model/model-route-state'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { DialogShell } from '@/components/shared/dialog-shell'
import { FormFieldShell } from '@/components/shared/form-field-shell'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Switch } from '@/components/ui/switch'
import { useOrgErrorMessage } from '@/features/organizations/lib/error-message'
import { useTenantModelRoutes } from '@/lib/hooks/use-tenant-catalog'
import type { TenantCredential, TenantModel, TenantModelRouteInput } from '@/lib/types/tenant-admin'

interface Props {
  tenantId: string
  model: TenantModel
  credentials: TenantCredential[]
  onClose: () => void
}

interface Row {
  key: string
  credential_id: string
  base_url: string
  priority: number
  enabled: boolean
}

const MAX_PRIORITY = 2147483647

export function CompanyModelRoutesDialog({ tenantId, model, credentials, onClose }: Props) {
  const t = useTranslations('orgAdmin.companySettings.models.routes')
  const errorMessage = useOrgErrorMessage()
  const { query, save } = useTenantModelRoutes(tenantId, model.id)
  const data = query.data
  const [draft, setDraft] = useState<{ rows: Row[]; version: string } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const newKey = useRef(0)
  const definition = model.provider === 'google' ? 'google_genai' : model.provider
  const keys = credentials.filter(
    (key) => key.status === 'active' && key.definition_key === definition,
  )
  const rows: Row[] =
    draft?.rows ??
    data?.items.map((item) => ({
      key: item.id,
      credential_id: item.credential_id,
      base_url: item.base_url ?? '',
      priority: item.priority,
      enabled: item.enabled,
    })) ??
    []
  const items: TenantModelRouteInput[] = rows.map((row) => ({
    provider: model.provider,
    model_name: model.model_name,
    credential_id: row.credential_id,
    base_url: row.base_url.trim().replace(/\/+$/, '') || null,
    priority: row.priority,
    enabled: row.enabled,
  }))
  const stale = draft !== null && draft.version !== data?.updated_at
  const duplicate =
    new Set(items.map((item) => JSON.stringify([item.credential_id, item.base_url]))).size !==
    items.length
  const valid = items.every(
    (item) =>
      keys.some((key) => key.id === item.credential_id) &&
      Number.isInteger(item.priority) &&
      item.priority >= 0 &&
      item.priority <= MAX_PRIORITY &&
      (model.provider !== 'openai_compatible' || !!item.base_url),
  )
  function edit(next: Row[]) {
    if (!data) return
    setError(null)
    setDraft({ rows: next, version: draft?.version ?? data.updated_at })
  }
  function add() {
    const credential =
      keys.find((key) => !rows.some((row) => row.credential_id === key.id)) ?? keys[0]
    if (!credential) return
    const priority = Math.min(
      MAX_PRIORITY,
      Math.max(0, ...rows.map((row) => row.priority || 0)) + 1,
    )
    edit([
      ...rows,
      {
        key: 'new-' + newKey.current++,
        credential_id: credential.id,
        base_url: model.base_url ?? '',
        priority,
        enabled: true,
      },
    ])
  }
  function submit() {
    if (!draft || stale || duplicate || !valid) return
    save.mutate(
      { items, version: draft.version },
      {
        onSuccess: () => {
          toast.success(t('saved'))
          onClose()
        },
        onError: (err) => setError(errorMessage(err)),
      },
    )
  }
  return (
    <DialogShell
      open
      onOpenChange={(open) => (open || save.isPending ? undefined : onClose())}
      size="lg"
      height="auto"
    >
      <DialogShell.Header
        title={t('title', { name: model.display_name })}
        description={t('description')}
      />
      <DialogShell.Body className="space-y-3">
        {query.isLoading ? (
          <Skeleton className="h-32 w-full" />
        ) : !data ? (
          <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
        ) : (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="break-all text-sm">
                {model.provider} / {model.model_name}
              </span>
              {data.health.live_state !== 'closed' ? (
                <div className="flex items-center gap-3">
                  {!data.items.length ? <ModelRouteState state={data.health} /> : null}
                  <ResetModelHealth
                    tenantId={tenantId}
                    modelId={model.id}
                    version={data.health_version}
                  />
                </div>
              ) : null}
            </div>
            {!rows.length ? (
              <p className="text-sm text-muted-foreground">{t('empty')}</p>
            ) : !rows.some((row) => row.enabled) ? (
              <p className="text-sm text-muted-foreground">{t('disabled')}</p>
            ) : null}
            {rows.map((row) => {
              const update = (values: Partial<Row>) =>
                edit(rows.map((item) => (item.key === row.key ? { ...item, ...values } : item)))
              const saved = data.items.find(
                (item) =>
                  item.id === row.key &&
                  row.credential_id === item.credential_id &&
                  row.base_url === (item.base_url ?? ''),
              )
              const id = 'model-route-' + row.key
              return (
                <fieldset
                  key={row.key}
                  disabled={save.isPending || stale}
                  className="min-w-0 rounded-lg border border-border p-3"
                >
                  <div className="grid min-w-0 grid-cols-1 items-end gap-3 sm:grid-cols-3">
                    <FormFieldShell
                      id={id + '-key'}
                      label={t('credential')}
                      className="min-w-0 sm:col-span-2"
                      required
                    >
                      <Select
                        value={row.credential_id}
                        onValueChange={(value) => value && update({ credential_id: value })}
                      >
                        <SelectTrigger id={id + '-key'} className="w-full">
                          <span className="truncate">
                            {keys.find((key) => key.id === row.credential_id)?.name ?? t('unknown')}
                          </span>
                        </SelectTrigger>
                        <SelectContent>
                          {keys.map((key) => (
                            <SelectItem key={key.id} value={key.id}>
                              {key.name}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </FormFieldShell>
                    <FormFieldShell id={id + '-priority'} label={t('priority')} required>
                      <Input
                        id={id + '-priority'}
                        type="number"
                        min={0}
                        max={MAX_PRIORITY}
                        step={1}
                        value={Number.isNaN(row.priority) ? '' : row.priority}
                        onChange={(event) => update({ priority: event.target.valueAsNumber })}
                      />
                    </FormFieldShell>
                    <div className="col-span-full min-w-0">
                      <FormFieldShell
                        id={id + '-url'}
                        label={t('address')}
                        required={model.provider === 'openai_compatible'}
                      >
                        <Input
                          id={id + '-url'}
                          type="url"
                          value={row.base_url}
                          maxLength={500}
                          placeholder={
                            model.provider === 'openai_compatible' ? 'https://' : t('optional')
                          }
                          onChange={(event) => update({ base_url: event.target.value })}
                        />
                      </FormFieldShell>
                    </div>
                  </div>
                  <div className="mt-3 flex flex-wrap items-center gap-3">
                    <label className="flex items-center gap-2">
                      <Switch
                        checked={row.enabled}
                        onCheckedChange={(enabled) => update({ enabled })}
                      />
                      {t('enabled')}
                    </label>
                    {saved ? <ModelRouteState state={saved} /> : null}
                    <Button
                      size="sm"
                      variant="ghost"
                      className="ml-auto"
                      onClick={() => edit(rows.filter((item) => item.key !== row.key))}
                    >
                      {t('remove')}
                    </Button>
                  </div>
                </fieldset>
              )
            })}
            {keys.length ? (
              <Button
                variant="outline"
                size="sm"
                disabled={save.isPending || stale || rows.length >= 100}
                onClick={add}
              >
                {t('add')}
              </Button>
            ) : (
              <p className="text-sm text-muted-foreground">{t('missing')}</p>
            )}
            {duplicate ? (
              <p role="alert" className="text-sm text-destructive">
                {t('duplicate')}
              </p>
            ) : null}
            {stale ? (
              <div role="alert" className="flex flex-wrap items-center gap-2 text-sm">
                {t('stale')}
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    setDraft(null)
                    setError(null)
                  }}
                >
                  {t('reload')}
                </Button>
              </div>
            ) : null}
            {error ? (
              <p role="alert" className="text-sm text-destructive">
                {error}
              </p>
            ) : null}
          </>
        )}
      </DialogShell.Body>
      <DialogShell.Footer>
        <Button variant="outline" onClick={onClose} disabled={save.isPending}>
          {t('cancel')}
        </Button>
        <Button
          disabled={!draft || save.isPending || stale || duplicate || !valid}
          onClick={submit}
        >
          {t('save')}
        </Button>
      </DialogShell.Footer>
    </DialogShell>
  )
}
