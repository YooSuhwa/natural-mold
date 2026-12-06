import { existsSync, readFileSync, readdirSync } from 'node:fs'
import { join, relative, resolve, sep } from 'node:path'
import { pathToFileURL } from 'node:url'
import ts from 'typescript'

const shell = 'src/components/chat/moldy-chat-view.tsx'
const chatInternals = new Set([
  shell,
  'src/components/chat/ag-ui-runtime-section.tsx',
  'src/components/chat/chat-runtime-section.tsx',
  'src/components/chat/chat-runtime-frame.tsx',
  'src/lib/ag-ui/use-chat-history-display.ts',
])
const thread = 'src/components/chat/assistant-thread.tsx'
const runtime = 'src/lib/ag-ui/use-chat-session.ts'
const roomPreset = 'src/components/chat/presets/room-chat.tsx'
const roomTimeline = 'src/components/chat/presets/room-timeline.tsx'
const roomMetadata = 'src/components/chat/presets/room-metadata-command.ts'
const roomHistory = 'src/components/chat/presets/room-history-access.ts'
const adapterBindings = new Map([
  [roomMetadata, new Set(['submitRoomCommand'])],
  [roomHistory, new Set(['readRoomHistory', 'reportRoomRead'])],
  ['../office/src/office-work-actions.tsx', new Set([
    'loadRoomInlineWait', 'readRoomAssignmentSnapshot', 'submitRoomCommand',
  ])],
  ['../office/src/room-console.tsx', new Set(['submitRoomCommand'])],
  ['../office/src/room-reader.ts', new Set(['observeRoom', 'loadOlderRoomMessages'])],
])
const roomClient = 'src/lib/ag-ui/room-client.ts'
const roomStore = 'src/lib/ag-ui/room-store.ts'
const runtimeHooks = new Map([
  ['@assistant-ui/react-ag-ui', { name: 'useAgUiRuntime', owner: 'src/components/chat/ag-ui-runtime-section.tsx' }],
  ['@assistant-ui/react', { name: 'useExternalStoreRuntime', owner: roomTimeline }],
])
const standardWire = new Set(['src/lib/ag-ui/moldy-agent.ts', 'src/lib/ag-ui/control-commands.ts'])
const oldPackages = new Set([
  '@assistant-ui/react-langchain',
  '@langchain/langgraph-sdk',
  '@microsoft/fetch-event-source',
])
const oldTransport =
  /(?:\/lib\/sse\/stream-(?:chat|resume|edit|regenerate|assistant|builder-message|builder-resume)|\/lib\/chat\/(?:use-chat-runtime|langgraph-runtime\/(?:moldy-agent-transport|use-moldy-langgraph-stream)))\.tsx?$/
