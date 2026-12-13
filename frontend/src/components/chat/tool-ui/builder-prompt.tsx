import buildStyle from '@/components/chat/builder.module.css'
import { useTranslations } from 'next-intl'

// Keep the stored prompt and the parser's section names intact.
const headings = new Set([
  'Role',
  'Language Rule',
  'Responsibilities',
  'Tool Guidelines',
  'Workflow',
  'Error Handling',
  'Constraints',
  'Out of Scope',
  'Middleware',
])

export function BuilderPrompt({ text }: { text: string }) {
  const t = useTranslations('chat.builderApproval.headings')
  const display = text.replace(/^## (.+)$/gm, (line, heading: string) =>
    headings.has(heading) ? '## ' + t(heading.replaceAll(' ', '')) : line,
  )
  return <pre className={`${buildStyle.pre} whitespace-pre-wrap break-words`}>{display}</pre>
}
