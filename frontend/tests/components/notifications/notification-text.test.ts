import { createTranslator } from 'next-intl'

import { notificationText } from '@/components/notifications/notification-text'
import type { NotificationView } from '@/lib/types/notification'
import en from '../../../messages/en.json'
import ko from '../../../messages/ko.json'

const t = createTranslator({
  locale: 'ko',
  messages: ko,
  namespace: 'notifications',
}) as unknown as Parameters<typeof notificationText>[1]

function grant(overrides: Partial<NotificationView>): NotificationView {
  return {
    id: 'n-1',
    kind: 'grant.received',
    org_id: 'org-1',
    target: { type: 'agent', id: 'a-1', name: '주간 영업 리포트 봇', accessible: true },
    actor: { id: 'u-1', display_name: '박서준' },
    payload: { level: 'viewer' },
    link: null,
    read_at: null,
    created_at: new Date().toISOString(),
    ...overrides,
  }
}

describe('notificationText access_request.created', () => {
  it('reads naturally with and without an actor', () => {
    const request = grant({ kind: 'access_request.created', payload: { level: 'editor' } })
    expect(notificationText(request, t)).toBe(
      '박서준 님이 주간 영업 리포트 봇 편집 권한을 요청했어요',
    )
    const anonymous = notificationText({ ...request, actor: null }, t)
    expect(anonymous).toBe('주간 영업 리포트 봇 편집 권한 요청이 들어왔어요')
    expect(anonymous).not.toMatch(/누군가 님이/)
  })
})

describe('notificationText grant.received', () => {
  it('names the sharer and the item once the recipient can see it', () => {
    expect(notificationText(grant({}), t)).toBe(
      '박서준 님이 주간 영업 리포트 봇의 보기 권한을 공유했어요',
    )
  })

  it('reads naturally without an actor or a visible target', () => {
    expect(notificationText(grant({ actor: null }), t)).toBe(
      '주간 영업 리포트 봇의 보기 권한을 공유받았어요',
    )
    const hidden = notificationText(
      grant({ actor: null, target: { type: 'agent', id: null, name: null, accessible: false } }),
      t,
    )
    expect(hidden).toBe('공유받은 항목이 있지만 지금은 열 수 없어요')
    for (const line of [hidden, notificationText(grant({ actor: null }), t)]) {
      expect(line).not.toMatch(/누군가 님이|을\(를\)/)
    }
  })
})

describe('notificationText mcp_tool.review_needed', () => {
  it('names the server whose tools wait for review', () => {
    const note = grant({
      kind: 'mcp_tool.review_needed',
      target: { type: 'mcp_server', id: 's-1', name: '사내 메일', accessible: true },
      actor: null,
      payload: { tool_count: 2 },
    })
    expect(notificationText(note, t)).toBe('사내 메일에 검토할 도구가 있어요')
  })
})

describe('notificationText approval inbox and emergency stop', () => {
  it.each([
    ['approval.requested', '승인이 필요한 룸 작업이 있어요'],
    ['approval.expiring', '룸 작업의 승인 기한이 곧 끝나요'],
    ['approval.decided', '룸 작업의 승인 요청이 처리됐어요'],
  ])('uses generic room copy for %s without exposing the actor or target', (kind, expected) => {
    const note = grant({ kind, payload: { source: 'room' } })
    expect(notificationText(note, t)).toBe(expected)
    expect(notificationText({ ...note, target: null }, t)).toBe('이 알림의 대상을 열 수 없어요')
  })

  it.each([
    ['approval.requested', '메일 비서이(가) 승인을 기다려요'],
    ['approval.expiring', '메일 비서의 승인 요청이 곧 만료돼요'],
    ['approval.decided', '메일 비서의 승인 요청이 만료되어 거절됐어요'],
    ['emergency_stop.applied', '메일 비서이(가) 긴급 중지됐어요'],
    ['emergency_stop.released', '메일 비서의 긴급 중지가 해제됐어요'],
  ])('%s', (kind, text) => {
    const note = grant({
      kind,
      target: { type: 'approval_request', id: 'a-1', name: '메일 비서', accessible: true },
      actor: null,
      payload: {},
    })
    expect(notificationText(note, t)).toBe(text)
  })
})

describe('notificationText memory.consolidation_stopped', () => {
  it('says consolidation stopped after repeated failures', () => {
    const item = grant({
      kind: 'memory.consolidation_stopped',
      actor: null,
      target: { type: 'memory_scope', id: 'u-1', name: null, accessible: true },
      payload: { agent_id: null },
      link: '/settings/memory',
    })
    expect(notificationText(item, t)).toBe('기억 정리가 24시간 안에 세 번 실패해 멈췄어요')
  })
})

describe('chat work transitions', () => {
  it.each([
    ['chat_goal.completed', '목표를 완료했어요'],
    ['chat_goal.blocked', '목표를 계속 진행하려면 확인이 필요해요'],
    ['chat_task.completed', '별도 작업이 끝났어요'],
  ])('represents %s using only visible state', (kind, message) => {
    const note = grant({
      kind,
      actor: null,
      target: { type: 'chat_work_transition', id: 't', name: null, accessible: true },
      payload: { file: 'confidential' },
    })
    const target = {
      type: 'chat_work_transition',
      id: 't',
      name: '보고서 · 연구원',
      accessible: true,
    }
    expect(notificationText({ ...note, target }, t)).toBe(message + ' · 보고서 · 연구원')
    expect(
      notificationText({ ...note, target: { ...target, accessible: false } }, t),
    ).not.toContain('연구원')
    expect(notificationText(note, t)).toBe(message)
    expect(notificationText({ ...note, target: null }, t)).toBe('이 알림의 대상을 열 수 없어요')
  })
})

describe('notificationText provider balance', () => {
  it('names the affected key only while its owner can see it', () => {
    const note = grant({
      kind: 'connection.owner_needed',
      target: { type: 'credential_quota', id: 'key', name: '기본 모델 키', accessible: true },
      actor: null,
      payload: {},
    })
    expect(notificationText(note, t)).toMatch(/기본 모델 키.*잔액이 부족/)
    const english = createTranslator({
      locale: 'en',
      messages: en,
      namespace: 'notifications',
    }) as unknown as Parameters<typeof notificationText>[1]
    expect(notificationText(note, english)).toMatch(/기본 모델 키.*insufficient credit/)
    const hidden = {
      ...note,
      target: { type: 'credential_quota', id: null, name: null, accessible: false },
    }
    expect(notificationText(hidden, t)).toBe('이 알림의 대상을 열 수 없어요')
    expect(notificationText(hidden, english)).not.toContain('기본 모델 키')
  })
})
