'use client'

import { useTranslations } from 'next-intl'
import { useMessageArtifacts } from './assistant-message-artifacts'
import { ChatImage } from './chat-image'

const masked = /(?:\[|%5B)[A-Z_]+_MASKED(?:\]|%5D)/i
const generated =
  /^\/api\/conversations\/([\w-]+)\/files\/image-(\d*)\[(?:RRN|PHONE|CARD|ACCOUNT)_MASKED\](\d*)\.(png|jpe?g|webp)$/i

function LinkedImage({ src, alt }: { src: string; alt: string }) {
  const t = useTranslations('chat.markdown')
  const match = generated.exec(src.replace(/%5b/gi, '[').replace(/%5d/gi, ']'))
  const files = useMessageArtifacts()
  const images = files.filter((file) => file.artifact_kind === 'image')
  const file = images[0]
  if (
    match &&
    images.length === 1 &&
    file.status === 'ready' &&
    file.source_tool_name === 'execute_in_skill' &&
    file.conversation_id === match[1] &&
    file.version_number === 1 &&
    /^[\w-]+$/.test(file.id) &&
    /^[\w-]+$/.test(file.version_id) &&
    /^image-\d{19}\.(png|jpe?g|webp)$/.test(file.display_name) &&
    file.display_name.startsWith('image-' + match[2]) &&
    file.display_name.endsWith(match[3] + '.' + match[4]) &&
    file.preview_url ===
      `/api/conversations/${file.conversation_id}/artifacts/${file.id}/content?version_id=${file.version_id}`
  ) {
    return <ChatImage src={file.preview_url} alt={alt} />
  }
  return <span className="text-muted-foreground">{t('imageLoadFailed')}</span>
}

export function AssistantImage({ src, alt }: { src?: string | Blob; alt?: string }) {
  if (typeof src !== 'string' || !src) return null
  if (masked.test(src)) return <LinkedImage src={src} alt={alt ?? ''} />
  return <ChatImage src={src} alt={alt ?? ''} />
}
