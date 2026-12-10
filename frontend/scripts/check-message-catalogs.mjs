import { readFile } from 'node:fs/promises'

const examplePromptPath = JSON.stringify(['agent', 'new', 'examples', 'items'])

function location(file, keys) {
  let path = ''
  for (const key of keys) {
    path += /^[\w-]+$/u.test(key) ? (path ? '.' : '') + key : '[' + JSON.stringify(key) + ']'
  }
  return path ? file + ': ' + path : file
}

function collect(value, keys, file, nodes) {
  const where = location(file, keys)
  const id = JSON.stringify(keys)
  if (id === examplePromptPath) {
    if (!Array.isArray(value)) throw new Error(where + ' must be an array of example prompts')
    for (const [index, prompt] of value.entries()) {
      for (const field of ['emoji', 'label', 'text']) {
        if (typeof prompt?.[field] !== 'string') {
          throw new Error(where + '[' + index + '].' + field + ' must be a string')
        }
      }
    }
    nodes.set(id, { keys, isGroup: false })
    return
  }
  const isGroup = value !== null && typeof value === 'object' && !Array.isArray(value)
  if (!isGroup && (keys.length === 0 || typeof value !== 'string')) {
    throw new Error(where + (keys.length ? ' must be a message or a group' : ' must be a group'))
  }

  nodes.set(id, { keys, isGroup })
  if (isGroup) {
    for (const [key, child] of Object.entries(value)) {
      collect(child, [...keys, key], file, nodes)
    }
  }
}

async function load(locale) {
  const file = 'messages/' + locale + '.json'
  const text = await readFile(file, 'utf8')
  let value
  try {
    value = JSON.parse(text)
  } catch {
    throw new Error(file + ': invalid JSON')
  }
  const nodes = new Map()
  collect(value, [], file, nodes)
  return { file, nodes }
}

try {
  const [ko, en] = await Promise.all([load('ko'), load('en')])
  for (const [id, { keys, isGroup }] of ko.nodes) {
    const other = en.nodes.get(id)
    if (!other) {
      console.error(location(en.file, keys) + ' is missing')
      process.exitCode = 1
    } else if (isGroup !== other.isGroup) {
      console.error(location(ko.file, keys) + ' and ' + location(en.file, keys) + ' differ in type')
      process.exitCode = 1
    }
  }
  for (const [id, { keys }] of en.nodes) {
    if (!ko.nodes.has(id)) {
      console.error(location(ko.file, keys) + ' is missing')
      process.exitCode = 1
    }
  }
} catch (error) {
  console.error(error.message)
  process.exitCode = 1
}
