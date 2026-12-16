import { parse, TYPE } from '@formatjs/icu-messageformat-parser'
import { readFile } from 'node:fs/promises'

const examplePromptPath = JSON.stringify(['agent', 'new', 'examples', 'items'])

function location(file, keys) {
  let path = ''
  for (const key of keys) {
    path += /^[\w-]+$/u.test(key) ? (path ? '.' : '') + key : '[' + JSON.stringify(key) + ']'
  }
  return path ? file + ': ' + path : file
}

function argumentsOf(message,where) {
  const args=new Map()
  function visit(parts){
    for(const part of parts){
      if(part.type===TYPE.literal || part.type===TYPE.pound)continue
      const type=part.type===TYPE.plural ? TYPE.number : part.type
      if(!args.has(part.value))args.set(part.value,new Set())
      args.get(part.value).add(type)
      if(part.children)visit(part.children)
      for(const option of Object.values(part.options??{}))visit(option.value)
    }
  }
  try{
    visit(parse(message))
  }catch(error){
    throw new Error(where+' invalid ICU: '+error.message)
  }
  return new Map(Array.from(args,([name,types])=>{
    if(types.size>1)types.delete(TYPE.argument)
    return [name,Array.from(types).sort().join(',')]
  }))
}

function compatible(left,right){
  if(left.size!==right.size)return false
  for(const [name,type] of left){
    const other=right.get(name)
    if(type===other)continue
    if([type,other].sort().join(',')===[TYPE.argument,TYPE.number].sort().join(','))continue
    return false
  }
  return true
}

function checkDialogTone(group, keys, file) {
  if (typeof group.title !== 'string') return
  if (typeof group.body !== 'string' && !/dialog$/iu.test(keys.at(-1))) return
  const fields = /^(?:title|body(?:[A-Z].*)?|description|intro|notice|warning)$/u
  const prose = Object.entries(group).filter(
    ([key, value]) => typeof value === 'string' && fields.test(key),
  )
  const statement = /(?:어요|아요|예요|에요|돼요|해요|워요|네요|져요|줘요|지요|게요|래요|봐요)[.!](?:\s|$)/u
  const polite = prose.filter(([, value]) => statement.test(value) || /세요[.!](?:\s|$)/u.test(value))
  for (const [key, value] of prose) {
    if (!/(?:니다|시오|니까)[.!?](?:\s|$)/u.test(value)) continue
    const mismatch = polite.find(([other, text]) => other !== key || statement.test(text))
    if (mismatch) {
      throw new Error(
        location(file, [...keys, key]) + ' mixed Korean speech level in dialog copy with ' + mismatch[0],
      )
    }
  }
}

function checkEnglishProse(ko, en, where, key) {
  const text = en.trim().replace(/\{\w+\}/gu, 'value')
  if (/[{}<>\n]/u.test(text)) return
  if (/^[가-힣\s,.!?]+$/u.test(text) && /[가-힣]{2,}(?:\s+[가-힣]+){2,}/u.test(text)) {
    console.error(where + ' untranslated Korean sentence in English catalog')
    process.exitCode = 1
  }
  if (/(?:title|label|button|placeholder|tooltip)$/iu.test(key)) return
  if (!/[.!?]$/u.test(ko.trim()) || !/[a-z0-9]$/u.test(text)) return
  const followUp = /[a-z]{3,}[.!?] +[A-Z][a-z]+ +.+/u.test(text)
  const sentence =
    /^(?:body|description|notice|warning|message|error)$/iu.test(key) &&
    /^[A-Z][a-z]+(?: +[\w’'-]+){4,}$/u.test(text)
  if (followUp || sentence) {
    console.error(where + ' missing final punctuation in English prose')
    process.exitCode = 1
  }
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

  const key = keys.at(-1)
  if (!isGroup && /(?:emptyState|Aria|Label|Tooltip|Hint|Button|Subtitle|(?:page|dialog)Title)$/u.test(key)) {
    const words = key.replace(/([a-z])([A-Z])/gu, '$1 $2').toLowerCase()
    if (words.includes(' ') && value.trim().toLowerCase() === words) {
      throw new Error(where + ' unfinished UI message')
    }
  }
  if (!isGroup && /placeholder/i.test(keys.at(-1))) {
    const normalized = (text) => text.replace(/[\s_-]/gu, '').toLowerCase()
    const hint = normalized(value)
    if (!hint || hint === 'placeholder' || hint === normalized(keys.at(-1))) {
      throw new Error(where + ' unfinished input hint')
    }
  }
  nodes.set(id, {
    keys,
    isGroup,
    args: isGroup ? null : argumentsOf(value, where),
    text: isGroup ? null : value,
  })
  if (isGroup) {
    if (file === 'messages/ko.json') checkDialogTone(value, keys, file)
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
  for (const [id, { keys, isGroup, args, text }] of ko.nodes) {
    const other = en.nodes.get(id)
    if (!other) {
      console.error(location(en.file, keys) + ' is missing')
      process.exitCode = 1
    } else if (isGroup !== other.isGroup) {
      console.error(location(ko.file, keys) + ' and ' + location(en.file, keys) + ' differ in type')
      process.exitCode = 1
    } else if(args&&!compatible(args,other.args)){
      console.error(location(en.file,keys)+' ICU arguments differ: '+JSON.stringify([...args])+' vs '+JSON.stringify([...other.args]))
      process.exitCode=1
    } else if (args) {
      checkEnglishProse(text, other.text, location(en.file, keys), keys.at(-1))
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
