'use client'

import { EmergencyStopButton } from '@/features/approvals/components/emergency-stop-button'
import { PermissionsLoadError } from '@/components/shared/permissions-load-error'
import { useMemo, useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { Activity, RefreshCw, Trash2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { StatusChip } from '@/components/shared/status-chip'
import { ApiErrorState, useApiErrorMessage } from '@/components/shared/api-error-state'
import { DialogShell } from '@/components/shared/dialog-shell'
import { DomainIconTile, getDomainIconIdForMcpTransport } from '@/components/shared/icon'
import { DeleteConfirmInline } from '@/components/shared/delete-confirm-inline'
import { CredentialPicker } from '@/components/credential/credential-picker'
import { CredentialModeControl } from '@/components/readiness/credential-mode-control'
import { useCredentialTypes } from '@/lib/hooks/use-credentials'
import { McpCallTimeoutField } from './mcp-call-timeout-field'
import { useConnectionFailureText } from './use-connection-failure-text'
import { McpHealthSection } from './mcp-health-section'
import { McpToolTable } from './mcp-tool-table'
import { ApprovalDefaultControl } from '@/features/tool-approval/components/approval-default-control'
import type { ToolApprovalToolV1 } from '@/lib/types/runtime-policy'
import type { McpToolReviewDecision } from '@/lib/types/mcp'
import {
  useDeleteMcpServer,
  useDiscoverMcpTools,
  useReviewMcpTool,
  useSetMcpApprovalDefault,
  useMcpServer,
  useTestMcpServer,
  useUpdateMcpServer,
} from '@/lib/hooks/use-mcp-servers'
import { useResourceAccess } from '@/lib/authz/use-resource-access'
import { RegistrationBadge } from '@/features/registration/components/registration-badge'
import { RegistrationNotice } from '@/features/registration/components/registration-notice'
import { useRegistrationStatus } from '@/lib/hooks/use-registration'

interface Props {
  serverId: string | null
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function McpServerDetailDialog(props: Props) {
  return <McpServerDetailDialogInner key={props.serverId ?? 'closed'} {...props} />
}

function McpServerDetailDialogInner({ serverId, open, onOpenChange }: Props) {
  const t = useTranslations('mcp.detail')
  const tc = useTranslations('common')
  const { data: server, isLoading, error } = useMcpServer(serverId)
  const update = useUpdateMcpServer()
  const remove = useDeleteMcpServer()
  const test = useTestMcpServer()
  const discover = useDiscoverMcpTools()
  const review = useReviewMcpTool(serverId ?? '')
  const approvalDefault = useSetMcpApprovalDefault(serverId ?? '')
  const ta = useTranslations('toolApproval.default')
  const [confirming, setConfirming] = useState(false)
  const errorMessage = useApiErrorMessage()
  const connectionFailure = useConnectionFailureText()
  const rows = useMemo(() => (server ? [server] : []), [server])
  const access = useResourceAccess('mcp_server', rows)
  const supported = server?.transport !== 'stdio'
  const canEdit = supported && access.can(server, 'can_edit')
  const { data: credentialTypes } = useCredentialTypes()
  const credentialTypeKeys = useMemo(
    () => (credentialTypes ?? []).map((type) => type.key),
    [credentialTypes],
  )
  const canDelete = access.can(server, 'can_delete')
  const canManage = supported && access.can(server, 'can_share')
  const registration = useRegistrationStatus('mcp_server', serverId ?? '', canEdit)
  const administratorsReview = registration.data?.administrators_review_tools === true

  function failureMessage(
    result: { readonly error: string | null; readonly auth_status?: string | null },
    fallback: string,
  ): string {
    if (result.auth_status === 'transient') return t('toast.authTransient')
    if (result.auth_status === 'unusable') return t('toast.authUnusable')
    if (result.auth_status === 'timeout') return t('toast.timeout')
    return connectionFailure(result.auth_status) ?? result.error ?? fallback
  }

  async function handleTest() {
    if (!server) return
    try {
      const result = await test.mutateAsync(server.id)
      if (result.success) {
        toast.success(t('toast.connected', { count: result.tool_count }))
      } else {
        toast.error(failureMessage(result, t('toast.connectionFailed')), { duration: 10000 })
      }
    } catch (e) {
      toast.error(errorMessage(e, e instanceof Error ? e.message : t('toast.testFailed')))
    }
  }

  async function handleDiscover() {
    if (!server) return
    try {
      const result = await discover.mutateAsync(server.id)
      if (result.success) {
        toast.success(t('toast.importedTools', { count: result.tools.length }))
      } else {
        toast.error(failureMessage(result, t('toast.discoveryFailed')), { duration: 10000 })
      }
    } catch (e) {
      toast.error(errorMessage(e, e instanceof Error ? e.message : t('toast.discoveryFailed')))
    }
  }

  async function handleReview(
    toolId: string,
    decision: McpToolReviewDecision,
    fingerprint: string,
  ) {
    try {
      await review.mutateAsync({ toolId, decision, fingerprint })
      toast.success(decision === 'approve' ? t('toast.toolApproved') : t('toast.toolRejected'))
    } catch (e) {
      toast.error(errorMessage(e, t('toast.reviewFailed')))
    }
  }

  async function handleApprovalDefault(
    toolId: string | undefined,
    value: ToolApprovalToolV1 | null,
  ) {
    try {
      await approvalDefault.mutateAsync({ toolId, value })
    } catch (e) {
      toast.error(errorMessage(e, ta('saveFailed')))
    }
  }

  async function handleDelete() {
    if (!server) return
    try {
      await remove.mutateAsync(server.id)
      toast.success(t('toast.deleted'))
      onOpenChange(false)
    } catch (e) {
      toast.error(errorMessage(e, e instanceof Error ? e.message : t('toast.deleteFailed')))
    }
  }

  async function handleCredentialChange(next: string | null) {
    if (!server) return
    try {
      await update.mutateAsync({ id: server.id, data: { credential_id: next } })
      toast.success(t('toast.credentialUpdated'))
    } catch (e) {
      toast.error(errorMessage(e, e instanceof Error ? e.message : t('toast.updateFailed')))
    }
  }

  async function handleCallTimeoutChange(next: number | null) {
    if (!server) return
    try {
      await update.mutateAsync({ id: server.id, data: { call_timeout_seconds: next } })
      toast.success(t('toast.callTimeoutSaved'))
    } catch (e) {
      toast.error(errorMessage(e, t('toast.updateFailed')))
    }
  }

  return (
    <DialogShell open={open} onOpenChange={onOpenChange} size="lg" height="tall">
      {error && serverId ? (
        <>
          <DialogShell.Header title={t('loading')} />
          <DialogShell.Body>
            <ApiErrorState error={error} resource={{ type: 'mcp_server', id: serverId }} />
          </DialogShell.Body>
        </>
      ) : isLoading || !server ? (
        <>
          <DialogShell.Header title={t('loading')} />
          <DialogShell.Body>
            <Skeleton className="h-40 w-full rounded-lg" />
          </DialogShell.Body>
          <DialogShell.Footer>
            <Button variant="outline" onClick={() => onOpenChange(false)}>
              {tc('close')}
            </Button>
          </DialogShell.Footer>
        </>
      ) : (
        <>
          <DialogShell.Header
            icon={
              <DomainIconTile
                iconId={getDomainIconIdForMcpTransport(server.transport)}
                className="size-9"
                iconClassName="size-5"
              />
            }
            title={server.name}
            description={supported ? server.transport : t('unsupportedStdio')}
            actions={
              <div className="flex items-center gap-2">
                {server.is_system ? (
                  <span className="inline-flex items-center rounded-full bg-status-info/15 px-2 py-0.5 text-xs font-medium text-status-info">
                    {t('system')}
                  </span>
                ) : null}
                <RegistrationBadge state={server.registration_state} />
                <StatusChip
                  variant={
                    server.status === 'timeout'
                      ? 'timeout'
                      : (server.health_status ?? server.status)
                  }
                />
              </div>
            }
          />
          <DialogShell.Body>
            <PermissionsLoadError error={access.error} onRetry={() => void access.refetch()} />
            <RegistrationNotice
              type="mcp_server"
              id={server.id}
              state={server.registration_state}
              canEdit={canEdit}
            />
            {canEdit ? (
              <div className="flex flex-wrap gap-2">
                <Button size="sm" variant="outline" onClick={handleTest} disabled={test.isPending}>
                  <Activity className="size-3.5" /> {t('test')}
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={handleDiscover}
                  disabled={discover.isPending}
                >
                  <RefreshCw className="size-3.5" /> {t('refreshTools')}
                </Button>
                {canDelete && !server.is_system ? (
                  <EmergencyStopButton
                    scope="mcp_server"
                    targetId={server.id}
                    targetName={server.name}
                  />
                ) : null}
              </div>
            ) : null}

            <div className="space-y-1.5">
              <label className="text-xs font-medium">{t('endpoint')}</label>
              <div className="rounded-md border border-border/60 bg-muted/40 p-2 font-mono text-xs break-all">
                {supported ? server.url : t('unsupportedStdio')}
              </div>
            </div>

            <div className="space-y-1.5">
              <label className="text-xs font-medium">{t('credential')}</label>
              <CredentialPicker
                includeCompany
                disabled={!canEdit}
                value={server.credential_id}
                onChange={handleCredentialChange}
              />
            </div>

            {canEdit ? (
              <CredentialModeControl
                resourceType="mcp_server"
                resourceId={server.id}
                mode={server.credential_mode ?? (server.credential_id ? 'shared' : 'none')}
                credentialId={server.credential_id}
                definitionKey={server.credential_definition_key ?? null}
                acceptedKeys={credentialTypeKeys}
              />
            ) : null}

            {canEdit ? (
              <ApprovalDefaultControl
                id={`server-${server.id}`}
                label={ta('serverLabel')}
                noneLabel={ta('none')}
                value={server.approval_default}
                onChange={(value) => handleApprovalDefault(undefined, value)}
              />
            ) : null}

            {canEdit ? (
              <McpCallTimeoutField
                id={`call-timeout-${server.id}`}
                value={server.call_timeout_seconds ?? null}
                pending={update.isPending}
                onSave={handleCallTimeoutChange}
              />
            ) : null}

            <McpHealthSection serverId={server.id} canCheck={canEdit} />

            <div className="space-y-1.5">
              <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                {t('importedTools', { count: server.tools.length })}
              </h3>
              <McpToolTable
                tools={server.tools}
                onReview={canManage && !administratorsReview ? handleReview : undefined}
                administratorsReview={administratorsReview}
                blocksServerId={canManage && !server.is_system ? server.id : undefined}
                onApprovalDefault={canEdit ? handleApprovalDefault : undefined}
                reviewingToolId={review.isPending ? (review.variables?.toolId ?? null) : null}
              />
            </div>
          </DialogShell.Body>
          <DialogShell.Footer>
            {confirming ? (
              <div className="flex-1">
                <DeleteConfirmInline
                  entity={t('serverEntity')}
                  onCancel={() => setConfirming(false)}
                  onConfirm={handleDelete}
                  pending={remove.isPending}
                />
              </div>
            ) : canDelete ? (
              <Button
                variant="ghost"
                size="sm"
                className="mr-auto text-status-danger-text hover:bg-status-danger-bg hover:text-status-danger-text"
                onClick={() => setConfirming(true)}
              >
                <Trash2 className="size-3.5" />
                {t('delete')}
              </Button>
            ) : (
              <span className="mr-auto" />
            )}
            <Button variant="outline" onClick={() => onOpenChange(false)}>
              {tc('close')}
            </Button>
          </DialogShell.Footer>
        </>
      )}
    </DialogShell>
  )
}
