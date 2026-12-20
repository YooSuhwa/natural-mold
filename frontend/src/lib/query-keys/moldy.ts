export const moldyQueryKeys = {
  drafts: (org: string, user: string, generation: number) =>
    ['moldy', org, user, 'drafts', generation] as const,
  draft: (org: string, user: string, generation: number, id: string) =>
    ['moldy', org, user, 'draft', generation, id] as const,
  briefings: (org: string, user: string, cid: string, generation: number) =>
    ['moldy', org, user, 'briefings', cid, generation] as const,
  picker: (scope: string, conversation: string | undefined, category: string, query: string) =>
    ['moldy', scope, 'picker', conversation, category, query] as const,
  inline: (scope: string, trigger: string, query: string) =>
    ['moldy', scope, 'inline', trigger, query] as const,
  history: (org: string, user: string, scope: string, query: string, ref: string) =>
    ['moldy', org, user, scope, 'history', query, ref] as const,
  recipientSkills: (
    org: string,
    user: string,
    cid: string | null,
    id: string,
    revision: string,
    query: string,
  ) => ['moldy', org, user, 'recipientSkills', cid, id, revision, query] as const,
  createdSkills: (org: string, user: string, cid: string | null, work: string, query: string) =>
    ['moldy', org, user, 'createdSkills', cid, work, query] as const,
  searchReturn: (org: string, user: string, scope: string, generation: number) =>
    ['moldy', org, user, 'search-return', scope, generation] as const,
  search: (org: string, user: string, cid: string | null, query: string) =>
    ['moldy', org, user, 'search', cid, query] as const,
  work: (org: string, user: string, cid: string, revision: number) =>
    ['moldy', org, user, 'work', cid, revision] as const,
  progress: (org: string, user: string, cid: string, jobId: string, state: string) =>
    ['moldy', org, user, 'progress', cid, jobId, state] as const,
  starters: (scope: string) => ['moldy', scope, 'starters'] as const,
  home: (orgId: string, owner: string) => ['moldy', orgId, owner, 'home'] as const,
}
