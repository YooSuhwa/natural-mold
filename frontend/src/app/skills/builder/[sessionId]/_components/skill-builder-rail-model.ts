import type { SkillDraftBrief } from '@/lib/stores/chat-skill-builder'
import type { SkillBuilderFileEntry } from '@/lib/types/skill-builder'

export type StatusTone = 'pass' | 'good' | 'warn' | 'error' | 'pending' | 'none'

export interface StatusRow {
  readonly key: 'frontmatter' | 'moldyMetadata' | 'trigger' | 'secrets' | 'other'
  readonly tone: StatusTone
  readonly detail: string | null
  readonly count?: number
}

export interface HeadState {
  readonly tone: 'pending' | 'pass' | 'warn' | 'error'
  readonly errorCount: number
  readonly warningCount: number
}

interface ValidationIssue {
  readonly code: string
  readonly severity: string
  readonly message: string
  readonly path?: string | null
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function parseIssues(validation: unknown): ValidationIssue[] {
  if (!isRecord(validation) || !Array.isArray(validation.issues)) return []
  const issues: ValidationIssue[] = []
  for (const raw of validation.issues) {
    if (!isRecord(raw)) continue
    const code = typeof raw.code === 'string' ? raw.code : ''
    const severity = typeof raw.severity === 'string' ? raw.severity : 'info'
    const message = typeof raw.message === 'string' ? raw.message : ''
    if (!code) continue
    issues.push({
      code,
      severity,
      message,
      path: typeof raw.path === 'string' ? raw.path : null,
    })
  }
  return issues
}

export function deriveHeadState(validation: unknown): HeadState {
  if (!isRecord(validation)) {
    return { tone: 'pending', errorCount: 0, warningCount: 0 }
  }
  const errorCount = typeof validation.error_count === 'number' ? validation.error_count : 0
  const warningCount = typeof validation.warning_count === 'number' ? validation.warning_count : 0
  if (errorCount > 0) return { tone: 'error', errorCount, warningCount }
  if (warningCount > 0) return { tone: 'warn', errorCount, warningCount }
  return { tone: 'pass', errorCount, warningCount }
}

function rowTone(matched: ValidationIssue[], passTone: StatusTone): StatusTone {
  if (matched.some((issue) => issue.severity === 'error')) return 'error'
  if (matched.some((issue) => issue.severity === 'warning')) return 'warn'
  return passTone
}

function firstMessage(matched: ValidationIssue[]): string | null {
  const significant = matched.find((issue) => issue.severity !== 'info')
  return significant?.message ?? null
}

export function deriveStatusRows(validation: unknown): StatusRow[] {
  if (!isRecord(validation)) {
    return [
      { key: 'frontmatter', tone: 'pending', detail: null },
      { key: 'moldyMetadata', tone: 'pending', detail: null },
      { key: 'trigger', tone: 'pending', detail: null },
      { key: 'secrets', tone: 'pending', detail: null },
    ]
  }
  const issues = parseIssues(validation)
  const byPrefix = (prefixes: string[]) =>
    issues.filter((issue) => prefixes.some((prefix) => issue.code.startsWith(prefix)))

  const frontmatter = byPrefix(['SKILL_MD_', 'INVALID_PATH'])
  const moldyMetadata = byPrefix([
    'MOLDY_METADATA',
    'MOLDY_ONLY_FRONTMATTER',
    'CREDENTIAL_REQUIREMENT',
    'CREDENTIAL_ENV_',
    'UNKNOWN_CREDENTIAL_',
    'NETWORK_PROFILE_MISSING',
  ])
  const trigger = byPrefix(['WEAK_TRIGGER_DESCRIPTION', 'SCAFFOLDING_MARKER'])
  const secrets = byPrefix(['SECRET_DETECTED'])
  const bucketed = new Set([...frontmatter, ...moldyMetadata, ...trigger, ...secrets])
  const other = issues.filter((issue) => !bucketed.has(issue) && issue.severity !== 'info')

  const rows: StatusRow[] = [
    { key: 'frontmatter', tone: rowTone(frontmatter, 'pass'), detail: firstMessage(frontmatter) },
    {
      key: 'moldyMetadata',
      tone: rowTone(moldyMetadata, 'pass'),
      detail: firstMessage(moldyMetadata),
    },
    { key: 'trigger', tone: rowTone(trigger, 'good'), detail: firstMessage(trigger) },
    { key: 'secrets', tone: rowTone(secrets, 'pass'), detail: firstMessage(secrets) },
  ]
  if (other.length > 0) {
    rows.push({
      key: 'other',
      tone: rowTone(other, 'pass'),
      detail: firstMessage(other),
      count: other.length,
    })
  }
  return rows
}

export interface RailFileEntry {
  readonly path: string
  readonly size: number
}

export function mergeRailFiles(
  brief: SkillDraftBrief | undefined,
  apiFiles: readonly SkillBuilderFileEntry[] | undefined,
): RailFileEntry[] {
  if (brief && brief.files.length > 0) {
    return brief.files.map((file) => ({ path: file.path, size: file.size }))
  }
  return (apiFiles ?? []).map((file) => ({ path: file.path, size: file.size }))
}

export function hasScripts(files: readonly RailFileEntry[]): boolean {
  return files.some((file) => file.path.startsWith('scripts/'))
}

export function hasEvals(files: readonly RailFileEntry[]): boolean {
  return files.some((file) => file.path === 'evals/evals.json')
}
