import { execFileSync } from 'node:child_process'
import { existsSync, readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'

const sourceModule = (name) =>
  /^frontend\/src\/.*\.[cm]?tsx?$/.test(name) && !/(?:__tests__\/|\.(?:test|spec)\.)/.test(name)

function facts(file, source) {
  const imports = ts.preProcessFile(source, true, true).importedFiles.flatMap(({ fileName }) => {
    if (fileName.startsWith('@/')) return ['frontend/src/' + fileName.slice(2)]
    return fileName.startsWith('.') ? [path.posix.join(path.posix.dirname(file), fileName)] : []
  })
  const namespaces = []
  const strings = []
  function visit(node) {
    if (ts.isStringLiteralLike(node)) strings.push(node.text)
    if (
      ts.isCallExpression(node) &&
      ts.isIdentifier(node.expression) &&
      ['useTranslations', 'getTranslations'].includes(node.expression.text)
    ) {
      const arg = node.arguments[0]
      if (arg && ts.isStringLiteralLike(arg)) namespaces.push(arg.text)
    }
    ts.forEachChild(node, visit)
  }
  visit(ts.createSourceFile(file, source, ts.ScriptTarget.Latest, false))
  return { imports, namespaces, strings }
}

// Check dependencies that just lost a production consumer. Framework entry points and
// existing unreferenced modules have independent lifecycles.
export function lostConsumers(removed, current, catalog) {
  const liveImports = new Set()
  const liveStrings = new Set()
  function resolve(spec) {
    const base = spec.replace(/\.[cm]?jsx?$/, '')
    return [spec, ...['.ts', '.tsx', '/index.ts', '/index.tsx'].map((ext) => base + ext)].find(
      (name) => current.has(name),
    )
  }
  for (const [file, source] of current) {
    const info = facts(file, source)
    for (const spec of info.imports) liveImports.add(resolve(spec))
    for (const literal of info.strings) liveStrings.add(literal)
  }
  const issues = new Set()
  for (const [file, source] of removed) {
    const { imports, namespaces } = facts(file, source)
    for (const spec of imports) {
      const target = resolve(spec)
      if (
        target &&
        /^frontend\/src\/(components|features|lib|hooks)\//.test(target) &&
        !liveImports.has(target)
      )
        issues.add('unreferenced module ' + target)
    }
    for (const ns of namespaces) {
      // Also recognize parent and relative dotted lookups (t('dialog.title')).
      const parts = ns.split('.')
      if (!parts.reduce((obj, key) => obj?.[key], catalog)) continue
      const possible = parts.map((_, i) => parts.slice(i).join('.'))
      const used = [...liveStrings].some((literal) =>
        possible.some((key) => key === literal || literal.startsWith(key + '.')),
      )
      if (!used) issues.add('unreferenced message namespace ' + ns)
    }
  }
  return [...issues].sort()
}

function main() {
  const base = process.argv[2]
  if (!/^[0-9a-f]{40}$/.test(base ?? '')) throw new Error('expected a full base commit SHA')
  const root = execFileSync('git', ['rev-parse', '--show-toplevel'], { encoding: 'utf8' }).trimEnd()
  const git = (...args) =>
    execFileSync('git', args, { cwd: root, encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 })
  const deleted = git(
    'diff',
    '--diff-filter=D',
    '--no-renames',
    '--name-only',
    '-z',
    base,
    '--',
    'frontend/src',
  )
    .split('\0')
    .filter(sourceModule)
  if (!deleted.length) return
  const removed = new Map(deleted.map((name) => [name, git('show', base + ':' + name)]))
  const files = git(
    'ls-files',
    '--cached',
    '--others',
    '--exclude-standard',
    '-z',
    '--',
    'frontend/src',
  )
    .split('\0')
    .filter(sourceModule)
  const current = new Map(
    files
      .filter((name) => existsSync(path.join(root, name)))
      .map((name) => [name, readFileSync(path.join(root, name), 'utf8')]),
  )
  const issues = lostConsumers(
    removed,
    current,
    JSON.parse(readFileSync(path.join(root, 'frontend/messages/ko.json'), 'utf8')),
  )
  for (const issue of issues) console.error(issue)
  if (issues.length) process.exitCode = 1
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main()
