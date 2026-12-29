import { it, expect } from 'vitest'
import { createTranslator } from 'next-intl'
import ko from '../../../messages/ko.json'
import en from '../../../messages/en.json'
import {
  approvalAction,
  describeTool,
  displayAction,
  toolCategory,
  publicArguments,
} from './tool-labels'

it.each([
  ['ko', ko, '도식 PNG 저장'],
  ['en', en, 'Save diagram as PNG'],
] as const)(
  'describes the checked diagram export without surfacing the command in %s',
  (locale, messages, title) => {
    const translate = createTranslator({ locale, messages, namespace: 'tool.catalog' })
    const t = (key: string) => translate(key as Parameters<typeof translate>[0])
    const args = {
      skill_directory: '/runtime/private/skills/diagram-design',
      command:
        'python scripts/export_png.py draft-' + 'g'.repeat(32) + ' "$OUTPUTS_DIR/승객 여정.png" 2',
    }
    const label = displayAction('execute_in_skill', args, t)
    expect(label.display_name).toBe(title)
    expect(label.description).toContain('PNG')
    expect(publicArguments('execute_in_skill', args, t)).toEqual([])
    for (const unsafe of ['private', '승객 여정', 'draft-', 'export_png.py']) {
      expect(JSON.stringify(label)).not.toContain(unsafe)
    }
    for (const unknown of [
      { ...args, skill_directory: 'other' },
      { ...args, command: args.command + ' && echo another' },
      { ...args, command: args.command.replace('/승객', '/../승객') },
      { ...args, command: 'python scripts/self_check.py local.html' },
      { ...args, command: null },
    ]) {
      expect(displayAction('execute_in_skill', unknown, t)).toEqual(
        describeTool('execute_in_skill', t),
      )
    }
  },
)

it.each([
  ['ko', ko],
  ['en', en],
] as const)('labels catalog entries and omits non-public fields in %s', (locale, messages) => {
  const translate = createTranslator({ locale, messages, namespace: 'tool.catalog' })
  const t = (key: string) => translate(key as Parameters<typeof translate>[0])
  const tool = (skill: string) =>
    displayAction('execute_in_skill', { skill_directory: '/isolated/' + skill }, t)
  expect(tool('verified-document')).toEqual(describeTool('document', t))
  expect(tool('markdown-document')).toEqual(describeTool('document', t))
  const kinds = ['docx-document', 'xlsx-spreadsheet', 'pptx-presentation', 'patent-hwpx-generator']
  expect(new Set(kinds.map((slug) => tool(slug).display_name)).size).toBe(4)
  for (const slug of kinds) {
    expect(tool(slug)).not.toEqual(describeTool('execute_in_skill', t))
    expect(JSON.stringify(tool(slug))).not.toContain(slug)
  }
  expect(tool('not-registered')).toEqual(describeTool('execute_in_skill', t))
  for (const [name, label] of [
    ['test_skill_draft', locale === 'ko' ? '스킬 초안 시험 실행' : 'Test skill draft'],
    ['finalize_skill', locale === 'ko' ? '스킬 저장' : 'Save skill'],
  ]) {
    const args = { command: 'private', title: 'private' }
    const action = displayAction(name, args, t)
    expect(action.display_name).toBe(label)
    expect(action.description).not.toBe(describeTool(undefined, t).description)
    expect(publicArguments(name, args, t)).toEqual([])
  }
  expect(describeTool('finalize_skill', t).display_name).toBe(
    locale === 'ko' ? '스킬 저장' : 'Save skill',
  )
  expect(publicArguments('finalize_skill', { content: 'private' }, t)).toEqual([])
  const gmail = describeTool('gmail_send', t)
  expect(gmail.display_name).toContain('Gmail')
  expect(gmail.description).not.toContain('gmail_send')
  expect(toolCategory('email', t)).toBe(locale === 'ko' ? '이메일' : 'Email')
  for (const unknown of ['new_internal_function', 'constructor', '__proto__', 'a'.repeat(5000)]) {
    expect(describeTool(unknown, t)).toEqual(describeTool(undefined, t))
    expect(publicArguments(unknown, { title: '내부' }, t)).toEqual([])
  }
  const args = { title: '회의', location: '내부', attendees: ['내부'], extra: '내부' }
  const rows = publicArguments('google_calendar_event', args, t)
  expect(rows.map((row) => row.value)).toEqual(['회의'])
  expect(JSON.stringify(rows)).not.toContain('내부')
  expect(args.extra).toBe('내부')
})

