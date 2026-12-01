import { readFileSync, readdirSync } from 'node:fs'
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

export function scanChatContract(root) {
  const options = {
    baseUrl: root,
    paths: { '@/*': ['src/*'] },
    moduleResolution: ts.ModuleResolutionKind.Bundler,
  }
  const moduleCache = ts.createModuleResolutionCache(root, (path) => path, options)
  const violations = []
  for (const path of sourceFiles(join(root, 'src'))) {
    const file = relative(root, path).split(sep).join('/')
    const source = ts.createSourceFile(
      path,
      readFileSync(path, 'utf8'),
      ts.ScriptTarget.Latest,
      true,
    )
    const namespaces = new Set()
    const primitives = new Set()
    const report = (rule, detail, node) => {
      const line = source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1
      violations.push({ id: `${rule}:${file}:${detail}`, file, line })
    }

    function checkModule(specifier, node, bindings) {
      const name = specifier.text
      const names = bindings?.map((binding) => (binding.propertyName ?? binding.name).text)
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
      const target = relative(root, absolute).split(sep).join('/')
      if (
        chatInternals.has(target) && !chatInternals.has(file) &&
        !file.startsWith('src/components/chat/presets/')
      ) report('chat-preset-boundary', target, node)
      if (target === thread && file !== shell) report('chat-thread', target, node)
      if (target === 'src/lib/ag-ui/moldy-agent.ts' && file !== runtime) {
        report('ag-ui-agent', target, node)
      }
      if (oldTransport.test('/' + target)) report('legacy-transport', target, node)
    }

    function visit(node) {
      if (ts.isImportDeclaration(node) && !node.importClause?.isTypeOnly) {
        const specifier = node.moduleSpecifier
        const named = node.importClause?.namedBindings
        if (isString(specifier)) {
          if (named && ts.isNamespaceImport(named) && specifier.text === '@assistant-ui/react') {
            namespaces.add(named.name.text)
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
            ? node.exportClause.elements
            : undefined
        checkModule(node.moduleSpecifier, node, names)
      }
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
      if (isString(node) || ts.isTemplateExpression(node)) {
        const value = node.getText(source)
        const legacy = oldUrl.exec(value)
        if (legacy) report('legacy-url', legacy[0], node)
        if (isString(node) && oldRuntimeEnvironment.test(node.text))
          report('legacy-runtime-selection', node.text, node)
        if (value.includes('/ag-ui/runs') && !standardWire.has(file))
          report('ag-ui-url', '/ag-ui/runs', node)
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
