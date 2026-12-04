'use client'

import { useId, useState } from 'react'
import { useTranslations } from 'next-intl'
import { BotIcon, PlusIcon, UserMinusIcon } from 'lucide-react'

import { ApiErrorState, useApiErrorMessage } from '@/components/shared/api-error-state'
import { DeleteConfirmDialog } from '@/components/shared/delete-confirm-dialog'
import { DialogShell } from '@/components/shared/dialog-shell'
import { FormFieldShell } from '@/components/shared/form-field-shell'
import { SearchInput } from '@/components/shared/search-input'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { StatusChip } from '@/components/shared/status-chip'
import { Button } from '@/components/ui/button'
import { Select, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/select'
import {
  useInviteRoomAgent,
  useRemoveRoomAgent,
  useRoomAgentCandidates,
  useUpdateRoomAgent,
} from '@/lib/hooks/use-rooms'
import type { RoomAgentCandidate, RoomAgentParticipant, RoomAgentRole } from '@/lib/types/room'

const roles: readonly RoomAgentRole[] = ['member', 'researcher', 'writer', 'reviewer']

interface RoomAgentsPanelProps {
  roomId: string
  agents: RoomAgentParticipant[]
  canManage: boolean
  onHistory: (agentId: string) => void
}

function duplicateNames(agents: RoomAgentCandidate[]) {
  const seen = new Set<string>()
  const duplicates = new Set<string>()
  for (const { display_name } of agents) {
    if (seen.has(display_name)) duplicates.add(display_name)
    seen.add(display_name)
  }
  return duplicates
}

function RolePicker({
  value,
  label,
  disabled,
  onChange,
}: {
  value: RoomAgentRole
  label: string
  disabled: boolean
  onChange: (role: RoomAgentRole) => void
}) {
  const t = useTranslations('roomAgents')
  return (
    <Select
      value={value}
      disabled={disabled}
      onValueChange={(next) => {
        const role = roles.find((item) => item === next)
        if (role && role !== value) onChange(role)
      }}
    >
      <SelectTrigger size="sm" aria-label={label}>
        {t(`roles.${value}`)}
      </SelectTrigger>
      <SelectContent>
        {roles.map((role) => (
          <SelectItem key={role} value={role}>
            {t(`roles.${role}`)}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

export function InviteRoomAgent({ roomId, onClose }: { roomId: string; onClose: () => void }) {
  const t = useTranslations('roomAgents')
  const tCommon = useTranslations('common')
  const errorMessage = useApiErrorMessage()
  const id = useId()
  const [search, setSearch] = useState('')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [role, setRole] = useState<RoomAgentRole>('member')
  const candidates = useRoomAgentCandidates(roomId, search)
  const invite = useInviteRoomAgent(roomId)
  const items = candidates.data?.items ?? []
  const duplicates = duplicateNames(items)
  const selected = !candidates.isError && items.find((item) => item.agent_id === selectedId)

  return (
    <DialogShell open onOpenChange={(next) => !next && onClose()} size="md" height="auto">
      <DialogShell.Header title={t('inviteTitle')} />
      <DialogShell.Body>
        <FormFieldShell id={id} label={t('search')}>
          <SearchInput
            id={id}
            value={search}
            onChange={(event) => {
              setSearch(event.target.value)
              setSelectedId(null)
            }}
          />
        </FormFieldShell>
        {candidates.isError ? (
          <ApiErrorState error={candidates.error} onRetry={() => void candidates.refetch()} />
        ) : candidates.isPending ? (
          <p role="status" className="text-sm text-muted-foreground">
            {t('loading')}
          </p>
        ) : items.length ? (
          <fieldset className="max-h-48 space-y-1 overflow-y-auto">
            <legend className="sr-only">{t('candidates')}</legend>
            {items.map((agent) => (
              <label key={agent.agent_id} className="flex items-center gap-2 py-1.5">
                <input
                  type="radio"
                  name={id}
                  aria-labelledby={`${id}-${agent.agent_id}`}
                  value={agent.agent_id}
                  checked={agent.agent_id === selectedId}
                  disabled={invite.isPending}
                  onChange={() => setSelectedId(agent.agent_id)}
                />
                <span id={`${id}-${agent.agent_id}`} className="min-w-0 break-words">
                  {agent.display_name}
                  {duplicates.has(agent.display_name) && (
                    <span className="ml-1 break-all text-xs text-muted-foreground">
                      {agent.agent_id}
                    </span>
                  )}
                </span>
              </label>
            ))}
          </fieldset>
        ) : (
          <p role="status" className="text-sm text-muted-foreground">
            {t('noCandidates')}
          </p>
        )}
        <div className="flex items-center justify-between gap-3">
          <span className="text-sm">{t('role')}</span>
          <RolePicker
            value={role}
            label={t('role')}
            disabled={invite.isPending}
            onChange={setRole}
          />
        </div>
        {invite.isError && (
          <p role="alert" className="text-sm text-status-danger">
            {errorMessage(invite.error, t('inviteFailed'))}
          </p>
        )}
      </DialogShell.Body>
      <DialogShell.Footer>
        <Button variant="outline" onClick={onClose}>
          {tCommon('cancel')}
        </Button>
        <Button
          disabled={!selected || invite.isPending}
          onClick={() =>
            selected && invite.mutate({ agent_id: selected.agent_id, role }, { onSuccess: onClose })
          }
        >
          {t('invite')}
        </Button>
      </DialogShell.Footer>
    </DialogShell>
  )
}

function AgentRoster({ roomId, agents, canManage, onHistory }: RoomAgentsPanelProps) {
  const t = useTranslations('roomAgents')
  const errorMessage = useApiErrorMessage()
  const [inviteOpen, setInviteOpen] = useState(false)
  const [removingId, setRemovingId] = useState<string | null>(null)
  const update = useUpdateRoomAgent(roomId)
  const remove = useRemoveRoomAgent(roomId)
  const removing = agents.find((agent) => agent.agent_id === removingId)
  const duplicates = duplicateNames(agents)
  const agentLabel = (agent: RoomAgentCandidate) =>
    duplicates.has(agent.display_name)
      ? `${agent.display_name} (${agent.agent_id})`
      : agent.display_name
  const busy = update.isPending || remove.isPending
  return (
    <SettingsSectionCard
      title={t('title')}
      actions={
        canManage && (
          <Button size="sm" variant="outline" onClick={() => setInviteOpen(true)}>
            <PlusIcon aria-hidden="true" />
            {t('inviteTitle')}
          </Button>
        )
      }
    >
      {agents.length ? (
        <ul className="divide-y divide-border">
          {agents.map((agent) => (
            <li key={agent.agent_id} className="flex flex-wrap items-center gap-3 py-2.5">
              <BotIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <p className="min-w-0 break-words text-sm font-medium">{agent.display_name}</p>
                  {agent.availability === 'unavailable' && (
                    <StatusChip variant="disabled" label={t('unavailable')} />
                  )}
                </div>
                {duplicates.has(agent.display_name) && (
                  <p className="break-all text-xs text-muted-foreground">{agent.agent_id}</p>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Button
                  size="sm"
                  variant="ghost"
                  data-room-history-agent={agent.agent_id}
                  onClick={() => onHistory(agent.agent_id)}
                  aria-label={t('openHistory', { name: agentLabel(agent) })}
                >
                  {t('history')}
                </Button>
                {canManage && agent.availability === 'available' ? (
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={Boolean(agent.is_team_lead)}
                      disabled={busy}
                      aria-label={t('teamLeadAgent', { name: agentLabel(agent) })}
                      onChange={(e) =>
                        update.mutate({
                          agent_id: agent.agent_id,
                          role: agent.role,
                          is_team_lead: e.target.checked,
                        })
                      }
                    />
                    {t('teamLead')}
                  </label>
                ) : (
                  agent.is_team_lead && <span className="text-sm">{t('teamLead')}</span>
                )}
                {canManage && agent.availability === 'available' ? (
                  <RolePicker
                    value={agent.role}
                    label={t('agentRole', { name: agentLabel(agent) })}
                    disabled={busy}
                    onChange={(role) => update.mutate({ agent_id: agent.agent_id, role })}
                  />
                ) : (
                  <span className="text-sm text-muted-foreground">{t(`roles.${agent.role}`)}</span>
                )}
                {canManage && (
                  <Button
                    size="icon-sm"
                    variant="ghost"
                    disabled={busy}
                    aria-label={t('removeAgent', { name: agentLabel(agent) })}
                    onClick={() => {
                      remove.reset()
                      setRemovingId(agent.agent_id)
                    }}
                  >
                    <UserMinusIcon aria-hidden="true" />
                  </Button>
                )}
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-sm text-muted-foreground">{t('empty')}</p>
      )}
      {update.isError && (
        <p role="alert" className="text-sm text-status-danger">
          {errorMessage(update.error, t('updateFailed'))}
        </p>
      )}
      {remove.isError && (
        <p role="alert" className="text-sm text-status-danger">
          {errorMessage(remove.error, t('removeFailed'))}
        </p>
      )}
      {canManage && inviteOpen && (
        <InviteRoomAgent roomId={roomId} onClose={() => setInviteOpen(false)} />
      )}
      {canManage && removing && (
        <DeleteConfirmDialog
          open
          onOpenChange={(open) => {
            if (!open) setRemovingId(null)
          }}
          title={t('removeTitle')}
          description={t('removeDescription', { name: agentLabel(removing) })}
          confirmLabel={t('remove')}
          isPending={remove.isPending}
          onConfirm={() =>
            remove.mutate(removing.agent_id, { onSuccess: () => setRemovingId(null) })
          }
        />
      )}
    </SettingsSectionCard>
  )
}

export function RoomAgentsPanel(props: RoomAgentsPanelProps) {
  return <AgentRoster key={`${props.roomId}/${props.canManage}`} {...props} />
}