it('shows the proposed sort or cell change without exposing internal handles', () => {
  const translate = createTranslator({ locale: 'ko', messages: ko, namespace: 'tool.catalog' })
  const show = (args: Record<string, unknown>) =>
    publicArguments(
      'revise_saved_document',
      { filename: '조사.hwpx', version_id: 'private', ...args },
      (key) => translate(key as Parameters<typeof translate>[0]),
    ).map((row) => row.value)
  expect(show({ sort: { page: 3, column: '인원', order: 'ascending' } })).toEqual([
    '조사.hwpx',
    '쪽 3 · 인원 · 오름차순',
  ])
  expect(show({ updates: [{ index: 5, before: '6', after: '9' }] })).toEqual(['조사.hwpx', '6 → 9'])
})

it('separates preparing a review from publishing a document without exposing code', () => {
  const t = (key: string) => key
  const args = {
    skill_directory: 'xlsx-studio',
    command: 'python scripts/prepare.py --input draft-' + 'g'.repeat(32),
  }
  const prepare = displayAction('execute_in_skill', args, t)
  const publish = displayAction(
    'execute_in_skill',
    { ...args, command: args.command + '-' + 'h'.repeat(64) },
    t,
  )
  expect(prepare.display_name).not.toEqual(publish.display_name)
  expect(publicArguments('compose_studio_draft', { code: 'private' }, t)).toEqual([])
})

it('distinguishes a page read and memory lookup without displaying addresses or private queries', () => {
  const t = (key: string) => key
  for (const name of ['web_scraper', 'search_memory']) {
    expect(describeTool(name, t).display_name).toBe('builtins.' + name + '.name')
    expect(publicArguments(name, { url: 'private', queries: ['private'] }, t)).toEqual([])
  }
})

it.each([
  ['ko', ko, '내 초안에 사본 저장'],
  ['en', en, 'Save a copy to My drafts'],
] as const)(
  'names private draft approvals without copying text into previews in %s',
  (locale, messages, title) => {
    const translate = createTranslator({ locale, messages, namespace: 'tool.catalog' })
    const t = (key: string) => translate(key as Parameters<typeof translate>[0])
    const name = 'moldy_save_private_draft'
    const args = { text: 'private user content' }
    expect(displayAction(name, args, t).display_name).toEqual(title)
    expect(publicArguments(name, args, t)).toEqual([])
  },
)

it('등록한 사용자 도구에 설명이 없다고 오인하지 않고, 확인할 항목을 안내한다', () => {
  const translate = createTranslator({ locale: 'ko', messages: ko, namespace: 'tool.catalog' })
  const t = (key: string) => translate(key as Parameters<typeof translate>[0])
  const registered = approvalAction('lookup_library_book', {}, t, true)
  expect(registered.display_name).toBe('lookup_library_book')
  expect(registered.description).toBe('실행할 도구와 요청 내용을 확인하세요.')
  expect(approvalAction('lookup_library_book', {}, t).description).toBe(
    t('builtins.unknown.description'),
  )
  expect(approvalAction('gmail_send', {}, t, true).description).toBe(
    t('builtins.gmail_send.description'),
  )
  const korean = approvalAction('http_39634a29', {}, t, true, '상담 일정 조회')
  expect(korean).toEqual({ ...registered, display_name: '상담 일정 조회' })
  expect(approvalAction('http_39634a29', {}, t, false, '상담 일정 조회').display_name).toBe(
    t('builtins.unknown.name'),
  )
})

it.each([
  ['ko', ko, '예약 멈추기', '근거'],
  ['en', en, 'Pause this schedule', 'Reason'],
] as const)('names the schedule stop call in %s', (locale, messages, name, reason) => {
  const translate = createTranslator({ locale, messages, namespace: 'tool.catalog' })
  const t = (key: string) => translate(key as Parameters<typeof translate>[0])
  expect(describeTool('stop_this_schedule', t).display_name).toBe(name)
  expect(publicArguments('stop_this_schedule', { reason: '재고 132개' }, t)).toMatchObject([
    { field: 'reason', label: reason, value: '재고 132개', editable: false },
  ])
})
