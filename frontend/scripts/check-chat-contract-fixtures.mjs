import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { test } from 'node:test'
import { scanChatContract } from './check-chat-contract.mjs'

function scan(files) {
  const root = mkdtempSync(join(tmpdir(), 'moldy-chat-contract-'))
  try {
    for (const [path, contents] of Object.entries(files)) {
      const target = join(root, path)
      mkdirSync(dirname(target), { recursive: true })
      writeFileSync(target, contents)
    }
    return scanChatContract(root)
      .map(({ id }) => id)
      .sort()
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
}

test('keeps the runtime provider and standard wire in their intended modules', () => {
  assert.deepEqual(
    scan({
      'src/components/chat/moldy-chat-view.tsx':
        "import { AssistantRuntimeProvider } from '@assistant-ui/react'",
      'src/app/chat/page.tsx': "import { MoldyChat } from '@/components/chat/moldy-chat'",
      'src/lib/ag-ui/control-commands.ts': "const path = '/api/conversations/id/ag-ui/runs'",
    }),
    [],
  )
})

test('detects aliases, namespace roots, re-exports and alternate transport imports', () => {
  assert.deepEqual(
    scan({
      'src/app/chat/page.tsx': `
        import { AssistantRuntimeProvider as Provider } from '@assistant-ui/react'
        import * as Chat from '@assistant-ui/react'
        export { AssistantThread as OldChat } from '@/components/chat/assistant-thread'
        import('../../lib/sse/stream-assistant')
        const root = Chat.ThreadPrimitive.Root
        const path = '/api/conversations/id/ag-ui/runs'
      `,
      'src/components/chat/assistant-thread.tsx': 'export function AssistantThread() {}',
      'src/lib/sse/stream-assistant.ts': 'export function streamAssistant() {}',
    }),
    [
      'ag-ui-url:src/app/chat/page.tsx:/ag-ui/runs',
      'chat-provider:src/app/chat/page.tsx:@assistant-ui/react',
      'chat-thread-root:src/app/chat/page.tsx:ThreadPrimitive.Root',
      'chat-thread:src/app/chat/page.tsx:src/components/chat/assistant-thread.tsx',
      'legacy-transport:src/app/chat/page.tsx:src/lib/sse/stream-assistant.ts',
    ],
  )
})

test('rejects retired write methods while preserving transcript and branch requests', () => {
  assert.deepEqual(
    scan({
      'src/app/chat/page.tsx': `
        import { Client } from '@langchain/langgraph-sdk'
        fetch('/api/conversations/id/messages')
        fetch('/api/conversations/id/messages/switch-branch', { method: 'POST' })
        fetch('/api/conversations/id/messages', { method: 'POST' })
        fetch('/api/conversations/id/runs/run/ag-ui-stream')
        const override = process.env.NEXT_PUBLIC_CHAT_RUNTIME
      `,
    }),
    [
      'legacy-package:src/app/chat/page.tsx:@langchain/langgraph-sdk',
      'legacy-runtime-selection:src/app/chat/page.tsx:NEXT_PUBLIC_CHAT_RUNTIME',
      'legacy-url:src/app/chat/page.tsx:/ag-ui-stream',
      'legacy-url:src/app/chat/page.tsx:/api/conversations/id/messages',
    ],
  )
})

test('screens cannot bypass the preset by importing a runtime or restoring their own chat history', () => {
  const modules = [
    'components/chat/ag-ui-runtime-section.tsx',
    'components/chat/chat-runtime-section.tsx',
    'lib/ag-ui/use-chat-history-display.ts',
  ]
  const page = 'src/app/example/page.tsx'
  const files = Object.fromEntries(modules.map((module) => ['src/' + module, 'export const hook = 1']))
  files[page] = modules.map((module) => `import('@/${module.replace(/\.tsx?$/, '')}')`).join('\n')
  assert.deepEqual(scan(files), modules.map((module) => `chat-preset-boundary:${page}:src/${module}`).sort())
})
