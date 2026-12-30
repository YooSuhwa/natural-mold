import {
  BookOpenIcon,
  BrainIcon,
  CalendarIcon,
  CalendarOffIcon,
  ClockIcon,
  FilePenIcon,
  FilePlusIcon,
  FileTextIcon,
  FolderIcon,
  GlobeIcon,
  ListChecksIcon,
  MailIcon,
  MessageCircleIcon,
  MessageSquareIcon,
  SearchIcon,
  ShieldCheckIcon,
  UsersIcon,
  WrenchIcon,
  type LucideIcon,
} from 'lucide-react'

const EXACT_TOOL_ICONS: Readonly<Record<string, LucideIcon>> = {
  current_datetime: ClockIcon,
  resolve_relative_date: ClockIcon,
  web_search: SearchIcon,
  research_search: SearchIcon,
  tavily_search: SearchIcon,
  google_search: SearchIcon,
  google_news_search: SearchIcon,
  web_scraper: GlobeIcon,
  http_request: GlobeIcon,
  read_file: FileTextIcon,
  write_file: FilePlusIcon,
  edit_file: FilePenIcon,
  ls: FolderIcon,
  write_todos: ListChecksIcon,
  execute_in_skill: BookOpenIcon,
  task: UsersIcon,
  ask_user: MessageCircleIcon,
  ask_clarifying_question: MessageCircleIcon,
  request_approval: ShieldCheckIcon,
  gmail_send: MailIcon,
  google_calendar_event: CalendarIcon,
  stop_this_schedule: CalendarOffIcon,
  google_chat_webhook: MessageSquareIcon,
  propose_memory: BrainIcon,
  save_user_memory: BrainIcon,
  save_agent_memory: BrainIcon,
}

const PREFIX_TOOL_ICONS: ReadonlyArray<readonly [string, LucideIcon]> = [
  ['naver_', SearchIcon],
  ['google_', SearchIcon],
]

export function builtinToolIcon(toolName: string): LucideIcon | null {
  if (!toolName) return null
  const exact = EXACT_TOOL_ICONS[toolName]
  if (exact) return exact
  for (const [prefix, icon] of PREFIX_TOOL_ICONS) {
    if (toolName.startsWith(prefix)) return icon
  }
  return null
}

export function toolIcon(toolName: string): LucideIcon {
  return builtinToolIcon(toolName) ?? WrenchIcon
}
