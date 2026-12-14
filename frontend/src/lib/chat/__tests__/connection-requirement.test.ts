import { describe, expect, it } from 'vitest'

import { ApiError } from '@/lib/api/errors'
import type { AgentReadiness } from '@/lib/types/readiness'

import {
  bindingTargetOf,
  checkFailedStatus,
  connectionBodyKey,
  connectionCompletionStatus,
  connectionDefinitionKey,
  connectionItemState,
  connectionPrimaryAction,
  connectionReadinessVerdict,
  connectionRecheckOutcome,
  connectionReasonCopyKey,
  connectionRequirementsOf,
  parseConnectionDetails,
  parseConnectionRequirement,
  parseConnectionRequirementList,
  hasApiKeyItem,
  refusalStatusOf,
  skillTargetOf,
  skippedItemKind,
  sortConnectionRequirements,
} from '../connection-requirement'
import { connectionRequirement, wireRequirement } from './connection-requirement-fixtures'

type Raw = Record<string, unknown>
const req = connectionRequirement

function readiness(...items: AgentReadiness['items']): AgentReadiness {
  return { overall: 'needs_connection', items }
}

describe('parseConnectionRequirement', () => {
  it('reads a v1 requirement and is stable when parsed twice', () => {
    const parsed = req(
      { reason: 'scope_upgrade' },
      { kind: 'oauth', credential_id: 'c-1', scope: 'read:page' },
    )
    expect(parsed).toEqual({
      version: 1,
      reason: 'scope_upgrade',
      phase: 'admission',
      required: true,
      resource: { type: 'mcp_server', id: 'srv-1', name: 'Confluence' },
      tool_names: ['confluence_search'],
      fixable_by: 'me',
      connect: {
        kind: 'oauth',
        credential_id: 'c-1',
        definition_key: 'mcp_oauth2',
        scope: 'read:page',
        owner_notified: false,
        owner_has_credential: false,
      },
    })
    expect(parseConnectionRequirement(parsed)).toEqual(parsed)
  })

  it('accepts the public owner shape without id, tool names or definition key (1-A16)', () => {
    const parsed = parseConnectionRequirement({
      version: 1,
      reason: 'owner_repair',
      phase: 'admission',
      required: true,
      resource: { type: 'mcp_server', name: 'Slack' },
      tool_names: [],
      fixable_by: 'owner',
      connect: {
        kind: 'notify_owner',
        credential_id: null,
        scope: null,
        owner_notified: false,
        owner_has_credential: true,
      },
    })
    expect(parsed?.resource).toEqual({ type: 'mcp_server', id: null, name: 'Slack' })
    expect(parsed?.connect.definition_key).toBeNull()
    expect(parsed?.connect.owner_has_credential).toBe(true)
  })

  it('never keeps a credential id or scope on items that are not the viewer own', () => {
    const parsed = req(
      { reason: 'transient', fixable_by: 'owner' },
      { kind: 'none', credential_id: 'c-other', scope: 'x' },
    )
    expect(parsed.connect.credential_id).toBeNull()
    expect(parsed.connect.scope).toBeNull()
  })

  it('rejects unknown versions, reasons and kinds instead of guessing', () => {
    expect(parseConnectionRequirement(wireRequirement({ version: 2 }))).toBeNull()
    expect(parseConnectionRequirement(wireRequirement({ reason: 'permission' }))).toBeNull()
    expect(parseConnectionRequirement(wireRequirement({}, { kind: 'magic' }))).toBeNull()
    expect(parseConnectionRequirement('credential_binding_required')).toBeNull()
  })

  it('drops only the bad items of a list', () => {
    const list = parseConnectionRequirementList([
      wireRequirement(),
      { version: 1 },
      wireRequirement({}, {}, { id: 'srv-2', name: 'Jira' }),
    ])
    expect(list.map((item) => item.resource.name)).toEqual(['Confluence', 'Jira'])
    expect(parseConnectionRequirementList(null)).toEqual([])
  })
})

