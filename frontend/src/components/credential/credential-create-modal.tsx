'use client'
import { ImageModelPicker } from '@/components/model/image-model-picker'

import { useMemo, useState, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { ArrowLeft } from 'lucide-react'

import { DialogShell } from '@/components/shared/dialog-shell'
import { FormFooter } from '@/components/shared/form-footer'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { SearchInput } from '@/components/shared/search-input'
import { DomainIconTile } from '@/components/shared/icon'
import { EmptyState } from '@/components/shared/empty-state'
import { Card } from '@/components/ui/card'
import { DynamicFieldsForm, validateFields } from '@/components/shared/dynamic-fields-form'
import { PersonalAccountBadge } from './personal-account-badge'
import { CredentialExpiryField } from './credential-expiry-field'
import { CredentialTestButton } from './credential-test-button'
import { useCredentialTypes } from '@/lib/hooks/use-credentials'
import { useCreateCredential, useCreateSystemCredential } from '@/lib/hooks/use-credentials'
import { openOAuthPopup, useOAuthAuthorize } from '@/lib/hooks/use-oauth-completion'
import type { CredentialDefinition, FieldDef } from '@/lib/types/credential'

interface CredentialCreateModalProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  presetDefinitionKey?: string
  initialName?: string
  initialData?: Record<string, unknown>
  onCreated?: (
    credentialId: string,
    options?: { oauthStarted: boolean; popup: Window | null },
  ) => void
  chatOnly?: boolean
  authorizeOAuth?: boolean
  canContinue?: () => boolean
  mode?: 'user' | 'system'
  notice?: ReactNode
}

