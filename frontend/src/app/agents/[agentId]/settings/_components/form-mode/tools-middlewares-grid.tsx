'use client'

import { useState, useMemo } from 'react'
import { useTranslations } from 'next-intl'
import { WrenchIcon, LayersIcon, ServerIcon, SparklesIcon } from 'lucide-react'
import { useAgentAccess, withLinked } from '@/components/agent/agent-access-context'
import { ErrorState } from '@/components/shared/error-state'
import { Skeleton } from '@/components/ui/skeleton'
import { middlewareTypesMissingFromCatalog } from '@/lib/agents/middleware-catalog'
import { useAttachableTools } from '@/lib/hooks/use-attachable-tools'
import { useSkills } from '@/lib/hooks/use-skills'
import { useAllMcpTools } from '@/lib/hooks/use-mcp-servers'
import { useMiddlewares } from '@/lib/hooks/use-middlewares'
import { ToolsSkillsDialog } from '../dialogs/tools-skills-dialog'
import { MiddlewaresDialog } from '../dialogs/add-middleware-modal'
import { EditOnlyAddButton, Row } from './grid-controls'

export interface ToolPins {
  tool: ReadonlySet<string>
  mcp: ReadonlySet<string>
  toggle: (kind: 'tool' | 'mcp', id: string) => void
}

interface ToolsMiddlewaresGridProps {
  pins?: ToolPins
  selectedToolIds: Set<string>
  onToggleTool: (id: string) => void
  selectedMcpToolIds: Set<string>
  onToggleMcpTool: (id: string) => void
  selectedSkillIds: Set<string>
  onToggleSkill: (id: string) => void
  selectedMiddlewareTypes: Set<string>
  onToggleMiddleware: (type: string) => void
}

export function ToolsMiddlewaresGrid({
  pins,
  selectedToolIds,
  onToggleTool,
  selectedMcpToolIds,
  onToggleMcpTool,
  selectedSkillIds,
  onToggleSkill,
  selectedMiddlewareTypes,
  onToggleMiddleware,
}: ToolsMiddlewaresGridProps) {
  return (
    <div className="grid shrink-0 grid-cols-1 gap-4 md:grid-cols-2">
      <ToolsSkillsBox
        pins={pins}
        selectedToolIds={selectedToolIds}
        onToggleTool={onToggleTool}
        selectedMcpToolIds={selectedMcpToolIds}
        onToggleMcpTool={onToggleMcpTool}
        selectedSkillIds={selectedSkillIds}
        onToggleSkill={onToggleSkill}
      />
      <MiddlewaresBox
        selectedMiddlewareTypes={selectedMiddlewareTypes}
        onToggleMiddleware={onToggleMiddleware}
      />
    </div>
  )
}

interface ChipItem {
  key: string
  id: string
  kind: 'tool' | 'mcp' | 'skill'
  name: string
  callName?: string | null
  unsupportedStdio?: boolean
  onRemove: () => void
}

