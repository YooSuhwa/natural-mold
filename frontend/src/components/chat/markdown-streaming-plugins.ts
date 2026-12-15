import { cjk } from '@streamdown/cjk'
import remarkBreaks from 'remark-breaks'
import remarkGfm from 'remark-gfm'
import type { Options } from 'react-markdown'

export const CHAT_STREAMING_REMARK_PLUGINS: NonNullable<Options['remarkPlugins']> = [
  ...cjk.remarkPluginsBefore,
  [remarkGfm, { singleTilde: false }],
  remarkBreaks,
]
