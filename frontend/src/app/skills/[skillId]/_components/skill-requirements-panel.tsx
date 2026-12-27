'use client'
import { useState } from 'react'
import Link from 'next/link'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { StatusChip } from '@/components/shared/status-chip'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Skeleton } from '@/components/ui/skeleton'
import { Select, SelectTrigger, SelectContent, SelectItem } from '@/components/ui/select'
import { describeDeclaration } from '@/lib/display/tool-labels'
import { useAttachableTools } from '@/lib/hooks/use-attachable-tools'
import { useAllMcpTools } from '@/lib/hooks/use-mcp-servers'
import { useSkillRequirements } from '@/lib/hooks/use-skills'
import type { SkillDeclaredTool, SkillRequirement, SkillRequirements } from '@/lib/types/skill'

export function SkillRequirementsPanel({ id }: { id: string }) {
  const { query, save } = useSkillRequirements(id)
  if (query.isLoading) return <Skeleton className="h-24 w-full" />
  if (!query.data) return <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
  return <Editor key={query.data.etag} view={query.data} save={save} />
}
function Editor({
  view,
  save,
}: {
  view: SkillRequirements
  save: ReturnType<typeof useSkillRequirements>['save']
}) {
  const t = useTranslations('skill.studio.settings.requirements')
  const status = useTranslations('readiness.panel.chip')
  const tools = useAttachableTools()
  const mcp = useAllMcpTools()
  const choices = [
    ...(tools.data ?? []).map((x) => ({ id: x.id, name: x.name, kind: 'tool' as const })),
    ...(mcp.data ?? [])
      .filter((x) => x.enabled)
      .map((x) => ({ id: x.id, name: x.server_name + ' · ' + x.name, kind: 'mcp' as const })),
  ]
  const [rows, setRows] = useState(view.requirements)
  const [discardUnavailable, setDiscardUnavailable] = useState(false)
  const linked = new Set(rows.map((r) => r.logical_key))
  const missing = Object.entries(view.unresolved).some(
    ([key, state]) => state === 'unavailable' && !linked.has(key),
  )
  const declared = new Map(view.declared.map((entry) => [entry.key, entry]))
  const unlinked = view.declared.filter((entry) => !linked.has(entry.key))
  const taken = new Set([
    ...rows.map((r) => r.target_id),
    ...unlinked.flatMap((entry) => entry.candidates.map((row) => row.target_id)),
  ])
  const turnedOff = new Set(view.turned_off)
  const available = choices.filter((x) => !taken.has(x.id) && !turnedOff.has(x.id))
  const dirty = discardUnavailable || JSON.stringify(rows) !== JSON.stringify(view.requirements)
  function update(row: SkillRequirement, patch: Partial<SkillRequirement>) {
    setRows(rows.map((r) => (r === row ? { ...r, ...patch } : r)))
  }
  function connect(row: SkillRequirement) {
    const others = rows.filter((r) => r.target_id !== row.target_id || declared.has(r.logical_key))
    setRows([...others, row])
  }
  return (
    <div className="space-y-3">
      <p className="text-sm text-muted-foreground">{t('hint', { count: view.affected_links })}</p>
      {missing && (
        <p role="alert" className="text-sm">
          {t('missing')}
          <label className="mt-2 flex items-center gap-2">
            <Checkbox checked={discardUnavailable} onCheckedChange={setDiscardUnavailable} />
            {t('discard')}
          </label>
        </p>
      )}
      <ul className="divide-y divide-border">
        {unlinked.map((entry) => (
          <UnlinkedDeclaration
            key={entry.key}
            entry={entry}
            choices={choices}
            disabled={save.isPending}
            onConnect={connect}
          />
        ))}
        {rows.map((row) => (
          <li key={row.logical_key} className="flex flex-wrap items-center gap-3 py-2 text-sm">
            <span className="min-w-0 flex-1 break-all">
              {choices.find((x) => x.id === row.target_id)?.name ?? row.logical_key}
              {declared.get(row.logical_key)?.reason && (
                <span className="block text-xs break-words text-muted-foreground">
                  {declared.get(row.logical_key)?.reason}
                </span>
              )}
              {turnedOff.has(row.target_id) ? (
                <span className="block text-xs text-muted-foreground">{t('blocked')}</span>
              ) : (
                view.unresolved[row.logical_key] && (
                  <span className="block text-xs text-muted-foreground">
                    {t(
                      view.unresolved[row.logical_key] === 'definition_changed'
                        ? 'changed'
                        : 'inspection',
                    )}
                  </span>
                )
              )}
            </span>
            {turnedOff.has(row.target_id) && (
              <StatusChip variant="limited" label={status('unavailable')} />
            )}
            <label className="flex items-center gap-2">
              <Checkbox
                checked={row.required}
                onCheckedChange={(required) => update(row, { required })}
              />
              {t('required')}
            </label>
            <Select
              value={row.operations.join(',')}
              onValueChange={(next) => {
                if (next === 'read' || next === 'write' || next === 'send' || next === 'delete')
                  update(row, { operations: [next] })
              }}
            >
              <SelectTrigger aria-label={t('scope')}>
                {row.operations.map((op) => t(op)).join(', ')}
              </SelectTrigger>
              <SelectContent>
                {(['read', 'write', 'send', 'delete'] as const).map((op) => (
                  <SelectItem value={op} key={op}>
                    {t(op)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setRows(rows.filter((r) => r !== row))}
            >
              {t('remove')}
            </Button>
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap gap-2">
        <Select
          value={null}
          disabled={!available.length || (missing && !discardUnavailable) || save.isPending}
          onValueChange={(id) => {
            const item = available.find((x) => x.id === id)
            if (item)
              setRows([
                ...rows,
                {
                  logical_key: 'tool.' + crypto.randomUUID().replaceAll('-', ''),
                  kind: item.kind,
                  target_id: item.id,
                  operations: ['read'],
                  required: false,
                  exposure: 'skill',
                },
              ])
          }}
        >
          <SelectTrigger aria-label={t('add')}>
            {t(available.length ? 'add' : 'empty')}
          </SelectTrigger>
          <SelectContent>
            {available.map((x) => (
              <SelectItem key={x.id} value={x.id}>
                {x.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Button
          disabled={!dirty || (missing && !discardUnavailable) || save.isPending}
          onClick={() =>
            save.mutate(
              { etag: view.etag, rows },
              {
                onSuccess: () => toast.success(t('saved')),
                onError: () => toast.error(t('error')),
              },
            )
          }
        >
          {t('save')}
        </Button>
      </div>
    </div>
  )
}
function UnlinkedDeclaration({
  entry,
  choices,
  disabled,
  onConnect,
}: {
  entry: SkillDeclaredTool
  choices: readonly { id: string; name: string }[]
  disabled: boolean
  onConnect: (row: SkillRequirement) => void
}) {
  const t = useTranslations('skill.studio.settings.requirements')
  const status = useTranslations('readiness.panel.chip')
  const { name, reason } = describeDeclaration(entry, useTranslations('tool.catalog'))
  const names = new Map(choices.map((x) => [x.id, x.name]))
  const matches = entry.candidates.filter((row) => names.has(row.target_id))
  return (
    <li className="flex flex-wrap items-center gap-3 py-2 text-sm">
      <span className="min-w-0 flex-1 break-words">
        {name}
        <span className="block text-xs text-muted-foreground">
          {reason ? reason + ' · ' : ''}
          {t(entry.required ? 'required' : 'optional')}
        </span>
        {!entry.candidates.length && (
          <span className="block text-xs text-muted-foreground">
            {t(entry.blocked ? 'blocked' : 'noMatch')}
          </span>
        )}
      </span>
      {entry.blocked ? (
        <StatusChip variant="limited" label={status('unavailable')} />
      ) : (
        <StatusChip variant="needs_connection" />
      )}
      {entry.blocked ? null : entry.candidates.length ? (
        <Select
          value={null}
          disabled={disabled || !matches.length}
          onValueChange={(id) => {
            const row = matches.find((x) => x.target_id === id)
            if (row) onConnect(row)
          }}
        >
          <SelectTrigger aria-label={t('connectNamed', { name })}>{t('connect')}</SelectTrigger>
          <SelectContent>
            {matches.map((row) => (
              <SelectItem key={row.target_id} value={row.target_id}>
                {names.get(row.target_id)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      ) : (
        <Button
          size="sm"
          variant="outline"
          render={<Link href={entry.mcp ? '/mcp-servers' : '/tools'} />}
        >
          {t(entry.mcp ? 'openServers' : 'openTools')}
        </Button>
      )}
    </li>
  )
}
