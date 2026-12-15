import { useDocumentImages } from '@/lib/hooks/use-document-images'
import { memo, useMemo, useState } from 'react'
import { parseMarkdownIntoBlocks } from 'streamdown'
import { Button } from '@/components/ui/button'
import { useTranslations } from 'next-intl'
import { MarkdownContent } from '@/components/chat/markdown-content'
import type { ArtifactPreviewProvider, ArtifactPreviewProps } from '../preview-registry'

export function MarkdownPreview({
  artifact,
  textContent,
  isLoadingText,
  largeText,
}: ArtifactPreviewProps) {
  const t = useTranslations('chat.rightRail.artifacts')
  const { images, loading, failed } = useDocumentImages(
    artifact,
    !!textContent?.text.includes('!['),
  )
  if (failed) return <p role="alert">{t('fullFailed')}</p>
  if (isLoadingText || loading)
    return <div className="text-sm text-muted-foreground">{t('loading')}</div>
  const text = textContent?.text ?? ''
  if (!largeText || text.length <= 24_000)
    return <MarkdownContent documentImages={images} content={text} />
  return (
    <PagedMarkdown images={images} key={textContent?.truncated ? 'prefix' : 'full'} text={text} />
  )
}

function markdownPages(text: string) {
  const normalized = text.replace(/\r\n?/g, '\n')
  if (/^ {0,3}\[[^\]\n]+\]:/m.test(normalized)) return [normalized]
  const blocks = parseMarkdownIntoBlocks(normalized)
  if (blocks.join('').trimEnd() !== normalized.trimEnd()) return [normalized]
  const pages: string[] = []
  let page = ''
  for (const block of blocks) {
    if (page && page.length + block.length > 24_000) {
      pages.push(page)
      page = ''
    }
    page += block
  }
  if (page || !pages.length) pages.push(page)
  return pages
}

const PagedMarkdown = memo(function PagedMarkdown({
  text,
  images,
}: {
  text: string
  images: ReadonlyMap<string, string>
}) {
  const t = useTranslations('chat.rightRail.artifacts')
  const pages = useMemo(() => markdownPages(text), [text])
  const [index, setIndex] = useState(0)
  const page = Math.min(index, pages.length - 1)
  return (
    <div className="min-w-0 space-y-3">
      {pages.length > 1 && (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            variant="ghost"
            disabled={page === 0}
            onClick={() => setIndex(page - 1)}
          >
            {t('prevPart')}
          </Button>
          <select
            aria-label={t('selectPart')}
            className="rounded-md border border-border bg-background p-1.5 text-sm"
            value={page}
            onChange={(e) => setIndex(Number(e.target.value))}
          >
            {pages.map((_, i) => (
              <option key={i} value={i}>
                {t('partNumber', { current: i + 1, total: pages.length })}
              </option>
            ))}
          </select>
          <Button
            size="sm"
            variant="ghost"
            disabled={page + 1 === pages.length}
            onClick={() => setIndex(page + 1)}
          >
            {t('nextPart')}
          </Button>
        </div>
      )}
      <div key={page} className="max-h-96 overflow-auto wrap-anywhere sm:max-h-128">
        <MarkdownContent documentImages={images} content={pages[page] ?? ''} />
      </div>
    </div>
  )
})

export const MarkdownPreviewProvider: ArtifactPreviewProvider = {
  id: 'markdown',
  priority: 80,
  requiresText: true,
  kinds: ['markdown'],
  extensions: ['md', 'markdown'],
  mimeTypes: ['text/markdown'],
  match: (artifact) => artifact.artifact_kind === 'markdown',
  render: (props) => <MarkdownPreview {...props} />,
}
