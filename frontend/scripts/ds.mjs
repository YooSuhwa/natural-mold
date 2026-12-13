import { readFileSync, existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { strict as assert } from 'node:assert'
import ts from 'typescript'
import { checkRoutes, existingAtBase } from './design/routes.mjs'
import { designRoutes } from '../e2e/helpers/design-routes.ts'
import { findDesignSystemWarnings } from './check-design-system.mjs'

const root = fileURLToPath(new URL('../../', import.meta.url))
const read = (file) => readFileSync(root + file, 'utf8')
const registry = (name) => JSON.parse(read('frontend/scripts/design/' + name + '.json'))
const components = registry('components'),
  templates = registry('templates')
const examplesPath = 'frontend/scripts/design/examples.tsx'
const examples = ts.createSourceFile(examplesPath, read(examplesPath), ts.ScriptTarget.Latest, true)
const tokens = Object.entries(JSON.parse(read('packages/design-tokens/tokens.yaml'))).flatMap(
  ([scope, values]) => Object.entries(values).map(([name, value]) => ({ name, scope, value })),
)
const [cmd, key] = process.argv.slice(2)
function lookup({ name, module, ...notes }) {
  const path = 'frontend/src/' + module.slice(2) + '.tsx'
  const source = ts.createSourceFile(path, read(path), ts.ScriptTarget.Latest, true)
  const exported = source.statements.some((s) =>
    ts.isExportDeclaration(s)
      ? s.exportClause?.elements?.some((e) => e.name.text === name)
      : s.modifiers?.some((m) => m.kind === ts.SyntaxKind.ExportKeyword) &&
        (s.name?.text === name ||
          s.declarationList?.declarations.some((d) => d.name.getText() === name)),
  )
  assert(exported, name + ' export missing at ' + path)
  const declaration = source.statements.find((s) => s.name?.text === name)
  const parameter = declaration?.parameters?.[0]?.type
  const props = source.statements.find((s) => s.name?.text && s.name.text === parameter?.getText())
  return [
    `import { ` + name + ` } from '` + module + `'`,
    path,
    props?.getText() ?? parameter?.getText(),
    ...Object.values(notes),
  ]
    .filter(Boolean)
    .join('\n')
}
function template(t) {
  assert(existsSync(root + t.example), t.example)
  const name = t.id[0].toUpperCase() + t.id.slice(1) + 'Example'
  const matches = examples.statements.filter(
    (node) =>
      ts.isFunctionDeclaration(node) &&
      node.name?.text === name &&
      node.body &&
      node.modifiers?.some((modifier) => modifier.kind === ts.SyntaxKind.ExportKeyword),
  )
  assert.equal(matches.length, 1, name)
  return [...Object.values(t), examplesPath, matches[0].getText(examples), ''].join('\n')
}
const match = (row, key) => key && JSON.stringify(row).toLowerCase().includes(key.toLowerCase())
function show(lines) {
  if (!lines.length) {
    console.error('해당 항목이 없습니다. --list로 이름을 확인하세요.')
    process.exitCode = 1
  } else console.log(lines.join('\n\n'))
}
async function checkSharedSurfaces() {
  const css = read('frontend/src/app/globals.css') + '\n' + read('frontend/src/app/system.css')
  const names = new Set(css.match(/\.moldy-[\w-]+/g))
  assert(
    names.size <= 121,
    'Keep feature-specific selectors in local CSS modules. Global count: ' + names.size,
  )
  const current = {}
  for (const { rule, filePath } of await findDesignSystemWarnings(root + 'frontend/src')) {
    const key = rule + ':' + filePath
    current[key] = (current[key] ?? 0) + 1
  }
  assert.deepEqual(
    current,
    registry('card-baseline'),
    'Review changed nested surfaces and remove resolved entries from the baseline',
  )
  for (const cssFile of ['tokens.css', 'scoped.css']) {
    assert(
      read('frontend/Dockerfile').includes('packages/design-tokens/' + cssFile),
      cssFile + ' missing in the production build',
    )
    assert(
      read('scripts/prepare-isolated-run.py').includes('"' + cssFile + '"'),
      cssFile + ' missing from the isolated test build',
    )
  }
  console.log(names.size + ' global selectors, no new card structure warnings')
}

switch (cmd) {
  case 'check':
    const total = checkRoutes(
      root + 'frontend/src/app',
      registry('existing-routes'),
      designRoutes,
      key ? existingAtBase(root, key) : undefined,
    )
    console.log(total + ' routes, ' + designRoutes.length + ' shared browser cases')
    await checkSharedSurfaces()
    assert.deepEqual(
      templates.map((t) => t.id),
      ['list', 'settings', 'editor', 'chat', 'wizard', 'state'],
    )
    assert.equal(new Set(components.map((c) => c.name)).size, components.length)
    components.forEach(lookup)
    templates.forEach(template)
    console.log(
      components.length +
        ' components, ' +
        templates.length +
        ' templates, ' +
        tokens.length +
        ' tokens',
    )
    break
  case undefined:
  case '--list':
    console.log(
      [
        ...templates.map((t) => 'template ' + t.id + ' ' + t.name),
        ...components.map((c) => c.name + ' ' + c.purpose),
      ].join('\n'),
    )
    break
  case '--token':
    show(
      tokens
        .filter((t) => !key || t.name.includes(key))
        .map((t) => t.name + ' [' + t.scope + '] ' + JSON.stringify(t.value)),
    )
    break
  case 'template':
    show(templates.filter((t) => t.id === key).map(template))
    break
  case '--find': {
    const query = key === '빈 화면' ? 'EmptyState' : key
    show([
      ...components.filter((c) => match(c, query)).map(lookup),
      ...templates.filter((t) => match(t, query)).map(template),
    ])
    break
  }
  default:
    show(components.filter((c) => c.name === cmd).map(lookup))
}
