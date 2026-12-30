import { redactSensitiveText } from '@/lib/chat/sensitive-display'
import type { ToolDeclaration } from '@/lib/types/skill'

type Catalog = (key: string) => string

const fields = {
  moldy_propose_work: [],
  moldy_save_private_draft: [],
  moldy_platform_read: [],
  moldy_visualize: [],
  send_to_conversation: [],
  gmail_send: ['to', 'subject'],
  confirm_private_arguments: ['destination', 'arguments'],
  confirm_gmail_recipient: ['subject', 'body', 'to'],
  confirm_contact_search: ['destination', 'query'],
  send_email: ['to', 'subject'],
  edit_file: ['file_path', 'path'],
  write_file: ['file_path', 'path'],
  google_calendar_event: ['title', 'start_time', 'end_time'],
  google_chat_message: [],
  http_request: ['method'],
  current_datetime: [],
  resolve_relative_date: [],
  research_search: ['query'],
  stop_this_schedule: ['reason'],
  web_scraper: [],
  read_file: [],
  grep: [],
  search_memory: [],
  tavily_search: ['query'],
  web_search: ['query'],
  compose_studio_draft: [],
  studioReview: [],
  studioPublish: [],
  read_studio_reference: ['path'],
  inspect_saved_document: ['filename'],
  export_saved_pdf: ['filename'],
  revise_saved_document: ['filename'],
  execute_in_skill: [],
  test_skill_draft: [],
  finalize_skill: [],
  document: [],
  spreadsheet: [],
  presentation: [],
  patentDocument: [],
  hangulReport: [],
  documentPhoto: [],
  diagramExport: [],
  naver_search_blog: ['query'],
  naver_search_news: ['query'],
  naver_search_image: ['query'],
  naver_search_shop: ['query'],
  naver_search_local: ['query'],
  google_search_web: ['query'],
  google_search_news: ['query'],
  google_search_image: ['query'],
} as const

type Action = keyof typeof fields

export function privateReview(name?: string) {
  return (
    name === 'confirm_private_arguments' ||
    name === 'confirm_gmail_recipient' ||
    name === 'confirm_contact_search'
  )
}

function actionKey(name?: string): Action | 'unknown' {
  if (name === 'builtin:current_datetime') return 'current_datetime'
  if (name === 'docx-document' || name === 'markdown-document' || name === 'verified-document')
    return 'document'
  return name && Object.hasOwn(fields, name) ? (name as Action) : 'unknown'
}

export function permissionToolName(name: string, t: Catalog): string {
  return actionKey(name) === 'unknown' ? name : describeTool(name, t).display_name
}

export function describeTool(name: string | undefined, t: Catalog) {
  const key = actionKey(name)
  return { display_name: t(`builtins.${key}.name`), description: t(`builtins.${key}.description`) }
}

export function describeDeclaration(entry: string | ToolDeclaration, t: Catalog) {
  const tool: ToolDeclaration =
    typeof entry === 'string' ? { key: entry, definition_key: entry } : entry
  const type = tool.mcp?.tool ?? tool.definition_key ?? tool.key
  const label = permissionToolName(type, t)
  const byType = type === tool.key
  const described =
    byType && actionKey(type) !== 'unknown' ? describeTool(type, t).description : null
  return { name: byType ? label : `${tool.key} (${label})`, reason: tool.reason || described }
}

export function toolResultTitle(payload: { toolName: string; args?: unknown }, t: Catalog) {
  const args =
    payload.args && typeof payload.args === 'object' && !Array.isArray(payload.args)
      ? (payload.args as Record<string, unknown>)
      : undefined
  return displayAction(payload.toolName, args, t).display_name
}

export function studioPhase(slug: string | null | undefined, command: unknown) {
  if (
    !slug ||
    !['xlsx-studio', 'hwpx-studio', 'pptx-studio'].includes(slug) ||
    typeof command !== 'string'
  )
    return null
  const draft = /^python scripts\/prepare\.py --input draft-[g-v]{32}(-[g-v]{64})?$/.exec(command)
  return draft ? (draft[1] ? 'studioPublish' : 'studioReview') : null
}

export function approvalAction(
  name: string | undefined,
  args: Record<string, unknown> | undefined,
  t: Catalog,
  registered?: boolean,
  registeredName?: string,
) {
  const label = displayAction(name, args, t)
  if (
    registered !== true ||
    !name ||
    !/^[A-Za-z][A-Za-z0-9_-]{0,63}$/.test(name) ||
    name === 'call_tool' ||
    name === 'tool_search'
  )
    return label
  return {
    ...label,
    display_name: registeredName || name,
    description: actionKey(name) === 'unknown' ? t('registeredReview') : label.description,
  }
}

