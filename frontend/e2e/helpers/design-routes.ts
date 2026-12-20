import type { Page } from '@playwright/test'

export type DesignRoute = {
  route: string
  ready: string
  prepare?: (page: Page) => Promise<string>
}

export function designUrl(pattern: string, url: string) {
  const base = 'http://localhost'
  const target = new URL(url, base)
  const invalid = () => {
    throw new Error('Provide a local test URL for ' + pattern)
  }
  if (!url.startsWith('/') || url.startsWith('//') || target.origin !== base || url.includes('\\'))
    invalid()
  const segments = (path: string) => (path === '/' ? [] : path.slice(1).split('/'))
  const actual = segments(target.pathname).map(decodeURIComponent)
  if (actual.some((value) => !value || /[\[\]\\/]/.test(value))) invalid()
  const expected = segments(pattern)
  for (const [i, part] of expected.entries()) {
    if (part.startsWith('[[...')) return url
    if (part.startsWith('[...') && actual.length > i) return url
    if (!part.startsWith('[') && part !== actual[i]) invalid()
  }
  if (actual.length !== expected.length) invalid()
  return url
}

type StatefulRoute = { route: string; states: readonly string[] }

export const designRoutes = [
  { route: '/', ready: 'textarea[aria-label][placeholder], [data-moldy-composer-input="true"]' },
  {
    route: '/agents',
    ready:
      '[data-agents-ready="true"] [data-empty-kind], [data-agents-ready="true"] a[href^="/agents/"]:not([href^="/agents/new"])',
  },
  { route: '/skills', ready: '[data-empty-kind="first-use"], table tbody tr' },
  { route: '/approvals', ready: '[role="tabpanel"] > :is(p, ul)' },
  { route: '/settings/organization', ready: '#org-name' },
  { route: '/settings/dashboard', ready: '[data-analytics-ready="overview"]' },
  {
    route: '/agents/[agentId]/performance',
    ready: '[data-analytics-ready="performance"]',
    async prepare(page: Page) {
      const { API_BASE, loginApi, apiPostJson, isRecord } = await import('../fixtures')
      const { scriptedModelId } = await import('./scripted-model')
      const request = page.request
      const headers = await loginApi(request)
      const agent = await apiPostJson(request, API_BASE + '/api/agents', headers, {
        name: 'Performance',
        model_id: await scriptedModelId(request),
        system_prompt: 'Summarize documents.',
      })
      if (!isRecord(agent) || typeof agent.id !== 'string') throw new Error('Missing agent')
      return `/agents/${agent.id}/performance`
    },
  },
  {
    route: '/agents/[agentId]/conversations/[conversationId]',
    states: [
      'Start card',
      'Waiting, ended, queue and composer',
      'Interrupted connection',
      'Multiple interrupted connections',
      'Non-resumable connection',
      'Skipped tools',
    ],
  },
  { route: '/agents/[agentId]/settings', states: ['Tool information preview'] },
  { route: '/tools', states: ['Tool test connection', 'Skill key dialog'] },
  { route: '/settings/schedules', states: ['Schedule stop reason'] },
  { route: '/shared/[shareId]', states: ['Public connection notice'] },
] as const satisfies readonly (DesignRoute | StatefulRoute)[]

export const designPages = designRoutes.filter((entry) => 'ready' in entry)
export const designStateRoutes = designRoutes.filter((entry) => 'states' in entry)
