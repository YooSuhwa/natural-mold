import { describe, expect, it } from 'vitest'

import en from '../../../../messages/en.json'
import ko from '../../../../messages/ko.json'

type Tree = { readonly [key: string]: string | Tree }

function leaves(tree: Tree, prefix = ''): Map<string, string> {
  const out = new Map<string, string>()
  for (const [key, value] of Object.entries(tree)) {
    const path = prefix ? `${prefix}.${key}` : key
    if (typeof value === 'string') out.set(path, value)
    else for (const [leaf, text] of leaves(value, path)) out.set(leaf, text)
  }
  return out
}

function placeholders(text: string): string[] {
  return [...text.matchAll(/\{(\w+)/g)].map((match) => match[1]).sort()
}

const koCopy = leaves(ko.chat.connection as Tree)
const enCopy = leaves(en.chat.connection as Tree)

describe('chat.connection copy', () => {
  it('has the same keys and placeholders in every catalog', () => {
    expect([...enCopy.keys()]).toEqual([...koCopy.keys()])
    for (const [key, text] of koCopy) {
      expect(placeholders(enCopy.get(key) ?? ''), key).toEqual(placeholders(text))
    }
  })

  it('never puts a final-consonant particle right after a placeholder', () => {
    for (const [key, text] of koCopy) {
      expect(text, key).not.toMatch(/\}(을|를|이|가|은|는|와|과|으로|로)(?=[\s.,!?]|$)/)
    }
  })

  it('quotes buttons with curly quotes only (an ASCII apostrophe would break ICU)', () => {
    for (const [key, text] of [...koCopy, ...enCopy]) {
      expect(text, key).not.toMatch(/'/)
    }
  })

  it('keeps the spec copy', () => {
    expect(koCopy.get('missing.title')).toBe('{name} 연결이 필요해요')
    expect(koCopy.get('ownerRepairManual.body')).toBe(
      '함께 쓰는 계정이라 소유자만 다시 연결할 수 있어요. 소유자에게 다시 연결해 달라고 알린 뒤 ‘다시 확인’을 눌러 주세요.',
    )
    expect(koCopy.get('ownerSetup.title')).toBe('{name} 연결은 에이전트 소유자가 해야 해요')
    expect(koCopy.get('multi.title')).toBe('연결이 필요한 도구가 {count}개 있어요')
    expect(koCopy.get('apiKeyWarning')).toBe('키는 채팅에 붙여 넣지 마세요.')
    expect(koCopy.get('action.skip')).toBe('연결 없이 계속')
    expect(koCopy.get('action.cancel')).toBe('작업 취소')
    expect(koCopy.get('status.popupClosed')).toBe(
      '로그인 창이 닫혔어요. 다시 연결하거나 작업을 취소할 수 있어요.',
    )
    expect(koCopy.get('status.skippedConnected.title')).toBe('{name} 연결을 마쳤어요')
    expect(enCopy.get('multi.title')).toContain('plural')
  })

  it.each([
    ['action.closeNotice', '연결 안내 닫기', 'Close connection notice'],
    ['status.canceling', '작업을 취소하고 있어요.', 'Canceling the task.'],
    [
      'status.cancelFailed',
      '작업을 취소하지 못했어요. 다시 시도해 주세요.',
      'Couldn’t cancel the task. Try again.',
    ],
    [
      'status.popupClosedRetry',
      '로그인 창이 닫혔어요. 다시 연결할 수 있어요.',
      'The sign-in window was closed. You can connect again.',
    ],
    [
      'status.dialogClosedRetry',
      '연결 대화상자를 닫았어요. 다시 연결할 수 있어요.',
      'You closed the connection dialog. You can connect again.',
    ],
    [
      'status.connectedSend',
      '연결됐어요. 보낼 내용을 확인한 뒤 직접 보내 주세요.',
      'Connected. Check what you want to send, then send it.',
    ],
    [
      'status.connectedEdited',
      '연결됐어요. 고친 내용을 확인하고 보내기를 눌러 주세요.',
      'Connected. Review your changes, then send your message.',
    ],
    ['status.connectedNoContinue.body', '다시 요청해 주세요.', 'Send your request again.'],
    [
      'status.resumeFailed',
      '응답을 보내지 못했어요. 다시 시도해 주세요.',
      'Couldn’t send your response. Try again.',
    ],
    [
      'skillKey.body',
      '이 스킬에 쓸 키를 고르거나 새로 등록해 주세요. 마친 뒤 대화상자를 닫으면 이어서 진행할게요.',
      'Choose a key for this skill or register a new one. Close this dialog when you’re done, and we’ll continue.',
    ],
    [
      'skillKey.bodyOnSave',
      '이 스킬에 쓸 키를 고르거나 새로 등록해 주세요. 필요한 키를 모두 저장하면 바로 이어서 진행해요.',
      'Choose a key for this skill or register a new one. Once every key it needs is saved, we’ll continue right away.',
    ],
  ])('keeps the reviewed copy of %s in both languages', (key, koText, enText) => {
    expect(koCopy.get(key)).toBe(koText)
    expect(enCopy.get(key)).toBe(enText)
  })
})
