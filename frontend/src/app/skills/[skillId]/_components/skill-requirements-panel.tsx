'use client'
import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Skeleton } from '@/components/ui/skeleton'
import { Select, SelectTrigger, SelectContent, SelectItem } from '@/components/ui/select'
import { useAttachableTools } from '@/lib/hooks/use-attachable-tools'
import { useAllMcpTools } from '@/lib/hooks/use-mcp-servers'
import { useSkillRequirements } from '@/lib/hooks/use-skills'
import type { SkillRequirement, SkillRequirements } from '@/lib/types/skill'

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
  const missing = Object.values(view.unresolved).includes('unavailable')
  const available = choices.filter((x) => !rows.some((r) => r.target_id === x.id))
  const dirty = discardUnavailable || JSON.stringify(rows) !== JSON.stringify(view.requirements)
  function update(row: SkillRequirement, patch: Partial<SkillRequirement>) {
    setRows(rows.map((r) => (r === row ? { ...r, ...patch } : r)))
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
        {rows.map((row) => (
          <li key={row.logical_key} className="flex flex-wrap items-center gap-3 py-2 text-sm">
            <span className="min-w-0 flex-1 break-all">
              {choices.find((x) => x.id === row.target_id)?.name ?? row.logical_key}
              {view.unresolved[row.logical_key] && (
                <span className="block text-xs text-muted-foreground">
                  {t(
                    view.unresolved[row.logical_key] === 'definition_changed'
                      ? 'changed'
                      : 'inspection',
                  )}
                </span>
              )}
            </span>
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
