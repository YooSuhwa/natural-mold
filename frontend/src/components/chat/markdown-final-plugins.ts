import { cjk } from '@streamdown/cjk'
import remarkBreaks from 'remark-breaks'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'

export const CHAT_FINAL_REMARK_PLUGINS = [
  ...cjk.remarkPluginsBefore,
  remarkGfm,
  remarkMath,
  remarkBreaks,
]