const oldUrl =
  /\/(?:langgraph\/(?:threads\/|state\b)|assistant\/message(?:\/resume)?\b|assist(?=[`'"?])|ag-ui-stream\b|messages\/(?:resume|edit|regenerate)\b|agents\/[^/]+\/conversations\/start\b|builder\/[^/]+\/(?:messages|confirm)\b|conversations\/[^/]+\/(?:history|stream)(?=[`'"?])|conversations\/[^/]+\/runs\/[^/]+\/stream(?=[`'"?])|child-tasks\/[^/]+\/instructions\b|threads\/[^/]+\/(?:history|runs\/[^/]+\/cancel)\b)/
const postOnlyRetiredUrl =
  /\/api\/conversations\/[^/]+\/(?:messages|runs\/[^/]+\/steers)(?=[`'"?])/
const oldRuntimeEnvironment = /^NEXT_PUBLIC_CHAT_(?:RUNTIME|STREAM_PROTOCOL)$/

function sourceFiles(directory) {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name)
    if (entry.isDirectory())
      return ['__tests__', '__fixtures__'].includes(entry.name) ? [] : sourceFiles(path)
    return /\.[cm]?[jt]sx?$/.test(entry.name) &&
      !/\.(?:test|spec|stories|d)\.[cm]?[jt]sx?$/.test(entry.name)
      ? [path]
      : []
  })
}

function isString(node) {
  return node && (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node))
}

function isConcatenation(node) {
  return ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.PlusToken
}

// Keep path segments on either side of a dynamic ID so template literals and
// concatenation enforce the same boundary. Only URL-shaped strings are matched.
function pathPattern(node) {
  if (isString(node)) return node.text
  if (ts.isTemplateExpression(node))
    return node.head.text + node.templateSpans.map((span) => '*' + span.literal.text).join('')
  if (isConcatenation(node)) return pathPattern(node.left) + pathPattern(node.right)
  if (ts.isParenthesizedExpression(node)) return pathPattern(node.expression)
  return '*'
}

export function scanChatContract(root) {
  const options = {
    baseUrl: root,
    paths: { '@/*': ['src/*'], '@moldy/room-client/*': ['../packages/room-client/src/*'] },
    moduleResolution: ts.ModuleResolutionKind.Bundler,
  }
  const moduleCache = ts.createModuleResolutionCache(root, (path) => path, options)
  const violations = []
  const trees = ['src', '../packages/room-client/src', '../office/src']
    .map((tree) => resolve(root, tree)).filter(existsSync)
  const shared = '../packages/room-client/src/'
  for (const path of trees.flatMap(sourceFiles)) {
    const file = relative(root, path).split(sep).join('/')
    const source = ts.createSourceFile(
      path,
      readFileSync(path, 'utf8'),
      ts.ScriptTarget.Latest,
      true,
    )
    const namespaces = new Set()
    const sdkNamespaces = new Map()
    const adapterImports = new Set()
    const adapterExports = []
    const hasRoomBase = /\/api\/rooms\/|\broomPath\s*\(/.test(source.text)
    const primitives = new Set()
    const report = (rule, detail, node) => {
      const line = source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1
      violations.push({ id: `${rule}:${file}:${detail}`, file, line })
    }

    function checkModule(specifier, node, bindings) {
      const name = specifier.text
      const names = bindings?.map((binding) => (binding.propertyName ?? binding.name).text)
      const hook = runtimeHooks.get(name)
      if (hook && file !== hook.owner && (!names || names.includes(hook.name)))
        report('chat-runtime-hook', hook.name, node)
      if (oldPackages.has(name) || name.startsWith('@langchain/langgraph-sdk/')) {
        report('legacy-package', name, node)
      }
      if (name === '@assistant-ui/react') {
        if (names?.includes('useLocalRuntime') && file !== 'src/components/chat/presets/use-draft-chat-runtime.ts')
          report('chat-draft-runtime', name, node)
        if (file !== shell && (!names || names.includes('AssistantRuntimeProvider'))) {
          report('chat-provider', name, node)
        }
      }
      const absolute = ts.resolveModuleName(name, path, options, ts.sys, moduleCache).resolvedModule
        ?.resolvedFileName
      if (!absolute) return
      const resolved = relative(root, absolute).split(sep).join('/')
      const target = resolved.startsWith(shared)
        ? resolved.replace(shared, 'src/lib/ag-ui/')
        : resolved
      // Keep the existing frontend import paths while the wire implementation is shared.
      const bridge = resolved.startsWith(shared) && target === file &&
        ts.isExportDeclaration(node) && !node.exportClause
      const sharedClientStore = file === shared + 'room-client.ts' && target === roomStore
      const officeReader = file === '../office/src/room-reader.ts' && target === roomStore &&
        ts.isImportDeclaration(node) && !node.importClause?.name &&
        names?.length === 1 && names[0] === 'RoomTimelineStore'
      const officeSource = target === roomClient && ts.isImportDeclaration(node) &&
        !node.importClause?.name && names?.length && (
          (file === '../office/src/collaboration-source.ts' &&
            names.every((name) => ['readRoomAssignmentSnapshot', 'readRoomHistory'].includes(name))) ||
          (file === '../office/src/collaboration-target.ts' &&
            names.length === 1 && names[0] === 'readRoomHistory')
        )
      if (
        chatInternals.has(target) && !chatInternals.has(file) &&
        !file.startsWith('src/components/chat/presets/')
      ) report('chat-preset-boundary', target, node)
      if (target === thread && file !== shell) report('chat-thread', target, node)
      if (
        (target === roomPreset && file !== 'src/components/chat/moldy-chat.tsx') ||
        (target === roomTimeline && file !== roomPreset)
      ) report('chat-preset-boundary', target, node)
      if (target === 'src/lib/ag-ui/moldy-agent.ts' && file !== runtime) {
        report('ag-ui-agent', target, node)
      }
      if ((target === roomClient || target === roomStore) && file !== roomPreset && !bridge && !sharedClientStore && !officeReader && !officeSource) {
        const allowed = adapterBindings.get(file)
        if (allowed && target === roomClient && ts.isImportDeclaration(node) &&
          !node.importClause?.name && names?.length && names.every((name) => allowed.has(name))) {
          for (const binding of bindings) adapterImports.add(binding.name.text)
        }
        else if (file !== roomClient || target !== roomStore)
          report('room-chat-boundary', target, node)
      }
      if (oldTransport.test('/' + target)) report('legacy-transport', target, node)
    }

    function visit(node) {
      if (ts.isImportDeclaration(node) && !node.importClause?.isTypeOnly) {
        const specifier = node.moduleSpecifier
        const named = node.importClause?.namedBindings
        if (isString(specifier)) {
          if (named && ts.isNamespaceImport(named) && runtimeHooks.has(specifier.text)) {
            sdkNamespaces.set(named.name.text, runtimeHooks.get(specifier.text))
            if (specifier.text === '@assistant-ui/react') namespaces.add(named.name.text)
          } else {
            const members =
              named && ts.isNamedImports(named)
                ? named.elements.filter((item) => !item.isTypeOnly)
                : undefined
            if (members?.length || !members || node.importClause?.name)
              checkModule(specifier, node, members)
            if (specifier.text === '@assistant-ui/react') {
              for (const member of members ?? []) {
                if ((member.propertyName ?? member.name).text === 'ThreadPrimitive')
                  primitives.add(member.name.text)
              }
            }
          }
        }
      }
      if (ts.isExportDeclaration(node) && !node.isTypeOnly && isString(node.moduleSpecifier)) {
        const names =
          node.exportClause && ts.isNamedExports(node.exportClause)
            ? node.exportClause.elements.filter((item) => !item.isTypeOnly)
            : undefined
        if (!names || names.length) checkModule(node.moduleSpecifier, node, names)
      }
      if (
        adapterBindings.has(file) && ts.isExportDeclaration(node) && !node.isTypeOnly &&
        !node.moduleSpecifier && node.exportClause && ts.isNamedExports(node.exportClause)
      ) adapterExports.push(node)
      if (
        ts.isCallExpression(node) &&
        node.expression.kind === ts.SyntaxKind.ImportKeyword &&
        isString(node.arguments[0])
      ) {
        checkModule(node.arguments[0], node)
      }
      if (ts.isPropertyAccessExpression(node)) {
        if (oldRuntimeEnvironment.test(node.name.text)) {
          report('legacy-runtime-selection', node.name.text, node)
        }
        if (
          file !== shell &&
          namespaces.has(node.expression.getText(source)) &&
          node.name.text === 'AssistantRuntimeProvider'
        )
          report('chat-provider', '@assistant-ui/react', node)
        const object = node.expression
        const namespaceThread =
          ts.isPropertyAccessExpression(object) &&
          object.name.text === 'ThreadPrimitive' &&
          namespaces.has(object.expression.getText(source))
        if (
          file !== thread &&
          node.name.text === 'Root' &&
          (namespaceThread || primitives.has(object.getText(source)))
        ) {
          report('chat-thread-root', 'ThreadPrimitive.Root', node)
        }
      }
      if (ts.isPropertyAccessExpression(node) || ts.isElementAccessExpression(node)) {
        const member = ts.isPropertyAccessExpression(node) ? node.name : node.argumentExpression
        const hook = sdkNamespaces.get(node.expression.getText(source))
        if (hook && file !== hook.owner && member.text === hook.name)
          report('chat-runtime-hook', hook.name, node)
      }
      if (isString(node) || ts.isTemplateExpression(node)) {
        const value = node.getText(source)
        const legacy = oldUrl.exec(value)
        if (legacy) report('legacy-url', legacy[0], node)
        if (isString(node) && oldRuntimeEnvironment.test(node.text))
          report('legacy-runtime-selection', node.text, node)
      }
      if (
        (isString(node) || ts.isTemplateExpression(node) || isConcatenation(node)) &&
        !isConcatenation(node.parent)
      ) {
        const path = pathPattern(node)
        const roomRoute =
          /(?:\/api|^\*?)\/rooms\/[^/?#]+(?:\/assignments\/[^/?#]+)?\/(ag-ui|snapshot|history|commands|read)(?:[/?#]|$)/.exec(path)
        // A shared room base may already contain the room ID. Check the
        // relative suffix too, without granting the room client personal URLs.
        const suffix =
          /^\*?\/(?:assignments\/[^/?#]+\/)?(ag-ui|snapshot|history|commands|read)(?:[/?#]|$)/.exec(path)
        const relativeRoom =
          suffix && (hasRoomBase || (suffix[1] === 'ag-ui' && !standardWire.has(file)))
        const roomOperation = roomRoute?.[1] ?? (relativeRoom ? suffix[1] : undefined)
        if ((file === roomClient || file === shared + 'room-client.ts') && path.includes('/api/conversations/')) {
          report('room-chat-personal-url', '/api/conversations/', node)
        } else if (roomOperation) {
          if (file !== roomClient && file !== shared + 'room-client.ts') report('room-chat-url', '/rooms/:id/' + roomOperation, node)
        } else if (path.includes('/ag-ui/runs') && !standardWire.has(file)) {
          report('ag-ui-url', '/ag-ui/runs', node)
        }
      }
      if (ts.isCallExpression(node)) {
        const [url, options] = node.arguments
        if (
          url &&
          options &&
          (isString(url) || ts.isTemplateExpression(url)) &&
          ts.isObjectLiteralExpression(options)
        ) {
          const post = options.properties.some(
            (property) =>
              ts.isPropertyAssignment(property) &&
              property.name.getText(source).replace(/['"]/g, '') === 'method' &&
              isString(property.initializer) &&
              property.initializer.text.toUpperCase() === 'POST',
          )
          const retired = post && postOnlyRetiredUrl.exec(url.getText(source))
          if (retired) report('legacy-url', retired[0], url)
        }
      }
      ts.forEachChild(node, visit)
    }
    visit(source)
    for (const node of adapterExports) {
      if (node.exportClause.elements.some((item) =>
        !item.isTypeOnly && adapterImports.has((item.propertyName ?? item.name).text)))
        report('room-chat-boundary', roomClient, node)
    }
  }
  return violations
}

function run() {
  const root = process.cwd()
  const diagnostics = scanChatContract(root)
  for (const violation of diagnostics)
    console.error(`${violation.file}:${violation.line} ${violation.id}`)
  if (diagnostics.length) process.exitCode = 1
  else console.log('Chat contract passed.')
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) run()
