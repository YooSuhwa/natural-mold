'use client'

import { useMemo } from 'react'
import Markdown, { defaultUrlTransform } from 'react-markdown'
import rehypeKatex from 'rehype-katex'

import { CHAT_FINAL_REMARK_PLUGINS } from '@/components/chat/markdown-final-plugins'
import { buildMarkdownComponents } from '@/components/chat/markdown-components'
import { cn } from '@/lib/utils'

import 'katex/dist/katex.min.css'
import './markdown-styles.css'

const REHYPE_PLUGINS = [rehypeKatex]

function urlTransform(url: string): string {
  const cleaned = url.replace(/^(sandbox|file):/, '')
  return defaultUrlTransform(cleaned)
}

interface MarkdownContentProps {
  content: string
  className?: string
  isStreaming?: boolean
  documentImages?: ReadonlyMap<string, string>
}

export function MarkdownContent({
  content,
  className,
  documentImages,
  isStreaming = false,
}: MarkdownContentProps) {
  const components = useMemo(() => buildMarkdownComponents({ isStreaming }), [isStreaming])
  return (
    <div className={cn('prose-chat', className)}>
      <Markdown
        components={components}
        urlTransform={(url, key) =>
          documentImages && key === 'src'
            ? (documentImages.get(url.replace(/^\.\//, '')) ?? '')
            : urlTransform(url)
        }
        remarkPlugins={CHAT_FINAL_REMARK_PLUGINS}
        rehypePlugins={REHYPE_PLUGINS}
      >
        {content}
      </Markdown>
    </div>
  )
}
