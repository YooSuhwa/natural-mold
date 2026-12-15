import { describe, expect, it } from 'vitest'

import {
  authRequiredDecision,
  authRequiredItems,
  toStandardInterruptPayload,
} from '@/lib/chat/auth-required-interrupt'
import {
  activeInterruptPayloads,
  resolvedInterruptToolCallsFromDecisions,
} from '@/lib/chat/langgraph-runtime/hitl-interrupts'
import {
  standardPayloadFromInterrupt,
  standardPayloadsFromInterrupts,
} from '@/lib/chat/interrupt-payload'
import { standardInterruptToToolCalls } from '@/lib/chat/standard-interrupt'
import { connectionReasonCopyKey } from '@/lib/chat/connection-requirement'
import { moldyAgUiInterruptPayloads } from '@/lib/ag-ui/chat-actions-interrupts'
import { parsePublicInterrupts } from '@/lib/ag-ui/chat-history-types'
import { wireRequirement } from './connection-requirement-fixtures'

const value = {
  type: 'auth_required',
  reason: 'expired',
  items: [
    {
      resource_type: 'mcp_server',
      resource_name: 'Slack',
      tool_names: ['post_message', 'read_channel'],
      credential_id: 'c1',
      fixable_by: 'me',
      connect: { kind: 'oauth' },
    },
    { resource_name: 'Jira', tool_names: ['create_issue'], fixable_by: 'owner' },
  ],
  allowed_decisions: ['respond'],
}

