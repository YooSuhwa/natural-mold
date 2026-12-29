import { describe, expect, it } from 'vitest'
import { resolvedInterruptToolCallsFromDecisions } from '../hitl-interrupts'
import {
  standardPayloadFromInterrupt,
  standardPayloadsFromInterrupts,
} from '@/lib/chat/interrupt-payload'
import type { StandardInterruptPayload } from '@/lib/types'

describe('standardPayloadFromInterrupt', () => {
  it('normalizes snake_case HITL interrupt values', () => {
    const payload = standardPayloadFromInterrupt({
      id: 'intr-1',
      value: {
        action_requests: [{ name: 'send_email', args: { to: 'team@example.com' } }],
        review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve', 'reject'] }],
      },
    })

    expect(payload).toEqual({
      interrupt_id: 'intr-1',
      action_requests: [{ name: 'send_email', args: { to: 'team@example.com' } }],
      review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve', 'reject'] }],
    })
  })

  it('세션 동의 플래그(session_consent_eligible)를 review_config에 보존한다', () => {
    const payload = standardPayloadFromInterrupt({
      id: 'intr-consent',
      value: {
        action_requests: [{ name: 'test_skill_draft', args: { command: 'python scripts/run.py' } }],
        review_configs: [
          {
            action_name: 'test_skill_draft',
            allowed_decisions: ['approve', 'reject'],
            session_consent_eligible: true,
          },
        ],
      },
    })

    expect(payload?.review_configs).toEqual([
      {
        action_name: 'test_skill_draft',
        allowed_decisions: ['approve', 'reject'],
        session_consent_eligible: true,
      },
    ])
  })

  it('normalizes camelCase HITL interrupt values from LangGraph React', () => {
    const payload = standardPayloadFromInterrupt({
      id: 'intr-camel',
      value: {
        actionRequests: [{ name: 'ask_user', args: { question: '계속할까요?' } }],
        reviewConfigs: [{ actionName: 'ask_user', allowedDecisions: ['respond'] }],
      },
    })

    expect(payload).toEqual({
      interrupt_id: 'intr-camel',
      action_requests: [{ name: 'ask_user', args: { question: '계속할까요?' } }],
      review_configs: [{ action_name: 'ask_user', allowed_decisions: ['respond'] }],
    })
  })

  it('normalizes live input.requested interrupts from LangGraph React', () => {
    const payload = standardPayloadFromInterrupt({
      interruptId: 'intr-live',
      namespace: ['tools:call-1'],
      payload: {
        action_requests: [{ name: 'send_email', args: { to: 'team@example.com' } }],
        review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve'] }],
      },
    })

    expect(payload).toEqual({
      interrupt_id: 'intr-live',
      namespace: ['tools:call-1'],
      action_requests: [{ name: 'send_email', args: { to: 'team@example.com' } }],
      review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve'] }],
    })
  })

  it('adapts native ask_user interrupt values', () => {
    const payload = standardPayloadFromInterrupt({
      id: 'intr-ask',
      value: { type: 'ask_user', question: '어느 쪽?', options: ['A', 'B'] },
    })

    expect(payload).toEqual({
      interrupt_id: 'intr-ask',
      action_requests: [
        {
          name: 'ask_user',
          args: { question: '어느 쪽?', options: ['A', 'B'] },
        },
      ],
      review_configs: [{ action_name: 'ask_user', allowed_decisions: ['respond'] }],
    })
  })

  it('keeps the thread namespace when root and thread interrupts share an id', () => {
    const payloads = standardPayloadsFromInterrupts([
      {
        id: 'intr-1',
        value: {
          action_requests: [{ name: 'send_email', args: { to: 'team@example.com' } }],
          review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve'] }],
        },
      },
      {
        interruptId: 'intr-1',
        namespace: ['tools:call-1'],
        payload: {
          action_requests: [{ name: 'send_email', args: { to: 'team@example.com' } }],
          review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve'] }],
        },
      },
    ])

    expect(payloads).toEqual([
      {
        interrupt_id: 'intr-1',
        namespace: ['tools:call-1'],
        action_requests: [{ name: 'send_email', args: { to: 'team@example.com' } }],
        review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve'] }],
      },
    ])
  })
})

it.each(['confirm_gmail_recipient', 'confirm_contact_search'])(
  'discards %s input from the optimistic history',
  (name) => {
    const payload: StandardInterruptPayload = {
      interrupt_id: 'private',
      action_requests: [{ name, args: { to: '[이메일]' } }],
      review_configs: [{ action_name: name, allowed_decisions: ['edit', 'reject'] }],
    }
    const resolved = resolvedInterruptToolCallsFromDecisions(payload, [
      { type: 'edit', edited_action: { name, args: { to: 'private@example.org' } } },
    ])
    expect(resolved[0].result).toEqual({ decision: 'modified' })
    expect(JSON.stringify(resolved)).not.toContain('private@example.org')
  },
)
