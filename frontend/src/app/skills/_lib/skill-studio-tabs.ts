export type SkillStudioTab = 'list' | 'builder' | 'evaluation' | 'versions' | 'source' | 'settings'

export const SKILL_STUDIO_TABS: readonly SkillStudioTab[] = [
  'list',
  'builder',
  'evaluation',
  'versions',
  'source',
  'settings',
]

export type SkillScopedStudioTab = Exclude<SkillStudioTab, 'list' | 'builder'>

const SKILL_SCOPED_TABS: ReadonlySet<string> = new Set([
  'evaluation',
  'versions',
  'source',
  'settings',
])

export function isSkillScopedStudioTab(value: string): value is SkillScopedStudioTab {
  return SKILL_SCOPED_TABS.has(value)
}

export type SkillStudioContext = {
  readonly activeTab: SkillStudioTab
  readonly skillId: string | null
  readonly sessionId: string | null
}

export function deriveSkillStudioContext(pathname: string | null | undefined): SkillStudioContext {
  const segments = (pathname ?? '').split('/').filter(Boolean)
  if (segments[0] !== 'skills' || segments.length === 1) {
    return { activeTab: 'list', skillId: null, sessionId: null }
  }
  if (segments[1] === 'builder') {
    return { activeTab: 'builder', skillId: null, sessionId: segments[2] ?? null }
  }
  const tab = segments[2]
  return {
    activeTab: tab !== undefined && isSkillScopedStudioTab(tab) ? tab : 'source',
    skillId: segments[1],
    sessionId: null,
  }
}

export function skillStudioTabHref(tab: SkillStudioTab, skillId: string | null): string | null {
  if (tab === 'list') return '/skills'
  if (tab === 'builder') {
    return skillId ? `/skills/builder?skillId=${encodeURIComponent(skillId)}` : '/skills/builder'
  }
  if (!skillId) return null
  return `/skills/${encodeURIComponent(skillId)}/${tab}`
}

export function legacyDetailTabToStudioTab(tab: string | null | undefined): SkillScopedStudioTab {
  switch (tab) {
    case 'evaluation':
      return 'evaluation'
    case 'history':
      return 'versions'
    case 'credentials':
    case 'metadata':
      return 'settings'
    default:
      return 'source'
  }
}
