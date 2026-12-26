'use client'

import { useId, useMemo, useRef, useState, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { KeyRoundIcon, PlusIcon } from 'lucide-react'
import { toast } from 'sonner'

import { AccountPicker } from '@/features/connections/account-picker'
import { CredentialCreateModal } from '@/components/credential/credential-create-modal'
import { DialogShell } from '@/components/shared/dialog-shell'
import { StatusChip } from '@/components/shared/status-chip'
import { Button } from '@/components/ui/button'
import { ApiError } from '@/lib/api/client'
import { useCredentials, useCredentialTypes } from '@/lib/hooks/use-credentials'
import {
  openOAuthPopup,
  useOAuthAuthorize,
  useOAuthCompletion,
} from '@/lib/hooks/use-oauth-completion'
import { useBindCredential } from '@/lib/hooks/use-readiness'
import type { Credential } from '@/lib/types/credential'
import type { BindableResourceType } from '@/lib/types/readiness'

export interface CredentialBindingTarget {
  readonly resourceType: BindableResourceType
  readonly resourceId: string
  readonly resourceName: string
  readonly definitionKey?: string | null
}

interface CredentialBindingDialogProps {
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  readonly target: CredentialBindingTarget
  readonly agentName?: string | null
  readonly canContinue?: () => boolean
  readonly onConnected?: () => void
  readonly mode?: 'choose' | 'create'
  readonly createNotice?: ReactNode
}

function errorKey(
  error: unknown,
): 'typeMismatch' | 'notPerUser' | 'unusable' | 'unusableConnectNew' | 'failed' {
  if (!(error instanceof ApiError)) return 'failed'
  if (error.code === 'credential_type_mismatch') return 'typeMismatch'
  if (error.code === 'credential_mode_not_per_user') return 'notPerUser'
  if (error.code === 'credential_unusable') {
    return error.details?.status === 'disabled' ? 'unusable' : 'unusableConnectNew'
  }
  return 'failed'
}

type ListState = 'loading' | 'denied' | 'failed' | 'ready'

function listState(data: unknown, error: unknown): ListState {
  if (data) return 'ready'
  if (!error) return 'loading'
  return error instanceof ApiError && (error.status === 401 || error.status === 403)
    ? 'denied'
    : 'failed'
}

export function CredentialBindingDialog({
  open,
  onOpenChange,
  target,
  agentName,
  canContinue,
  onConnected,
  mode = 'choose',
  createNotice,
}: CredentialBindingDialogProps) {
  const t = useTranslations('readiness.binding')
  const {
    data: credentials,
    error: listError,
    refetch: reloadCredentials,
    isFetching: listFetching,
  } = useCredentials()
  const list = listState(credentials, listError)
  const bind = useBindCredential()
  const { data: definitions } = useCredentialTypes()
  const { authorize } = useOAuthAuthorize()
  const [creating, setCreating] = useState(false)
  const [created, setCreated] = useState(false)
  const createdRef = useRef(false)
  const createOnly = mode === 'create'
  const [awaitingOAuthId, setAwaitingOAuthId] = useState<string | null>(null)
  const mineId = useId()
  const { definitionKey } = target

  const candidates = useMemo(
    () =>
      (credentials ?? []).filter(
        (credential) =>
          !credential.is_system && (!definitionKey || credential.definition_key === definitionKey),
      ),
    [credentials, definitionKey],
  )

  const flowRef = useRef<{ bound: boolean; authorized: boolean } | null>(null)

  const finish = () => {
    flowRef.current = null
    if (canContinue?.() === false) return
    setAwaitingOAuthId(null)
    toast.success(t('connected'))
    onOpenChange(false)
    onConnected?.()
  }

  const closeCreate = () => {
    createdRef.current = false
    setCreated(false)
    onOpenChange(false)
  }

  useOAuthCompletion({
    credentialId: awaitingOAuthId,
    enabled: awaitingOAuthId !== null,
    onCompleted: () => {
      const flow = flowRef.current
      if (!flow) return
      flow.authorized = true
      if (flow.bound) finish()
    },
    onFailed: () => {
      flowRef.current = null
      setAwaitingOAuthId(null)
      if (createOnly) closeCreate()
    },
  })

  const hasOAuth = (credential: Credential) =>
    (definitions ?? []).some((d) => d.key === credential.definition_key && d.has_oauth)
  const needsAuthorization = (credential: Credential) =>
    credential.status !== 'active' && hasOAuth(credential)
  const usable = (credential: Credential) =>
    credential.status === 'active' ||
    (hasOAuth(credential) &&
      (credential.status === 'auth_needed' || credential.status === 'expired'))

  const connect = async (
    credentialId: string,
    oauth?: { popup: Window | null; started: boolean },
  ) => {
    if (canContinue?.() === false) return
    const flow = { bound: false, authorized: !oauth }
    flowRef.current = flow
    const currentFlow = () => flowRef.current === flow && canContinue?.() !== false
    if (oauth) setAwaitingOAuthId(credentialId)
    if (oauth && !oauth.started) {
      const result = await authorize(credentialId, oauth.popup, currentFlow)
      if (!currentFlow()) return
      if (result !== 'started') {
        flowRef.current = null
        setAwaitingOAuthId(null)
        toast.error(t('failed'))
        return
      }
    }
    bind.mutate(
      { resourceType: target.resourceType, resourceId: target.resourceId, credentialId },
      {
        onSuccess: () => {
          flow.bound = true
          if (flow.authorized && flowRef.current === flow) finish()
        },
        onError: (error) => {
          if (!currentFlow()) return
          oauth?.popup?.close()
          flowRef.current = null
          setAwaitingOAuthId(null)
          const key = errorKey(error)
          toast.error(t(key))
          if (key === 'unusable' || key === 'unusableConnectNew') void reloadCredentials()
          if (createOnly) closeCreate()
        },
      },
    )
  }

  if (createOnly) {
    return (
      <CredentialCreateModal
        open={open && !created}
        onOpenChange={(next) => {
          if (!next && !createdRef.current) onOpenChange(false)
        }}
        presetDefinitionKey={definitionKey ?? undefined}
        initialName={target.resourceName}
        authorizeOAuth
        canContinue={canContinue}
        notice={createNotice}
        onCreated={(credentialId, options) => {
          createdRef.current = true
          setCreated(true)
          void connect(
            credentialId,
            options?.oauthStarted ? { popup: options.popup, started: true } : undefined,
          )
        }}
      />
    )
  }

  return (
    <>
      <DialogShell open={open} onOpenChange={onOpenChange} size="sm" height="auto">
        <DialogShell.Header
          icon={<KeyRoundIcon className="size-5" />}
          title={t('title', { name: target.resourceName })}
          description={agentName ? t('description', { agent: agentName }) : t('descriptionGeneric')}
        />
        <DialogShell.Body className="space-y-4">
          {awaitingOAuthId && (
            <p role="status" className="text-sm text-muted-foreground">
              {t('oauthWaiting')}
            </p>
          )}
          {open && definitionKey && !awaitingOAuthId && (
            <AccountPicker
              target={{ ...target, definitionKey }}
              canContinue={canContinue}
              disabled={bind.isPending}
              onConnected={finish}
            />
          )}
          <section aria-labelledby={mineId} className="space-y-2">
            <h3 id={mineId} className="text-xs font-medium text-muted-foreground">
              {t('mine')}
            </h3>
            {list === 'loading' ? (
              <p role="status" className="text-sm text-muted-foreground">
                {t('loading')}
              </p>
            ) : list === 'denied' || list === 'failed' ? (
              <div
                role="alert"
                className="flex flex-wrap items-center gap-3 rounded-md border border-border px-3 py-2"
              >
                <p className="min-w-0 flex-1 text-sm text-muted-foreground">
                  {t(list === 'denied' ? 'listDenied' : 'listFailed')}
                </p>
                {list === 'failed' && (
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={listFetching}
                    onClick={() => void reloadCredentials()}
                  >
                    {t('retry')}
                  </Button>
                )}
              </div>
            ) : candidates.length === 0 ? (
              <p className="text-sm text-muted-foreground">{t('empty')}</p>
            ) : (
              <ul className="space-y-2">
                {candidates.map((credential) => (
                  <li
                    key={credential.id}
                    className="flex items-center gap-3 rounded-md border border-border px-3 py-2"
                  >
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-medium">{credential.name}</p>
                      <StatusChip variant={credential.status} className="mt-1" />
                      {!usable(credential) && (
                        <p
                          id={`${mineId}-${credential.id}`}
                          className="mt-1 text-xs text-muted-foreground"
                        >
                          {t(
                            credential.status === 'disabled'
                              ? 'unusableHint'
                              : 'unusableHintConnectNew',
                          )}
                        </p>
                      )}
                    </div>
                    <Button
                      size="sm"
                      disabled={bind.isPending || !usable(credential)}
                      aria-describedby={
                        usable(credential) ? undefined : `${mineId}-${credential.id}`
                      }
                      onClick={() => {
                        if (canContinue?.() === false || !usable(credential)) return
                        void connect(
                          credential.id,
                          needsAuthorization(credential)
                            ? { popup: openOAuthPopup(), started: false }
                            : undefined,
                        )
                      }}
                      aria-label={t('useNamed', { name: credential.name })}
                    >
                      {t('use')}
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </section>
          {list === 'ready' && (
            <div className="flex items-center gap-3 rounded-md border border-dashed border-border px-3 py-2">
              <p className="min-w-0 flex-1 text-xs text-muted-foreground">{t('createHelp')}</p>
              <Button
                size="sm"
                variant="outline"
                disabled={bind.isPending}
                onClick={() => {
                  if (canContinue?.() !== false) setCreating(true)
                }}
              >
                <PlusIcon className="size-3.5" />
                {t('create')}
              </Button>
            </div>
          )}
        </DialogShell.Body>
        <DialogShell.Footer>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            {t('close')}
          </Button>
        </DialogShell.Footer>
      </DialogShell>
      {creating ? (
        <CredentialCreateModal
          open={creating}
          onOpenChange={setCreating}
          presetDefinitionKey={definitionKey ?? undefined}
          initialName={target.resourceName}
          authorizeOAuth
          canContinue={canContinue}
          onCreated={(credentialId, options) => {
            setCreating(false)
            void connect(
              credentialId,
              options?.oauthStarted ? { popup: options.popup, started: true } : undefined,
            )
          }}
        />
      ) : null}
    </>
  )
}