describe('error details', () => {
  it('reads error.details.connection.requirements', () => {
    const details = {
      resources: [{ id: 'srv-1' }],
      connection: { requirements: [wireRequirement()] },
    }
    expect(parseConnectionDetails(details)).toHaveLength(1)
    const error = new ApiError(409, 'credential_binding_required', 'Connect', details)
    expect(connectionRequirementsOf(error)).toHaveLength(1)
  })

  it('finds nothing without details.connection, so old servers keep today behavior (1-A18)', () => {
    expect(parseConnectionDetails({ resources: [{ id: 'srv-1' }] })).toEqual([])
    expect(
      connectionRequirementsOf(new ApiError(409, 'credential_binding_required', 'Connect', {})),
    ).toEqual([])
    expect(connectionRequirementsOf(new Error('nope'))).toEqual([])
  })
})

describe('ordering', () => {
  it('puts required items first, then sorts by name', () => {
    const sorted = sortConnectionRequirements([
      req({ required: false }, {}, { id: 'a', name: 'Asana' }),
      req({}, {}, { id: 'z', name: 'Zendesk' }),
      req({}, {}, { id: 'b', name: 'Box' }),
    ])
    expect(sorted.map((item) => item.resource.name)).toEqual(['Box', 'Zendesk', 'Asana'])
  })
})

describe('copy selection', () => {
  it('picks the reason copy, with the key variant for api keys', () => {
    expect(connectionReasonCopyKey(req())).toBe('missing')
    expect(connectionReasonCopyKey(req({ reason: 'expired' }, { kind: 'oauth' }))).toBe('expired')
    expect(connectionReasonCopyKey(req({ reason: 'expired' }, { kind: 'api_key' }))).toBe(
      'expiredKey',
    )
    expect(connectionReasonCopyKey(req({ reason: 'scope_upgrade' }, { kind: 'oauth' }))).toBe(
      'scopeUpgrade',
    )
    expect(connectionReasonCopyKey(req({ reason: 'transient' }, { kind: 'none' }))).toBe(
      'transient',
    )
  })

  it('tells the owner cases apart by owner_notified and owner_has_credential (1-A20)', () => {
    const owner = (connect: Raw) =>
      req({ reason: 'owner_repair', fixable_by: 'owner' }, { kind: 'notify_owner', ...connect })
    expect(
      connectionReasonCopyKey(owner({ owner_notified: true, owner_has_credential: true })),
    ).toBe('ownerRepair')
    expect(connectionReasonCopyKey(owner({ owner_has_credential: true }))).toBe('ownerRepairManual')
    expect(connectionReasonCopyKey(owner({ owner_has_credential: false }))).toBe('ownerSetup')
  })

  it('uses the optional copy only for optional in-run items', () => {
    const optional = req({ required: false })
    expect(connectionReasonCopyKey(optional, 'inrun')).toBe('optional')
    expect(connectionReasonCopyKey(optional, 'start')).toBe('missing')
  })

  it('uses the noContinue bodies on surfaces that do not continue', () => {
    expect(connectionBodyKey(req(), 'noContinue')).toBe('noContinue')
    expect(
      connectionBodyKey(
        req({ reason: 'owner_repair', fixable_by: 'owner' }, { kind: 'notify_owner' }),
        'noContinue',
      ),
    ).toBe('noContinueOwner')
    expect(connectionBodyKey(req({ reason: 'transient' }, { kind: 'none' }), 'noContinue')).toBe(
      'noContinueTransient',
    )
    expect(connectionBodyKey(req(), 'failed')).toBe('missing')
  })

  it('gives skipped rows a button only when the viewer can connect', () => {
    expect(skippedItemKind(req({ required: false }))).toBe('connect')
    expect(skippedItemKind(req({ reason: 'transient' }, { kind: 'none' }))).toBe('skippedTransient')
    expect(
      skippedItemKind(
        req({ reason: 'owner_repair', fixable_by: 'owner' }, { kind: 'notify_owner' }),
      ),
    ).toBe('skippedOwner')
  })
})