describe('auth_required interrupts', () => {
  it('normalizes the bundled payload into one respond-only auth_required tool call', () => {
    const payload = standardPayloadFromInterrupt({ id: 'int-1', value, ns: ['agent:1'] })
    expect(payload).toMatchObject({
      interrupt_id: 'int-1',
      namespace: ['agent:1'],
      native: 'auth_required',
      review_configs: [{ action_name: 'moldy_auth_required', allowed_decisions: ['respond'] }],
    })

    if (!payload) throw new Error('auth_required payload was not recognized')
    const [call] = standardInterruptToToolCalls(payload)
    expect(call.name).toBe('moldy_auth_required')
    expect(call.id).toBe('int-1:0#1')
    expect(call.args).toMatchObject({ reason: 'expired', attempt: 1, hitl_action_index: 0 })
    expect(authRequiredItems(call.args)[0]).toMatchObject({
      credentialId: 'c1',
      connectKind: 'oauth',
    })
  })

  it('renders the card only for the native payload, not for a tool named auth_required', () => {
    const [call] = standardInterruptToToolCalls({
      interrupt_id: 'int-2',
      action_requests: [{ name: 'auth_required', args: { items: value.items } }],
      review_configs: [{ action_name: 'auth_required', allowed_decisions: ['respond'] }],
    })
    expect(call.name).toBe('request_approval')
  })

  it('keeps a still-broken retry renderable as a new card under the same interrupt id', () => {
    const first = standardPayloadFromInterrupt({ id: 'int-1', value: { ...value, attempt: 1 } })
    const second = standardPayloadFromInterrupt({ id: 'int-1', value: { ...value, attempt: 2 } })
    if (!first || !second) throw new Error('auth_required payload was not recognized')
    const resolved = resolvedInterruptToolCallsFromDecisions(first, [
      { type: 'respond', message: 'retry' },
    ])

    expect(activeInterruptPayloads([first], [], resolved)).toEqual([])
    expect(activeInterruptPayloads([second], [], resolved)).toEqual([second])
    const [firstCall] = standardInterruptToToolCalls(first)
    const [secondCall] = standardInterruptToToolCalls(second)
    expect(secondCall.id).not.toBe(firstCall.id)
    expect(secondCall.args.hitl_interrupt_id).toBe('int-1')
  })

  it('parses items defensively (streaming or malformed args never throw)', () => {
    expect(authRequiredItems(value)).toMatchObject([
      {
        resourceName: 'Slack',
        toolNames: ['post_message', 'read_channel'],
        fixableBy: 'me',
        credentialId: 'c1',
        connectKind: 'oauth',
      },
      {
        resourceName: 'Jira',
        toolNames: ['create_issue'],
        fixableBy: 'owner',
        credentialId: null,
        connectKind: null,
      },
    ])
    expect(authRequiredItems({ items: '[{"resource' })).toEqual([])
    expect(authRequiredItems({ items: [null, { tool_names: 'x' }] })).toEqual([])
    expect(authRequiredItems(undefined)).toEqual([])
  })

  it('reads the connection requirement of an item when the server sends one', () => {
    const connection = wireRequirement(
      { reason: 'scope_upgrade', phase: 'in_run' },
      { kind: 'oauth', credential_id: 'c1', scope: 'chat:write' },
      { id: 'srv-slack', name: 'Slack' },
    )
    const [item] = authRequiredItems({
      reason: 'scope_upgrade',
      items: [{ ...value.items[0], connection }],
    })
    expect(item?.requirement).toMatchObject({
      reason: 'scope_upgrade',
      resource: { type: 'mcp_server', id: 'srv-slack', name: 'Slack' },
      connect: { kind: 'oauth', credential_id: 'c1', scope: 'chat:write' },
    })
  })

  it('builds the requirement from the old fields when connection is absent or unreadable', () => {
    const legacy = {
      reason: 'scope_upgrade',
      items: [
        { ...value.items[0], connect: { kind: 'oauth', scope: 'read:page' } },
        { ...value.items[1], connection: { version: 2, reason: 'missing' } },
        { resource_name: 'Notion', fixable_by: 'me' },
      ],
    }
    const [slack, jira, notion] = authRequiredItems(legacy).map((item) => item.requirement)
    expect(slack).toMatchObject({
      reason: 'scope_upgrade',
      phase: 'in_run',
      required: true,
      resource: { type: 'mcp_server', id: null, name: 'Slack' },
      fixable_by: 'me',
      connect: { kind: 'oauth', credential_id: 'c1', scope: 'read:page' },
    })
    expect(jira).toMatchObject({
      reason: 'owner_repair',
      resource: { id: null, name: 'Jira' },
      fixable_by: 'owner',
      connect: { kind: 'notify_owner', credential_id: null, scope: null, owner_notified: true },
    })
    expect(notion).toMatchObject({
      reason: 'scope_upgrade',
      resource: { type: 'tool', id: null, name: 'Notion' },
      connect: { kind: 'binding', credential_id: null },
    })
    const [expired] = authRequiredItems({ reason: 'auth_needed', items: [value.items[0]] })
    expect(expired?.requirement.reason).toBe('missing')
  })

  it('tells whether the server sent a readable requirement, which picks the card', () => {
    const connection = wireRequirement({ phase: 'in_run' }, {}, { id: 'srv-slack', name: 'Slack' })
    const items = authRequiredItems({
      reason: 'expired',
      items: [
        { ...value.items[0], connection },
        { ...value.items[0], connection: { version: 2, reason: 'missing' } },
        value.items[1],
      ],
    })
    expect(items.map((item) => item.hasConnection)).toEqual([true, false, false])
  })

  it('keeps owner_has_credential through the display redaction (1-A20)', () => {
    const owner = wireRequirement(
      { reason: 'owner_repair', fixable_by: 'owner', phase: 'in_run' },
      { kind: 'notify_owner', owner_notified: false, owner_has_credential: true },
      { id: null, name: 'Jira' },
    )
    const payload = standardPayloadFromInterrupt({
      id: 'int-owner',
      value: { ...value, items: [{ ...value.items[1], connection: owner }] },
    })
    if (!payload) throw new Error('auth_required payload was not recognized')
    const [call] = standardInterruptToToolCalls(payload)
    const [item] = authRequiredItems(call.args)
    if (!item) throw new Error('auth_required item was not parsed')
    expect(item.requirement.connect.owner_has_credential).toBe(true)
    expect(connectionReasonCopyKey(item.requirement, 'inrun')).toBe('ownerRepairManual')
  })

  it('keeps connection and connect.scope of a reloaded in-run card (1-A26)', () => {
    const connection = wireRequirement(
      { reason: 'scope_upgrade', phase: 'in_run' },
      { kind: 'oauth', credential_id: 'c1', scope: 'chat:write' },
      { id: 'srv-slack', name: 'Slack' },
    )
    const [interrupt] = parsePublicInterrupts([
      {
        id: 'int-reload',
        reason: 'moldy.auth_required',
        metadata: {
          moldy: {
            type: 'auth_required',
            reason: 'scope_upgrade',
            attempt: 1,
            items: [
              {
                resource_type: 'mcp_server',
                resource_name: 'Slack',
                fixable_by: 'me',
                credential_id: 'c1',
                connect: { kind: 'oauth', scope: 'chat:write' },
                connection,
              },
            ],
          },
        },
      },
    ])
    const [payload] = moldyAgUiInterruptPayloads([interrupt])
    if (!payload) throw new Error('auth_required payload was not restored')
    const [call] = standardInterruptToToolCalls(payload)
    const [item] = authRequiredItems(call.args)
    expect(item?.requirement).toMatchObject({
      reason: 'scope_upgrade',
      resource: { id: 'srv-slack' },
      connect: { kind: 'oauth', credential_id: 'c1', scope: 'chat:write' },
    })
  })

  it('normalizes the discriminated wire payload of the legacy and reconnect paths', () => {
    const wire = {
      ...value,
      interrupt_id: 'int-3',
      type: 'auth_required' as const,
      attempt: 2,
      allowed_decisions: ['respond' as const],
    }
    const payload = toStandardInterruptPayload(wire)
    expect(payload).toMatchObject({ interrupt_id: 'int-3', native: 'auth_required' })
    const [call] = standardInterruptToToolCalls(payload)
    expect(call).toMatchObject({ id: 'int-3:0#2', name: 'moldy_auth_required' })
    expect(call.args).toMatchObject({ attempt: 2, hitl_interrupt_id: 'int-3' })

    const standard = {
      interrupt_id: 'int-4',
      action_requests: [{ name: 'execute_in_skill', args: {} }],
      review_configs: [{ action_name: 'execute_in_skill', allowed_decisions: ['approve'] }],
    } satisfies Parameters<typeof toStandardInterruptPayload>[0]
    expect(toStandardInterruptPayload(standard)).toBe(standard)
  })

  it('keeps the newest attempt when reload state and a replayed stream disagree', () => {
    const payloads = standardPayloadsFromInterrupts([
      { id: 'int-1', value: { ...value, attempt: 2 } },
      { id: 'int-1', value: { ...value, attempt: 1 } },
    ])
    expect(payloads).toHaveLength(1)
    expect(payloads[0]?.action_requests[0]?.args.attempt).toBe(2)
  })

  it('maps the card actions to respond decisions carrying the answered attempt', () => {
    expect(authRequiredDecision('retry', 2)).toEqual({
      type: 'respond',
      message: 'retry',
      attempt: 2,
    })
    expect(authRequiredDecision('cancel', undefined)).toEqual({
      type: 'respond',
      message: 'cancel',
    })
  })
})
