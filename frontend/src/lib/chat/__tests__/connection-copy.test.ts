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
})