describe('primary action', () => {
  it('follows connect.kind', () => {
    expect(connectionPrimaryAction(req({}, { kind: 'oauth', credential_id: 'c-1' }))).toBe('oauth')
    expect(
      connectionPrimaryAction(req({ reason: 'expired' }, { kind: 'oauth', credential_id: 'c-1' })),
    ).toBe('oauthReconnect')
    expect(
      connectionPrimaryAction(
        req({ reason: 'scope_upgrade' }, { kind: 'oauth', credential_id: 'c-1', scope: 's' }),
      ),
    ).toBe('oauthScope')
    expect(connectionPrimaryAction(req())).toBe('binding')
    expect(connectionPrimaryAction(req({ reason: 'expired' }, { kind: 'api_key' }))).toBe('apiKey')
    expect(
      connectionPrimaryAction(
        req({ reason: 'owner_repair', fixable_by: 'owner' }, { kind: 'notify_owner' }),
      ),
    ).toBe('recheck')
    expect(connectionPrimaryAction(req({ reason: 'transient' }, { kind: 'none' }))).toBe('retry')
  })

  it('falls back to binding for an oauth item without a credential, and to recheck without id', () => {
    expect(connectionPrimaryAction(req({}, { kind: 'oauth' }))).toBe('binding')
    expect(connectionPrimaryAction(req({}, { kind: 'binding' }, { id: null }))).toBe('recheck')
    expect(bindingTargetOf(req({}, {}, { type: 'skill' }))).toBeNull()
    expect(bindingTargetOf(req())).toEqual({
      resourceType: 'mcp_server',
      resourceId: 'srv-1',
      resourceName: 'Confluence',
      definitionKey: 'mcp_oauth2',
    })
  })

  it('picks the check-failed copy by kind', () => {
    expect(checkFailedStatus(req({}, { kind: 'oauth', credential_id: 'c-1' }))).toBe(
      'checkFailedOauth',
    )
    expect(checkFailedStatus(req())).toBe('checkFailedSetup')
    expect(
      checkFailedStatus(
        req({ reason: 'owner_repair', fixable_by: 'owner' }, { kind: 'notify_owner' }),
      ),
    ).toBe('checkFailedOwner')
  })

  it('has no check-failed copy for a transient or optional item (copy-4)', () => {
    expect(checkFailedStatus(req({ reason: 'transient' }, { kind: 'none' }))).toBeNull()
    expect(checkFailedStatus(req({ required: false }))).toBeNull()
  })

  it('picks the refusal status from the first required item that is not transient', () => {
    const transient = req({ reason: 'transient' }, { kind: 'none' }, { id: 'srv-0', name: 'A' })
    const optional = req({ required: false }, { kind: 'oauth', credential_id: 'c' }, { name: 'B' })
    const owner = req(
      { reason: 'owner_repair', fixable_by: 'owner' },
      { kind: 'notify_owner' },
      { id: null, name: 'Z' },
    )
    expect(refusalStatusOf([transient])).toBeNull()
    expect(refusalStatusOf([optional, transient])).toBeNull()
    expect(refusalStatusOf([optional, transient, owner])).toBe('checkFailedOwner')
    expect(refusalStatusOf([])).toBeNull()
  })

  it('knows when a card registers a key', () => {
    expect(hasApiKeyItem([req()])).toBe(false)
    expect(
      hasApiKeyItem([req(), req({}, { kind: 'api_key' }, { id: 'tool-1', type: 'tool' })]),
    ).toBe(true)
    expect(hasApiKeyItem([req({}, { kind: 'api_key' }, { id: null })])).toBe(false)
  })
})

