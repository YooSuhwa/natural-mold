import { useTranslations } from 'next-intl'

function supportUrl() {
  const raw = process.env.NEXT_PUBLIC_MOLDY_SUPPORT_URL?.trim()
  if (!raw) return null

  try {
    const url = new URL(raw)
    if (url.protocol === 'mailto:') return url.pathname ? url.href : null
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return null
    return url.href
  } catch {
    return null
  }
}

export function AiAnswerNotice() {
  const t = useTranslations('chat.page')
  const href = supportUrl()

  return (
    <p className="shrink-0 px-4 py-2 text-center text-xs text-muted-foreground break-keep">
      {t('aiAnswerNotice')}
      {href && (
        <>
          {' '}
          <a
            className="whitespace-nowrap underline underline-offset-2 hover:text-foreground"
            href={href}
            target="_blank"
            rel="noopener noreferrer"
          >
            {t('aiAnswerSupport')}
          </a>
        </>
      )}
    </p>
  )
}