function ToolsSkillsBox({
  pins,
  selectedToolIds,
  onToggleTool,
  selectedMcpToolIds,
  onToggleMcpTool,
  selectedSkillIds,
  onToggleSkill,
}: {
  pins?: ToolPins
  selectedToolIds: Set<string>
  onToggleTool: (id: string) => void
  selectedMcpToolIds: Set<string>
  onToggleMcpTool: (id: string) => void
  selectedSkillIds: Set<string>
  onToggleSkill: (id: string) => void
}) {
  const t = useTranslations('agent.settings.toolsSkills')
  const mcp = useTranslations('mcp.detail')
  const [open, setOpen] = useState(false)
  const { data: tools } = useAttachableTools(selectedToolIds)
  const { data: skills } = useSkills()
  const { data: mcpTools } = useAllMcpTools()

  const { links } = useAgentAccess()
  const ta = useTranslations('agent.settings')

  const isLoading = !tools || !skills || !mcpTools
  const selectedTools = useMemo(
    () =>
      tools ? withLinked(tools, links.tools).filter((tool) => selectedToolIds.has(tool.id)) : [],
    [tools, links.tools, selectedToolIds],
  )
  const selectedMcpTools = useMemo(
    () =>
      mcpTools
        ? withLinked(mcpTools, links.mcpTools).filter((mt) => selectedMcpToolIds.has(mt.id))
        : [],
    [mcpTools, links.mcpTools, selectedMcpToolIds],
  )
  const selectedSkills = useMemo(
    () =>
      skills
        ? withLinked(skills, links.skills).filter((skill) => selectedSkillIds.has(skill.id))
        : [],
    [skills, links.skills, selectedSkillIds],
  )
  const items: ChipItem[] = useMemo(() => {
    const toolNames = new Map(links.tools.map((tool) => [tool.id, tool.call_name]))
    const mcpLinks = new Map(links.mcpTools.map((tool) => [tool.id, tool]))
    const toolItems: ChipItem[] = selectedTools.map((tool) => ({
      key: `tool:${tool.id}`,
      id: tool.id,
      kind: 'tool',
      name: tool.name,
      callName: toolNames.get(tool.id),
      onRemove: () => onToggleTool(tool.id),
    }))
    const mcpItems: ChipItem[] = selectedMcpTools.map((mt) => ({
      key: `mcp:${mt.id}`,
      id: mt.id,
      kind: 'mcp',
      name: mt.name,
      callName: mcpLinks.get(mt.id)?.call_name,
      unsupportedStdio: mcpLinks.get(mt.id)?.unsupported_stdio,
      onRemove: () => onToggleMcpTool(mt.id),
    }))
    const skillItems: ChipItem[] = selectedSkills.map((skill) => ({
      key: `skill:${skill.id}`,
      id: skill.id,
      kind: 'skill',
      name: skill.name,
      onRemove: () => onToggleSkill(skill.id),
    }))
    return [...toolItems, ...mcpItems, ...skillItems]
  }, [
    links.tools,
    links.mcpTools,
    selectedTools,
    selectedMcpTools,
    selectedSkills,
    onToggleTool,
    onToggleMcpTool,
    onToggleSkill,
  ])
  const repeated = useMemo(() => {
    const names = items.map((item) => item.name)
    return new Set(names.filter((name, at) => names.indexOf(name) !== at))
  }, [items])

  const isEmpty = items.length === 0

  return (
    <div className="rounded-lg border">
      <div className="flex items-center justify-between border-b px-4 py-2">
        <div className="flex min-w-0 items-center gap-2">
          <WrenchIcon className="size-4 shrink-0 text-muted-foreground" />
          <span className="shrink-0 text-sm font-medium">{t('title')}</span>
          {!isLoading && !isEmpty && (
            <span className="truncate text-xs text-muted-foreground">
              {t('toolsCount', { n: selectedTools.length })} ·{' '}
              {t('mcpCount', { n: selectedMcpTools.length })} ·{' '}
              {t('skillsCount', { n: selectedSkills.length })}
            </span>
          )}
        </div>
        <EditOnlyAddButton label={t('addLabel')} onClick={() => setOpen(true)} />
      </div>
      {isLoading ? (
        <div className="p-3">
          <Skeleton className="h-12 w-full" />
        </div>
      ) : isEmpty ? (
        <div className="px-4 py-6 text-center text-sm text-muted-foreground">{t('empty')}</div>
      ) : (
        <div className="max-h-44 divide-y overflow-y-auto">
          {items.map((item) => (
            <Row
              key={item.key}
              icon={
                item.kind === 'tool' ? (
                  <WrenchIcon className="moldy-status-accent moldy-status-icon size-3.5" />
                ) : item.kind === 'mcp' ? (
                  <ServerIcon className="moldy-status-info moldy-status-icon size-3.5" />
                ) : (
                  <SparklesIcon className="moldy-status-success moldy-status-icon size-3.5" />
                )
              }
              name={item.name}
              callName={
                item.callName && (item.callName !== item.name || repeated.has(item.name))
                  ? t('callName', { name: item.callName })
                  : undefined
              }
              warning={item.unsupportedStdio ? mcp('unsupportedStdio') : undefined}
              note={links.sharedIds.has(item.id) ? ta('sharedLink') : undefined}
              pin={
                pins && !item.unsupportedStdio && item.kind !== 'skill'
                  ? {
                      selected: pins[item.kind].has(item.id),
                      label: t('alwaysShow', { name: item.callName ?? item.name }),
                      toggle: () => pins.toggle(item.kind === 'mcp' ? 'mcp' : 'tool', item.id),
                    }
                  : undefined
              }
              onRemove={item.onRemove}
            />
          ))}
        </div>
      )}
      <ToolsSkillsDialog
        open={open}
        onOpenChange={setOpen}
        allTools={tools ?? []}
        selectedToolIds={selectedToolIds}
        onToggleTool={onToggleTool}
        selectedMcpToolIds={selectedMcpToolIds}
        onToggleMcpTool={onToggleMcpTool}
        allSkills={skills ?? []}
        selectedSkillIds={selectedSkillIds}
        onToggleSkill={onToggleSkill}
        defaultTab="tools"
      />
    </div>
  )
}

