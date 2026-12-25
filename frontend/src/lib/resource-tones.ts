import resourceStyle from '@/components/shared/resource-card.module.css'
import { cn } from '@/lib/utils'

export type ResourceToneName = 'mint' | 'sky' | 'violet' | 'amber' | 'rose' | 'slate'
export type ResourceCardDensity = 'compact' | 'standard' | 'rich'

export type ResourceTone = {
  name: ResourceToneName
  card: string
  icon: string
  badge: string
  dot: string
}

function resourceTone(name: ResourceToneName, dot: string): ResourceTone {
  const color = `moldy-tone-card-${name}`
  return { name, card: color, icon: color, badge: color, dot }
}

const RESOURCE_TONES: Record<ResourceToneName, ResourceTone> = {
  mint: resourceTone('mint', 'bg-status-success'),
  sky: resourceTone('sky', 'bg-status-info'),
  violet: resourceTone('violet', 'bg-status-accent'),
  amber: resourceTone('amber', 'bg-status-warn'),
  rose: resourceTone('rose', 'bg-status-danger'),
  slate: resourceTone('slate', 'bg-muted-foreground'),
}

const CATEGORY_TONES: Record<string, ResourceToneName> = {
  account: 'amber',
  api: 'sky',
  automation: 'amber',
  communication: 'violet',
  general: 'mint',
  http: 'sky',
  llm: 'mint',
  mcp: 'sky',
  oauth: 'violet',
  package: 'violet',
  productivity: 'amber',
  search: 'sky',
  skill: 'violet',
  stdio: 'sky',
  streamable_http: 'sky',
  system: 'slate',
  text: 'mint',
}

const STATUS_TONES: Record<string, ResourceToneName> = {
  active: 'mint',
  connected: 'mint',
  healthy: 'mint',
  normal: 'mint',
  auth_needed: 'amber',
  degraded: 'amber',
  expired: 'amber',
  paused: 'amber',
  disabled: 'slate',
  inactive: 'slate',
  unknown: 'slate',
  completed: 'slate',
  error: 'rose',
  failed: 'rose',
  unreachable: 'rose',
  timeout: 'rose',
  unhealthy: 'rose',
}

export const resourceMetaClassName = resourceStyle.meta
export const resourceStatusChipClassName = resourceStyle.statusChip

export function getResourceTone(name: string | null | undefined): ResourceTone {
  const key = normalizeKey(name)
  return RESOURCE_TONES[CATEGORY_TONES[key] ?? 'mint']
}

export function getStatusResourceTone(status: string | null | undefined): ResourceTone {
  const key = normalizeKey(status)
  return RESOURCE_TONES[STATUS_TONES[key] ?? 'slate']
}

export function resourceCardClassName(
  tone: ResourceTone,
  className?: string,
  options: { density?: ResourceCardDensity; interactive?: boolean } = {},
): string {
  const interactive = options.interactive ?? true
  return cn(
    'moldy-resource-card group',
    interactive && resourceStyle.cardInteractive,
    options.density &&
      {
        compact: resourceStyle.cardCompact,
        standard: resourceStyle.cardStandard,
        rich: resourceStyle.cardRich,
      }[options.density],
    tone.card,
    className,
  )
}

function normalizeKey(value: string | null | undefined): string {
  return (value ?? '').trim().toLowerCase().replaceAll('-', '_')
}
