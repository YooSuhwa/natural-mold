'use client'

import Link from 'next/link'
import { ChevronDownIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { StatusChip } from '@/components/shared/status-chip'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { permissionToolName } from '@/lib/display/tool-labels'
import type { ReadinessItem, ReadinessToolCandidate } from '@/lib/types/readiness'

interface SkillToolFixProps {
  readonly item: ReadinessItem
  readonly agentId: string
  readonly pending?: boolean
  readonly onConnect: (tool: ReadinessToolCandidate) => void
}

export function absentTools(item: ReadinessItem) {
  return item.blocked_tools ?? item.missing_tools ?? []
}

export function useAbsentToolNames() {
  const t = useTranslations('tool.catalog')
  return (item: ReadinessItem) =>
    absentTools(item)
      .map((name) => permissionToolName(name, t))
      .join(', ')
}

export function absenceOf(item: ReadinessItem) {
  if (item.blocked_tools) return 'skill_tool_blocked'
  return item.action?.type === 'open_skill' ? 'skill_tool_unsettled' : 'skill_tool_missing'
}

export function SkillToolFix({ item, agentId, pending, onConnect }: SkillToolFixProps) {
  const t = useTranslations('readiness.panel')
  const tools = item.candidates ?? []
  if (item.action?.type === 'open_skill')
    return <FixLink href={`/skills/${item.id}`} label={t('openSkill')} />
  if (item.action?.type !== 'link_tool') return null
  if (item.agent_id !== agentId)
    return <FixLink href={`/agents/${item.agent_id}/settings`} label={t('openSettings')} />
  if (tools.length === 0) return <FixLink href="/tools" label={t('addTool')} />
  if (tools.length === 1)
    return (
      <Button size="sm" variant="outline" disabled={pending} onClick={() => onConnect(tools[0])}>
        {t('connectTool', { name: tools[0].name })}
      </Button>
    )
  return (
    <DropdownMenu>
      <DropdownMenuTrigger render={<Button size="sm" variant="outline" disabled={pending} />}>
        {t('chooseTool')}
        <ChevronDownIcon aria-hidden />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-max max-w-80">
        {tools.map((tool) => (
          <DropdownMenuItem key={tool.id} onClick={() => onConnect(tool)}>
            {tool.name}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

function FixLink({ href, label }: { readonly href: string; readonly label: string }) {
  return (
    <Button size="sm" variant="outline" render={<Link href={href} />}>
      {label}
    </Button>
  )
}

export function SkillToolRow({
  added,
  ...fix
}: SkillToolFixProps & {
  readonly added?: ReadinessToolCandidate
}) {
  const t = useTranslations('readiness.panel')
  const absent = useAbsentToolNames()
  const { item } = fix
  return (
    <li className="flex flex-wrap items-center gap-3 rounded-md border border-border px-3 py-2">
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium">
          {item.name ?? t('counted', { kind: t('kind.skill_tool'), count: item.count ?? 1 })}
        </p>
        <p className="text-xs text-muted-foreground">
          {added
            ? t('result.skill_tool_added', { name: added.name })
            : item.name
              ? t(`result.${absenceOf(item)}`, { tools: absent(item) })
              : t('result.skill_tool_counted')}
        </p>
      </div>
      {added ? null : (
        <>
          {item.blocked_tools ? (
            <StatusChip variant="limited" label={t('chip.unavailable')} />
          ) : (
            <StatusChip variant={item.name ? 'needs_connection' : 'limited'} />
          )}
          <SkillToolFix {...fix} />
        </>
      )}
    </li>
  )
}
