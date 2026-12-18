'use client'

import { useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { PlusIcon } from 'lucide-react'
import { toast } from 'sonner'

import { CredentialCreateModal } from '@/components/credential/credential-create-modal'
import { CredentialPicker } from '@/components/credential/credential-picker'
import { StatusChip } from '@/components/shared/status-chip'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { useCredentials } from '@/lib/hooks/use-credentials'
import {
  skillKeyUsable,
  useDeleteSkillCredentialBinding,
  useSetSkillCredentialBinding,
  useSkillCredentialBindings,
  useSkillCredentialRequirements,
  useSkillRunKeys,
} from '@/lib/hooks/use-skill-credential-bindings'
import type { CredentialRequirement } from '@/lib/types/marketplace'

export function SkillCredentialBindingsPanel({
  skillId,
  emptyFallback = null,
  onBindingSave,
  allowCreate = false,
  createNotice,
  usableOnly = false,
  showIntro = true,
  agentId,
}: {
  readonly skillId: string
  readonly emptyFallback?: ReactNode
  readonly onBindingSave?: (saved: Promise<boolean>) => void
  readonly allowCreate?: boolean
  readonly createNotice?: ReactNode
  readonly usableOnly?: boolean
  readonly showIntro?: boolean
  readonly agentId?: string | null
}) {
  const t = useTranslations('skill.detailDialog')
  const {
    data: requirements,
    isLoading: requirementsLoading,
    isError: requirementsFailed,
    refetch: reloadRequirements,
  } = useSkillCredentialRequirements(skillId)
  const {
    data: bindings,
    isLoading: bindingsLoading,
    isError: bindingsFailed,
    refetch: reloadBindings,
  } = useSkillCredentialBindings(skillId)
  const { data: credentials } = useCredentials(usableOnly)
  const { data: runKeys } = useSkillRunKeys(skillId, usableOnly ? agentId : null)
  const runKeyByKey = useMemo(
    () => new Map((runKeys?.keys ?? []).map((key) => [key.requirement_key, key])),
    [runKeys],
  )
  const setBinding = useSetSkillCredentialBinding(skillId)
  const deleteBinding = useDeleteSkillCredentialBinding(skillId)
  const [creating, setCreating] = useState<CredentialRequirement | null>(null)

  const bindingByKey = useMemo(() => {
    const map = new Map<string, string>()
    bindings?.forEach((binding) => {
      map.set(binding.requirement_key, binding.credential_id)
    })
    return map
  }, [bindings])
  const credentialById = useMemo(
    () => new Map((credentials ?? []).map((credential) => [credential.id, credential])),
    [credentials],
  )

  const loading = requirementsLoading || bindingsLoading
  const pending = setBinding.isPending || deleteBinding.isPending
  const requirementItems = (requirements ?? []).filter(
    (requirement) =>
      !usableOnly || (requirement.scope === 'user' && requirement.injection === 'env'),
  )
  const requiredItems = requirementItems.filter((requirement) => requirement.required)
  const connected = (requirement: CredentialRequirement): boolean | null => {
    const runKey = runKeyByKey.get(requirement.key)
    if (runKey?.source === 'agent') return runKey.credential_id !== null
    const credentialId = bindingByKey.get(requirement.key)
    if (!credentialId) return false
    if (!usableOnly) return true
    if (credentials === undefined) return null
    return skillKeyUsable(credentialById.get(credentialId), requirement)
  }
  const missingRequiredItems = requiredItems.filter(
    (requirement) => connected(requirement) === false,
  )
  const requiredKnown = requiredItems.every((requirement) => connected(requirement) !== null)

  async function handleCredentialChange(requirementKey: string, credentialId: string | null) {
    try {
      if (credentialId) {
        const saving = setBinding.mutateAsync({ requirementKey, credentialId })
        onBindingSave?.(
          saving.then(
            () => true,
            () => false,
          ),
        )
        await saving
        toast.success(t('credentialUpdated'))
      } else {
        await deleteBinding.mutateAsync(requirementKey)
        toast.success(t('credentialCleared'))
      }
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t('credentialUpdateFailed'))
    }
  }

  if (loading) {
    return <Skeleton className="h-20 w-full rounded-lg" />
  }

  if (requirementsFailed || bindingsFailed) {
    return (
      <div
        role="alert"
        className="flex flex-wrap items-center gap-3 rounded-lg border border-border/70 p-3"
      >
        <p className="min-w-0 flex-1 text-sm text-muted-foreground">
          {t('credentialBindingsLoadFailed')}
        </p>
        <Button
          type="button"
          size="sm"
          variant="outline"
          onClick={() => {
            void reloadRequirements()
            void reloadBindings()
          }}
        >
          {t('credentialBindingsRetry')}
        </Button>
      </div>
    )
  }

  if (!requirementItems.length) return emptyFallback

  return (
    <section className="rounded-lg border border-border/70 bg-muted/20 p-3">
      {showIntro ? (
        <div className="mb-3 space-y-0.5">
          <h3 className="text-sm font-semibold text-foreground">{t('credentialBindingsTitle')}</h3>
          <p className="text-xs text-muted-foreground">{t('credentialBindingsDescription')}</p>
        </div>
      ) : null}
      {requiredItems.length > 0 && (missingRequiredItems.length > 0 || requiredKnown) ? (
        <div className="mb-3">
          <StatusChip
            variant={missingRequiredItems.length > 0 ? 'degraded' : 'healthy'}
            label={
              missingRequiredItems.length > 0
                ? t('missingRequiredCredentials', { count: missingRequiredItems.length })
                : t('allRequiredCredentialsBound')
            }
          />
        </div>
      ) : null}
      <div className="grid gap-3 md:grid-cols-2">
        {requirementItems.map((requirement) => {
          const image =
            requirement.key === 'image_endpoint' &&
            requirement.label === 'Image generation endpoint'
          const label = image ? t('imageEndpoint') : requirement.label || requirement.key
          const description =
            image && requirement.description === 'OpenAI-compatible image generation endpoint.'
              ? t('imageEndpointHint')
              : requirement.description
          const current = bindingByKey.get(requirement.key) ?? null
          const state = connected(requirement)
          const bound = current ? credentialById.get(current) : undefined
          const pinned = runKeyByKey.get(requirement.key)?.source === 'agent'
          return (
            <div key={requirement.key} className="space-y-1.5">
              <div className="flex min-h-5 items-center gap-2">
                <label className="text-xs font-medium text-foreground">{label}</label>
                <Badge variant={requirement.required ? 'default' : 'secondary'} className="h-5">
                  {requirement.required ? t('requiredCredential') : t('optionalCredential')}
                </Badge>
                {state === null ? null : state === false &&
                  !pinned &&
                  bound &&
                  bound.status !== 'active' ? (
                  <StatusChip variant={bound.status} />
                ) : (
                  <Badge variant={state ? 'secondary' : 'outline'} className="h-5">
                    {state ? t('credentialConnected') : t('credentialMissing')}
                  </Badge>
                )}
              </div>
              {description ? (
                <p className="line-clamp-2 text-xs leading-4 text-muted-foreground">
                  {description}
                </p>
              ) : null}
              <CredentialPicker
                ariaLabel={label}
                value={current}
                onChange={(next) => handleCredentialChange(requirement.key, next)}
                definitionKeys={[requirement.definition_key]}
                disabled={pending}
                placeholder={t('credentialPlaceholder')}
              />
              {pinned ? (
                <p className="text-xs text-muted-foreground break-keep">
                  {t(state ? 'agentPinnedKey' : 'agentPinnedKeyUnusable')}
                </p>
              ) : null}
              {allowCreate ? (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={pending}
                  onClick={() => setCreating({ ...requirement, label })}
                  aria-label={t('createCredentialFor', {
                    name: label,
                  })}
                >
                  <PlusIcon className="size-3.5" />
                  {t('createCredential')}
                </Button>
              ) : null}
              <p className="font-mono text-xs text-muted-foreground/80">
                {requirement.definition_key}
              </p>
            </div>
          )
        })}
      </div>
      {creating ? (
        <CredentialCreateModal
          open
          onOpenChange={(next) => {
            if (!next) setCreating(null)
          }}
          presetDefinitionKey={creating.definition_key}
          initialName={creating.label || creating.key}
          notice={createNotice}
          onCreated={(credentialId) => {
            setCreating(null)
            void handleCredentialChange(creating.key, credentialId)
          }}
        />
      ) : null}
    </section>
  )
}
