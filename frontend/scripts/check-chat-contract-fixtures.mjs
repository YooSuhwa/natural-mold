import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { test } from 'node:test'
import { scanChatContract } from './check-chat-contract.mjs'

function scan(files) {
  const workspace = mkdtempSync(join(tmpdir(), 'moldy-chat-contract-'))
  const root = join(workspace, 'frontend')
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
    rmSync(workspace, { recursive: true, force: true })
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
        import { AIMessage } from '@langchain/core/messages'
        fetch('/api/conversations/id/messages')
        fetch('/api/conversations/id/messages/switch-branch', { method: 'POST' })
        fetch('/api/conversations/id/messages', { method: 'POST' })
        fetch('/api/conversations/id/runs/run/ag-ui-stream')
        const override = process.env.NEXT_PUBLIC_CHAT_RUNTIME
      `,
    }),
    [
      'legacy-package:src/app/chat/page.tsx:@langchain/core/messages',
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

test('keeps room observation and command transport separate from conversation execution', () => {
  const client = 'src/lib/ag-ui/room-client.ts'
  const preset = 'src/components/chat/presets/room-chat.tsx'
  const timeline = 'src/components/chat/presets/room-timeline.tsx'
  const runtime = 'src/components/chat/ag-ui-runtime-section.tsx'
  const page = 'src/app/projects/page.tsx'
  const store = 'src/lib/ag-ui/room-store.ts'
  const code = {
    [client]: [
      "export const submit = (id) => '/api/rooms/' + id + '/commands'",
      'export const submitByBase = (id) => `${roomPath(id)}/commands`',
      'export const observe = (room, id) => `/api/rooms/${room}/assignments/${id}/ag-ui`',
      "export const snapshot = (id) => '/api/rooms/' + id + '/snapshot'",
      'export const history = (id, cursor) => `${roomPath(id)}/history?cursor=${cursor}`',
      'export const detail = (base, id) => `${base}/assignments/${id}/ag-ui`',
    ].join('\n'),
    [store]: 'export class RoomTimelineStore {}',
    [preset]: [
      "import { observe, submit } from '@/lib/ag-ui/room-client'",
      "import { RoomTimelineStore } from '@/lib/ag-ui/room-store'",
      "import { RoomTimeline } from './room-timeline'",
    ].join('\n'),
    [timeline]: "import { useExternalStoreRuntime } from '@assistant-ui/react'",
    'src/components/chat/moldy-chat.tsx': "import { RoomChat } from './presets/room-chat'",
    [runtime]: "import { useAgUiRuntime } from '@assistant-ui/react-ag-ui'",
    [page]: "import { MoldyChat } from '@/components/chat/moldy-chat'",
  }
  assert.deepEqual(scan(code), [])
  assert.deepEqual(
    scan({
      ...code,
      [page]: [
        code[client],
        code[timeline],
        "import { observe } from '@/lib/ag-ui/room-client'",
        "import { RoomTimelineStore } from '@/lib/ag-ui/room-store'",
        "import { RoomTimeline } from '@/components/chat/presets/room-timeline'",
        "import { RoomChat } from '@/components/chat/presets/room-chat'",
      ].join('\n'),
      [preset]: code[preset] + '\n' + code[timeline],
      [timeline]: code[timeline] + "\nimport { observe } from '@/lib/ag-ui/room-client'",
      [client]: [
        "const path = '/api/conversations/id/ag-ui/runs'",
        'const personal = (id) => `/api/conversations/${id}`',
      ].join('\n'),
    }),
    [
      `chat-preset-boundary:${page}:${preset}`,
      `chat-preset-boundary:${page}:${timeline}`,
      `chat-runtime-hook:${page}:useExternalStoreRuntime`,
      `chat-runtime-hook:${preset}:useExternalStoreRuntime`,
      `room-chat-boundary:${page}:${client}`,
      `room-chat-boundary:${page}:${store}`,
      `room-chat-boundary:${timeline}:${client}`,
      ...Array(2).fill(`room-chat-personal-url:${client}:/api/conversations/`),
      ...Array(2).fill(`room-chat-url:${page}:/rooms/:id/ag-ui`),
      ...Array(2).fill(`room-chat-url:${page}:/rooms/:id/commands`),
      `room-chat-url:${page}:/rooms/:id/history`,
      `room-chat-url:${page}:/rooms/:id/snapshot`,
    ].sort(),
  )
})

test('allows the room text settings adapter to submit protected commands', () => {
  const client = 'src/lib/ag-ui/room-client.ts'
  const settings = 'src/components/chat/presets/room-metadata-command.ts'
  const raw = '@/lib/ag-ui/room-client'
  assert.deepEqual(scan({
    [client]: 'export function submitRoomCommand() {}',
    [settings]: `import { submitRoomCommand as send } from '${raw}'`,
    'src/app/projects/page.tsx':
      "import { submitRoomMetadata } from '@/components/chat/presets/room-metadata-command'",
  }), [])
  assert.deepEqual(scan({
    [client]: 'export function submitRoomCommand() {}',
    [settings]: `
      export { send as generic }
      import { submitRoomCommand as send } from '${raw}'
      import * as wire from '${raw}'
      import { observeRoom } from '${raw}'
      export { submitRoomCommand as submit } from '${raw}'
    `,
  }), Array(4).fill(`room-chat-boundary:${settings}:${client}`))
})

test('allows the observation decoder to type its store dependency while rejecting runtime access', () => {
  const decoder = 'src/lib/ag-ui/room-observation.ts'
  const store = 'src/lib/ag-ui/room-store.ts'
  const modules = {
    [store]: 'export class RoomTimelineStore {}',
    [decoder]: [
      "import type { RoomTimelineStore } from './room-store'",
      "import { type RoomReadScope } from './room-store'",
      "export type { RoomChange } from './room-store'",
    ].join('\n'),
  }
  assert.deepEqual(scan(modules), [])
  assert.deepEqual(scan({
    ...modules,
    [decoder]: [
      "import { RoomTimelineStore, type RoomReadScope } from './room-store'",
      "export { RoomTimelineStore as Store } from './room-store'",
    ].join('\n'),
  }), Array(2).fill(`room-chat-boundary:${decoder}:${store}`))
})

test('detects runtime hook aliases, namespace access, re-exports and dynamic imports', () => {
  const page = 'src/app/projects/page.tsx'
  assert.deepEqual(
    scan({
      [page]: `
        import { useAgUiRuntime as attach } from '@assistant-ui/react-ag-ui'
        import * as runtime from '@assistant-ui/react-ag-ui'
        import * as ui from '@assistant-ui/react'
        export { useExternalStoreRuntime as connect } from '@assistant-ui/react'
        runtime.useAgUiRuntime()
        ui['useExternalStoreRuntime']()
        await import('@assistant-ui/react-ag-ui')
      `,
    }),
    [
      ...Array(3).fill(`chat-runtime-hook:${page}:useAgUiRuntime`),
      ...Array(2).fill(`chat-runtime-hook:${page}:useExternalStoreRuntime`),
    ],
  )
})

test('restricts the room read adapter to history windows and read receipts', () => {
  const client = 'src/lib/ag-ui/room-client.ts'
  const adapter = 'src/components/chat/presets/room-history-access.ts'
  const imports = "import { readRoomHistory as history, reportRoomRead } from '@/lib/ag-ui/room-client'"
  const code = { [client]: 'export const readRoomHistory = () => {}', [adapter]: imports }
  assert.deepEqual(scan(code), [])
  assert.deepEqual(scan({
    ...code,
    [adapter]: [
      imports,
      'export { history }',
      "import { observeRoom } from '@/lib/ag-ui/room-client'",
      "export { reportRoomRead } from '@/lib/ag-ui/room-client'",
    ].join('\n'),
  }), Array(3).fill(`room-chat-boundary:${adapter}:${client}`))
})

test('limits office work actions to the protected command, snapshot and wait client', () => {
  const specifier = '@moldy/room-client/room-client'
  const shared = '../packages/room-client/src/room-client.ts'
  const adapter = '../office/src/office-work-actions.tsx'
  const imports = `import { loadRoomInlineWait, readRoomAssignmentSnapshot, submitRoomCommand as submit } from '${specifier}'`
  const code = { [shared]: 'export const submitRoomCommand = () => {}', [adapter]: imports }
  assert.deepEqual(scan(code), [])
  assert.deepEqual(scan({
    ...code,
    [adapter]: `${imports}\nexport { submit }\nimport { observeRoom } from '${specifier}'`,
  }), Array(2).fill(`room-chat-boundary:${adapter}:src/lib/ag-ui/room-client.ts`))
})

test('keeps the office composer and room reader on their own client bindings', () => {
  const specifier = '@moldy/room-client/room-client'
  const shared = '../packages/room-client/src/room-client.ts'
  const reader = '../office/src/room-reader.ts'
  const console = '../office/src/room-console.tsx'
  const code = {
    [shared]: 'export const submitRoomCommand = () => {}',
    [reader]: `import { observeRoom, loadOlderRoomMessages } from '${specifier}'`,
    [console]: `import { submitRoomCommand as submit } from '${specifier}'`,
  }
  assert.deepEqual(scan(code), [])
  assert.deepEqual(scan({
    ...code,
    [reader]: `${code[reader]}\nimport { submitRoomCommand } from '${specifier}'`,
    [console]: `${code[console]}\nexport { submit }\nimport * as client from '${specifier}'`,
  }), [
    ...Array(2).fill(`room-chat-boundary:${console}:src/lib/ag-ui/room-client.ts`),
    `room-chat-boundary:${reader}:src/lib/ag-ui/room-client.ts`,
  ])
})

test('keeps the office record reader read-only and raw room operations out of work dialogs', () => {
  const client = '../packages/room-client/src/room-client.ts'
  const reader = '../packages/room-client/src/office-work-record.ts'
  const recordImport = "import { readRoomWorkData as read } from './room-client'"
  const files = { [client]: 'export function readRoomWorkData() {}', [reader]: recordImport }
  assert.deepEqual(scan(files), [])
  const violation = file => 'room-chat-boundary:' + file + ':src/lib/ag-ui/room-client.ts'
  assert.deepEqual(scan({
    ...files,
    [reader]: recordImport + "\nexport { read }\nimport { submitRoomCommand } from './room-client'",
  }), [violation(reader), violation(reader)])
  for (const name of ['work-actions', 'work-followup', 'work-inbox-dialog']) {
    const file = '../office/src/' + name + '.tsx'
    for (const binding of ['readRoomWorkData', 'readRoomHistory', 'readRoomAssignmentSnapshot', 'submitRoomCommand']) {
      assert.deepEqual(scan({
        ...files,
        [file]: "import { " + binding + " } from '@moldy/room-client/room-client'",
      }), [violation(file)])
    }
  }
})
