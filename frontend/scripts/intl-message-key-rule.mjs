import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

const directory = join(import.meta.dirname, '../messages')
const catalogs = readdirSync(directory)
  .filter((file) => file.endsWith('.json'))
  .map((file) => [file, JSON.parse(readFileSync(join(directory, file), 'utf8'))])

function lookup(catalog, key) {
  let value = catalog
  for (const part of key.split('.')) {
    if (!value || typeof value !== 'object' || !Object.hasOwn(value, part)) return undefined
    value = value[part]
  }
  return value
}

function literal(node) {
  if (node?.type === 'Literal' && typeof node.value === 'string') return node.value
  if (node?.type === 'TemplateLiteral' && node.expressions.length === 0)
    return node.quasis[0].value.cooked
}

function checkTranslator(context, variable, namespace) {
  for (const { identifier } of variable.references) {
    let callee = identifier
    let raw = false
    if (identifier.parent.type === 'MemberExpression' && identifier.parent.object === identifier) {
      callee = identifier.parent
      if (callee.computed || !['rich', 'markup', 'raw'].includes(callee.property.name)) continue
      raw = callee.property.name === 'raw'
    }
    const call = callee.parent
    if (call.type !== 'CallExpression' || call.callee !== callee) continue
    const key = literal(call.arguments[0])
    if (key == null) continue
    const full = namespace ? `${namespace}.${key}` : key
    const missing = catalogs
      .filter(([, catalog]) => {
        const value = lookup(catalog, full)
        return raw ? value === undefined : typeof value !== 'string'
      })
      .map(([file]) => file)
    if (missing.length)
      context.report({
        node: call.arguments[0],
        messageId: 'missing',
        data: { key: full, files: missing.join(', ') },
      })
  }
}

export const messageKeyRule = {
  meta: {
    type: 'problem',
    schema: [],
    messages: { missing: 'Correct the next-intl key "{{key}}" or add it to {{files}}.' },
  },
  create(context) {
    const source = context.sourceCode
    return {
      ImportSpecifier(specifier) {
        const moduleName = specifier.parent.source.value
        const name = specifier.imported.name
        if (
          !(moduleName === 'next-intl' && name === 'useTranslations') &&
          !(moduleName === 'next-intl/server' && name === 'getTranslations')
        )
          return
        const [factory] = source.getDeclaredVariables(specifier)
        for (const { identifier } of factory.references) {
          const call = identifier.parent
          if (call.type !== 'CallExpression' || call.callee !== identifier) continue
          const init = call.parent.type === 'AwaitExpression' ? call.parent : call
          const decl = init.parent
          if (
            decl.type !== 'VariableDeclarator' ||
            decl.init !== init ||
            decl.id.type !== 'Identifier' ||
            decl.parent.kind !== 'const'
          )
            continue
          const namespace = call.arguments.length ? literal(call.arguments[0]) : ''
          if (namespace == null) continue
          const [translator] = source.getDeclaredVariables(decl)
          checkTranslator(context, translator, namespace)
        }
      },
    }
  },
}
