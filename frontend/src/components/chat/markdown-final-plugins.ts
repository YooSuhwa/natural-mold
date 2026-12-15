import { cjk } from '@streamdown/cjk'
import remarkBreaks from 'remark-breaks'
import remarkGfm from 'remark-gfm'
import type { Options } from 'react-markdown'
import remarkMath from 'remark-math'

export const CHAT_FINAL_REMARK_PLUGINS: NonNullable<Options['remarkPlugins']> = [
  ...cjk.remarkPluginsBefore,
  [remarkGfm, { singleTilde: false }],
  remarkMath,
  remarkBreaks,
]