export function displayAction(
  name: string | undefined,
  args: Record<string, unknown> | undefined,
  t: Catalog,
) {
  const skill = args?.skill_directory ?? args?.skill ?? args?.skill_name
  if (name === 'execute_in_skill' && typeof skill === 'string') {
    const slug = skill.split('/').filter(Boolean).at(-1)
    const phase = studioPhase(slug, args?.command)
    if (slug && phase) {
      const label = describeTool(phase, t)
      return {
        ...label,
        display_name: slug.split('-')[0].toUpperCase() + ' · ' + label.display_name,
      }
    }
    switch (slug) {
      case 'diagram-design':
        if (
          typeof args?.command === 'string' &&
          /^python scripts\/export_png\.py draft-[g-v]{32} "\$OUTPUTS_DIR\/[\uac00-\ud7a3A-Za-z0-9][\uac00-\ud7a3A-Za-z0-9 _()-]{0,79}\.png" 2$/.test(
            args.command,
          )
        )
          return describeTool('diagramExport', t)
        break
      case 'verified-document':
      case 'markdown-document':
      case 'docx-document':
        return describeTool('document', t)
      case 'hwpx-studio':
        return describeTool('hangulReport', t)
      case 'image-generation':
        return describeTool('documentPhoto', t)
      case 'xlsx-studio':
      case 'xlsx-spreadsheet':
        return describeTool('spreadsheet', t)
      case 'pptx-studio':
      case 'pptx-presentation':
        return describeTool('presentation', t)
      case 'patent-hwpx-generator':
        return describeTool('patentDocument', t)
    }
  }
  return describeTool(name, t)
}

export function publicArguments(
  name: string | undefined,
  args: Record<string, unknown> | undefined,
  t: Catalog,
) {
  const key = actionKey(name)
  if (!args || key === 'unknown') return []
  const shown = fields[key].flatMap((field) => {
    const value = Object.hasOwn(args, field) ? args[field] : undefined
    if (typeof value !== 'string' || !value.trim()) return []
    const file = field === 'file_path' || field === 'path'
    const offset = file ? Math.max(value.lastIndexOf('/'), value.lastIndexOf('\\')) + 1 : 0
    const text = redactSensitiveText(value.slice(offset))
    if (!text || text.includes('<redacted>')) return []
    return [
      {
        field,
        label: t(`fields.${file || field === 'filename' ? 'file_path' : field}`),
        value: text,
        editable: privateReview(name)
          ? field === 'query' || field === 'to'
          : file || field === 'subject' || field === 'query' || field === 'title' || field === 'to',
      },
    ]
  })
  if (key !== 'revise_saved_document') return shown
  const changes = []
  if (Array.isArray(args.updates)) {
    for (const [i, entry] of args.updates.slice(0, 20).entries()) {
      if (typeof entry?.before !== 'string' || typeof entry.after !== 'string') continue
      const total =
        entry.index === 0 &&
        typeof args.filename === 'string' &&
        args.filename.endsWith('.xlsx') &&
        ['on', 'off'].includes(entry.after)
      const value = total
        ? t(entry.after === 'on' ? 'fields.totalOn' : 'fields.totalOff')
        : redactSensitiveText(entry.before + ' → ' + entry.after)
      changes.push({ field: 'update-' + i, label: t('fields.change'), value, editable: false })
    }
  }
  const sort = args.sort as Record<string, unknown> | undefined
  if (
    sort &&
    typeof sort.column === 'string' &&
    typeof sort.page === 'number' &&
    (sort.order === 'ascending' || sort.order === 'descending')
  ) {
    const page = t('fields.page') + ' ' + sort.page
    const value = [page, redactSensitiveText(sort.column), t('fields.' + sort.order)].join(' · ')
    changes.push({ field: 'order', label: t('fields.order'), value, editable: false })
  }
  return [...shown, ...changes]
}

export type ReviewField = ReturnType<typeof publicArguments>[number]

export function validField(field: ReviewField, value: string) {
  if (!value.trim() || /[\x00-\x1f]/.test(value) || value.includes('<redacted>')) return false
  if (field.field === 'to') return /^[^\s@,]+@[^\s@,]+\.[^\s@,]+$/.test(value)
  if (field.field === 'file_path' || field.field === 'path')
    return !/[\\/]/.test(value) && value !== '.' && value !== '..'
  return true
}

export function editedArguments(
  original: Record<string, unknown>,
  fields: ReviewField[],
  changes: Record<string, string>,
) {
  const result = { ...original }
  let changed = false
  for (const field of fields) {
    const updated = changes[field.field]
    if (!field.editable || updated === undefined || field.value === updated) continue
    if (!validField(field, updated)) return null
    const old = original[field.field]
    if (typeof old !== 'string' || !old.endsWith(field.value)) return null
    result[field.field] = old.slice(0, old.length - field.value.length) + updated
    changed = true
  }
  return changed ? result : null
}

export function toolCategory(value: string, t: Catalog) {
  switch (value) {
    case 'all':
    case 'general':
    case 'search':
    case 'productivity':
    case 'communication':
    case 'automation':
    case 'http':
    case 'calendar':
    case 'email':
    case 'messaging':
      return t(`categories.${value}`)
    default:
      return t('categories.other')
  }
}