describe('readiness verdict (decision 3)', () => {
  const ready = (id: string, name = 'Confluence') =>
    ({ kind: 'mcp_server', id, name, required: true, result: 'ready' }) as const

  const notConnected = (id: string) =>
    ({
      ...ready(id),
      result: 'connect_by_me',
      credential: { mode: 'per_user', status: 'missing' },
    }) as const

  it('matches readiness by kind and resource id', () => {
    const item = req()
    expect(connectionItemState(item, readiness(ready('srv-1')), { surface: 'start' })).toBe('ready')
    expect(connectionItemState(item, readiness(notConnected('srv-1')), { surface: 'start' })).toBe(
      'pending',
    )
    expect(
      connectionItemState(item, readiness({ ...ready('srv-1'), kind: 'tool' }), {
        surface: 'start',
      }),
    ).toBe('unverifiable')
  })

  it('never matches a same-named server with another id (1-A11)', () => {
    const verdict = connectionReadinessVerdict([req()], readiness(ready('srv-2', 'Confluence')), {
      surface: 'start',
    })
    expect(verdict.ready).toBe(false)
    expect(verdict.pending).toHaveLength(0)
    expect(verdict.unverifiable).toHaveLength(1)
  })

  it('counts an item ready for a viewer who sees ready items only as a count row', () => {
    const counted = readiness(
      { kind: 'llm_model', required: true, result: 'ready', count: 1 },
      { kind: 'mcp_server', required: true, result: 'ready', count: 2 },
    )
    expect(connectionItemState(req(), counted, { surface: 'inrun' })).toBe('ready')
    expect(connectionReadinessVerdict([req()], counted, { surface: 'start' }).ready).toBe(true)
    const stillListed = readiness(notConnected('srv-1'), {
      kind: 'mcp_server',
      required: true,
      result: 'ready',
      count: 1,
    })
    expect(connectionItemState(req(), stillListed, { surface: 'start' })).toBe('pending')
    const otherKind = readiness({ kind: 'tool', required: true, result: 'ready', count: 1 })
    expect(connectionItemState(req(), otherKind, { surface: 'start' })).toBe('unverifiable')
  })

  it('waits for every required item (1-A19)', () => {
    const items = [
      req(),
      req({}, { kind: 'oauth', credential_id: 'c-1' }, { id: 'srv-2', name: 'Jira' }),
    ]
    expect(
      connectionReadinessVerdict(items, readiness(ready('srv-1')), { surface: 'start' }).ready,
    ).toBe(false)
    expect(
      connectionReadinessVerdict(items, readiness(ready('srv-1'), ready('srv-2', 'Jira')), {
        surface: 'start',
      }).ready,
    ).toBe(true)
  })

  it('leaves items without id unverifiable at start and ignores them in run', () => {
    const owner = req(
      { reason: 'owner_repair', fixable_by: 'owner' },
      { kind: 'notify_owner' },
      { id: null, name: 'Confluence' },
    )
    const named = readiness(ready('srv-1', 'Confluence'))
    expect(connectionItemState(owner, named, { surface: 'start' })).toBe('unverifiable')
    expect(connectionItemState(owner, named, { surface: 'inrun' })).toBe('ignored')
    expect(connectionReadinessVerdict([owner], named, { surface: 'inrun' }).ready).toBe(true)
  })

  it('counts a scope upgrade done only after its OAuth completion', () => {
    const scope = req(
      { reason: 'scope_upgrade' },
      { kind: 'oauth', credential_id: 'c-1', scope: 's' },
    )
    const r = readiness(ready('srv-1'))
    expect(connectionItemState(scope, r, { surface: 'inrun' })).toBe('unverifiable')
    expect(connectionItemState(scope, r, { surface: 'inrun', completed: true })).toBe('ready')
    expect(
      connectionReadinessVerdict([scope], r, { surface: 'inrun', completed: new Set([0]) }).ready,
    ).toBe(true)
  })

  it('does not gate on optional or transient items', () => {
    const items = [req({ required: false }), req({ reason: 'transient' }, { kind: 'none' })]
    expect(connectionReadinessVerdict(items, readiness(), { surface: 'start' }).ready).toBe(true)
  })

  it('waits for an optional item on the in-run card, whose tool call asked for it (3-4, 1-6)', () => {
    const optional = req({ phase: 'in_run', required: false })
    const missing = readiness(notConnected('srv-1'))
    expect(connectionItemState(optional, missing, { surface: 'start' })).toBe('ignored')
    expect(connectionItemState(optional, missing, { surface: 'inrun' })).toBe('pending')
    expect(connectionItemState(optional, readiness(ready('srv-1')), { surface: 'inrun' })).toBe(
      'ready',
    )
    const verdict = connectionReadinessVerdict([optional], missing, { surface: 'inrun' })
    expect(verdict.ready).toBe(false)
    expect(connectionRecheckOutcome(verdict, true)).toBe('checkFailedSetup')
    expect(connectionCompletionStatus(optional, verdict)).toBe('checkFailedSetup')
    expect(checkFailedStatus(optional)).toBeNull()
  })

  it('says how readiness was read', () => {
    expect(connectionReadinessVerdict([req()], readiness(), { surface: 'start' }).read).toBe('ok')
    expect(connectionReadinessVerdict([req()], null, { surface: 'start' }).read).toBe('none')
    expect(
      connectionReadinessVerdict([req()], null, { surface: 'start', read: 'failed' }).read,
    ).toBe('failed')
  })
})