export function CredentialCreateModal({
  open,
  onOpenChange,
  presetDefinitionKey,
  initialName,
  initialData,
  onCreated,
  chatOnly = false,
  authorizeOAuth = false,
  canContinue,
  mode = 'user',
  notice,
}: CredentialCreateModalProps) {
  const t = useTranslations('credentials.create')
  const tValidation = useTranslations('shared.validation')
  const tc = useTranslations('common')
  const { data: definitions } = useCredentialTypes()
  const createUser = useCreateCredential()
  const createSystem = useCreateSystemCredential()
  const create = mode === 'system' ? createSystem : createUser
  const { authorize } = useOAuthAuthorize()

  const [definitionKey, setDefinitionKey] = useState<string | null>(presetDefinitionKey ?? null)
  const [name, setName] = useState(initialName ?? '')
  const [data, setData] = useState<Record<string, unknown>>(initialData ?? {})
  const [expiresOn, setExpiresOn] = useState('')
  const [search, setSearch] = useState('')

  function reset() {
    setDefinitionKey(presetDefinitionKey ?? null)
    setName(initialName ?? '')
    setData(initialData ?? {})
    setExpiresOn('')
    setSearch('')
  }

  function handleClose(next: boolean) {
    if (!next) reset()
    onOpenChange(next)
  }

  const definition = useMemo<CredentialDefinition | null>(() => {
    if (!definitions || !definitionKey) return null
    return definitions.find((d) => d.key === definitionKey) ?? null
  }, [definitions, definitionKey])

  const filteredDefinitions = useMemo(() => {
    if (!definitions) return []
    const q = search.trim().toLowerCase()
    if (!q) return definitions
    return definitions.filter(
      (d) =>
        d.display_name.toLowerCase().includes(q) ||
        d.key.toLowerCase().includes(q) ||
        d.category.toLowerCase().includes(q),
    )
  }, [definitions, search])

  const errors = useMemo(() => {
    if (!definition) return {}
    return validateFields(definition.properties, data, tValidation)
  }, [definition, data, tValidation])

  const canSubmit =
    definition !== null && name.trim().length > 0 && Object.keys(errors).length === 0

  async function handleSubmit() {
    if (!definition || !canSubmit || canContinue?.() === false) return
    const popup = authorizeOAuth && definition.has_oauth ? openOAuthPopup() : null
    try {
      const cred = await create.mutateAsync({
        definition_key: definition.key,
        name: name.trim(),
        data,
        is_shared: false,
        ...(!definition.has_oauth && expiresOn ? { expires_on: expiresOn } : {}),
      })
      if (canContinue?.() === false) return
      toast.success(t('toast.saved'))
      let oauthStarted = false
      if (authorizeOAuth && definition.has_oauth) {
        const result = await authorize(cred.id, popup, canContinue)
        if (canContinue?.() === false) return
        oauthStarted = result === 'started'
        if (!oauthStarted) {
          toast.error(
            t(result === 'blocked' ? 'toast.oauthPopupBlocked' : 'toast.oauthStartFailed'),
          )
        }
      }
      onCreated?.(cred.id, { oauthStarted, popup: oauthStarted ? popup : null })
      handleClose(false)
    } catch (e) {
      if (canContinue?.() === false) return
      popup?.close()
      const msg = e instanceof Error ? e.message : t('toast.saveFailed')
      toast.error(msg)
    }
  }

  return (
    <DialogShell open={open} onOpenChange={handleClose} size="lg" height="fixed">
      <DialogShell.Header
        title={definition ? t('titleWithType', { type: definition.display_name }) : t('title')}
        description={definition ? t('description.form') : t('description.catalog')}
      />
      <DialogShell.Body>
        {!definition ? (
          <div className="space-y-3">
            <SearchInput
              placeholder={t('searchPlaceholder')}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            {filteredDefinitions.length === 0 ? (
              <EmptyState iconId="search" title={t('emptyDefinitions')} className="p-6" />
            ) : (
              <div
                role="list"
                className="grid max-h-[40vh] gap-2 overflow-auto pr-1 sm:grid-cols-2"
              >
                {filteredDefinitions.map((d) => (
                  <button
                    key={d.key}
                    type="button"
                    role="listitem"
                    onClick={() => {
                      setDefinitionKey(d.key)
                      setName(d.display_name)
                    }}
                    className="flex items-center gap-3 rounded-lg border p-3 text-left transition-colors hover:border-primary/40 hover:bg-muted/40"
                  >
                    <DomainIconTile
                      iconId={d.icon_id ?? d.key}
                      fallback="credential"
                      className="size-9"
                      iconClassName="size-5"
                    />
                    <div className="min-w-0">
                      <p className="flex items-center gap-1.5 text-sm font-medium">
                        <span className="truncate">{d.display_name}</span>
                        <PersonalAccountBadge personal={d.personal} />
                      </p>
                      <p className="truncate text-xs text-muted-foreground">{d.category}</p>
                    </div>
                  </button>
                ))}
              </div>
            )}
          </div>
        ) : (
          <div className="space-y-4">
            <div className="flex items-center gap-2">
              {!presetDefinitionKey && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    setDefinitionKey(null)
                    setExpiresOn('')
                    setName('')
                    setData({})
                  }}
                >
                  <ArrowLeft className="size-4" /> {t('back')}
                </Button>
              )}
              <Card className="flex-1 px-3 py-2 flex items-center gap-2">
                <DomainIconTile
                  iconId={definition.icon_id ?? definition.key}
                  fallback="credential"
                  className="size-8"
                  iconClassName="size-4"
                />
                <span className="text-sm font-medium">{definition.display_name}</span>
              </Card>
            </div>

            <div className="space-y-1.5">
              <label htmlFor="cred-name" className="text-xs font-medium">
                {t('name')}
              </label>
              <Input
                id="cred-name"
                value={name}
                placeholder={t('namePlaceholder')}
                onChange={(e) => setName(e.target.value)}
              />
            </div>

            {!definition.has_oauth ? (
              <CredentialExpiryField value={expiresOn} onChange={setExpiresOn} />
            ) : null}
            {notice ? (
              <p role="note" className="text-xs text-muted-foreground break-keep">
                {notice}
              </p>
            ) : null}

            {!chatOnly && definition.key === 'openai_compatible' && (
              <ImageModelPicker value={data} onChange={setData} />
            )}
            <DynamicFieldsForm
              fields={
                chatOnly && definition.key === 'openai_compatible'
                  ? definition.properties.filter((field) => field.name !== 'image_model')
                  : (definition.properties as FieldDef[])
              }
              value={data}
              onChange={setData}
              errors={errors}
            />
          </div>
        )}
      </DialogShell.Body>
      <DialogShell.Footer>
        {definition ? (
          <FormFooter
            onCancel={() => handleClose(false)}
            onSubmit={handleSubmit}
            submitLabel={t('save')}
            pending={create.isPending}
            disabled={!canSubmit}
            extraActions={
              definition.has_test ? (
                <CredentialTestButton
                  preview={{ definition_key: definition.key, data }}
                  variant="outline"
                  size="default"
                />
              ) : undefined
            }
          />
        ) : (
          <Button variant="outline" onClick={() => handleClose(false)}>
            {tc('cancel')}
          </Button>
        )}
      </DialogShell.Footer>
    </DialogShell>
  )
}