function MiddlewaresBox({
  selectedMiddlewareTypes,
  onToggleMiddleware,
}: {
  selectedMiddlewareTypes: Set<string>
  onToggleMiddleware: (type: string) => void
}) {
  const t = useTranslations('agent.settings')
  const tc = useTranslations('common')
  const tm = useTranslations('agent.visualSettings.addMiddlewaresDialog')
  const [open, setOpen] = useState(false)
  const { data: middlewares, isError, refetch } = useMiddlewares()
  const { ownerOnly } = useAgentAccess()
  const lockedNote = (type: string) => (ownerOnly.has(type) ? t('ownerOnly.note') : undefined)

  const selected = middlewares?.filter((mw) => selectedMiddlewareTypes.has(mw.type)) ?? []
  const missing = middlewareTypesMissingFromCatalog(selectedMiddlewareTypes, middlewares)

  return (
    <div className="rounded-lg border">
      <div className="flex items-center justify-between border-b px-4 py-2">
        <div className="flex items-center gap-2">
          <LayersIcon className="size-4 text-muted-foreground" />
          <span className="text-sm font-medium">{t('middlewares')}</span>
        </div>
        <EditOnlyAddButton label={tc('add')} onClick={() => setOpen(true)} />
      </div>
      <p className="px-4 pt-3 text-xs text-muted-foreground">{t('middlewaresHelp')}</p>
      {!middlewares ? (
        <div className="p-3">
          {isError ? (
            <ErrorState title={tm('loadFailed')} onRetry={() => void refetch()} />
          ) : (
            <Skeleton className="h-12 w-full" />
          )}
        </div>
      ) : selected.length + missing.length === 0 ? (
        <div className="px-4 py-6 text-center text-sm text-muted-foreground">
          {t('middlewaresEmpty')}
        </div>
      ) : (
        <div className="max-h-44 divide-y overflow-y-auto">
          {selected.map((mw) => (
            <Row
              key={mw.type}
              icon={<LayersIcon className="size-3.5 text-muted-foreground" />}
              name={mw.display_name}
              note={mw.disabled_reason ? tm('disabledShort') : undefined}
              locked={lockedNote(mw.type)}
              onRemove={() => onToggleMiddleware(mw.type)}
            />
          ))}
          {missing.map((type) => (
            <Row
              key={type}
              icon={<LayersIcon className="size-3.5 text-muted-foreground" />}
              name={type}
              note={tm('missingShort')}
              locked={lockedNote(type)}
              onRemove={() => onToggleMiddleware(type)}
            />
          ))}
        </div>
      )}
      <MiddlewaresDialog
        open={open}
        onOpenChange={setOpen}
        selectedTypes={selectedMiddlewareTypes}
        onToggleMiddleware={onToggleMiddleware}
      />
    </div>
  )
}