describe('recheck outcome (decision 2, 1-A10b)', () => {
  const owner = req(
    { reason: 'owner_repair', fixable_by: 'owner' },
    { kind: 'notify_owner' },
    { id: null, name: 'Jira' },
  )
  const scope = req(
    { reason: 'scope_upgrade' },
    { kind: 'oauth', credential_id: 'c-1', scope: 's' },
  )
  const verdict = (
    items: ConnectionRequirementList,
    r: AgentReadiness | null,
    read?: 'ok' | 'failed' | 'none',
  ) => connectionReadinessVerdict(items, r, { surface: 'start', read })

  it('re-runs only when every unverified item has no resource id', () => {
    expect(connectionRecheckOutcome(verdict([owner], readiness()), true)).toBe('rerun')
    expect(connectionRecheckOutcome(verdict([owner], readiness()), false)).toBe('checkFailedOwner')
  })

  it('does not re-run a scope upgrade without its completion', () => {
    expect(connectionRecheckOutcome(verdict([scope], readiness()), true)).toBe('checkFailedOauth')
    expect(connectionRecheckOutcome(verdict([scope, owner], readiness()), true)).toBe(
      'checkFailedOauth',
    )
  })

  it('shows checkUnavailable when readiness could not be read', () => {
    expect(connectionRecheckOutcome(verdict([req()], null, 'failed'), true)).toBe(
      'checkUnavailable',
    )
    expect(connectionRecheckOutcome(verdict([owner], null, 'failed'), true)).toBe('rerun')
  })

  it('does not re-run an id item readiness does not list', () => {
    const other = readiness({ kind: 'mcp_server', id: 'srv-9', required: true, result: 'ready' })
    expect(connectionRecheckOutcome(verdict([req()], other), true)).toBe('checkFailedSetup')
  })

  it('reports a pending item first', () => {
    const pending = readiness({
      kind: 'mcp_server',
      id: 'srv-1',
      required: true,
      result: 'connect_by_me',
    })
    expect(connectionRecheckOutcome(verdict([owner, req()], pending), true)).toBe(
      'checkFailedSetup',
    )
  })

  it('lets the server decide id items when there is no agent to read readiness for', () => {
    expect(connectionRecheckOutcome(verdict([req()], null, 'none'), true)).toBe('rerun')
  })

  it('picks the status after a completion', () => {
    const item = req()
    const pending = readiness({
      kind: 'mcp_server',
      id: 'srv-1',
      required: true,
      result: 'connect_by_me',
    })
    expect(connectionCompletionStatus(item, verdict([item], pending))).toBe('checkFailedSetup')
    expect(connectionCompletionStatus(item, verdict([item], null, 'failed'))).toBe(
      'checkUnavailable',
    )
    expect(connectionCompletionStatus(item, verdict([item], readiness()))).toBeNull()
  })
})

describe('connectionDefinitionKey (in-run binding items)', () => {
  const inRun = req({ phase: 'in_run' }, { kind: 'binding', definition_key: null })
  const row = {
    kind: 'mcp_server',
    id: 'srv-1',
    required: true,
    result: 'connect_by_me',
    credential: { mode: 'per_user', status: 'missing', definition_key: 'http_bearer' },
  } as const

  it('keeps the definition of the item', () => {
    expect(connectionDefinitionKey(req(), readiness(row))).toBe('mcp_oauth2')
  })

  it('takes the definition from the readiness row with the same kind and id', () => {
    expect(connectionDefinitionKey(inRun, readiness(row))).toBe('http_bearer')
    expect(connectionDefinitionKey(inRun, readiness({ ...row, id: 'srv-2' }))).toBeNull()
    expect(connectionDefinitionKey(inRun, readiness({ ...row, kind: 'tool' }))).toBeNull()
    expect(connectionDefinitionKey(inRun, null)).toBeNull()
  })
})

type ConnectionRequirementList = Parameters<typeof connectionReadinessVerdict>[0]

describe('skill key requirements (3-6)', () => {
  const skill = req(
    { phase: 'launch', tool_names: [] },
    { kind: 'api_key', definition_key: null },
    { type: 'skill', id: 'skill-1', name: 'CRM 보고서' },
  )
  const skillReady = readiness({
    kind: 'skill',
    id: 'skill-1',
    name: 'CRM 보고서',
    required: true,
    result: 'ready',
  })

  it('parses and opens the skill key panel with the missing key copy', () => {
    expect(skill.resource).toEqual({ type: 'skill', id: 'skill-1', name: 'CRM 보고서' })
    expect(skillTargetOf(skill)).toEqual({ skillId: 'skill-1', skillName: 'CRM 보고서' })
    expect(bindingTargetOf(skill)).toBeNull()
    expect(connectionPrimaryAction(skill)).toBe('apiKey')
    expect(hasApiKeyItem([skill])).toBe(true)
    expect(connectionReasonCopyKey(skill)).toBe('missingKey')
    expect(connectionReasonCopyKey(req({ reason: 'missing' }, { kind: 'binding' }))).toBe('missing')
    expect(connectionReasonCopyKey(req({}, { kind: 'api_key' }, { type: 'tool' }))).toBe('missing')
    expect(checkFailedStatus(skill)).toBe('checkFailedSetup')
  })

  it('asks for the key, not an account, where the request is not continued', () => {
    expect(connectionBodyKey(skill, 'noContinue')).toBe('noContinueKey')
    expect(connectionBodyKey(skill, 'failed')).toBe('missingKey')
    expect(connectionBodyKey(req({}, { kind: 'api_key' }, { type: 'tool' }), 'noContinue')).toBe(
      'noContinue',
    )
  })

  it('has no skill target without an id, so the card falls back to a recheck', () => {
    const hidden = req({}, { kind: 'api_key' }, { type: 'skill', id: null, name: 'CRM 보고서' })
    expect(skillTargetOf(hidden)).toBeNull()
    expect(connectionPrimaryAction(hidden)).toBe('recheck')
  })

  it('is never ready from readiness alone, which does not check skill keys', () => {
    expect(connectionItemState(skill, skillReady, { surface: 'failed' })).toBe('unverifiable')
    expect(connectionItemState(skill, skillReady, { surface: 'failed', completed: true })).toBe(
      'ready',
    )
    expect(
      connectionReadinessVerdict([skill], skillReady, {
        surface: 'failed',
        completed: new Set([0]),
      }).ready,
    ).toBe(true)
  })

  it('lets a recheck rerun the request, where the server checks the key', () => {
    const verdict = connectionReadinessVerdict([skill], skillReady, { surface: 'failed' })
    expect(verdict.ready).toBe(false)
    expect(connectionRecheckOutcome(verdict, true)).toBe('rerun')
    expect(connectionRecheckOutcome(verdict, false)).toBe('checkFailedSetup')
  })
})
