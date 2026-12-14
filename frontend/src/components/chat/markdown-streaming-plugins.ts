import { cjk } from '@streamdown/cjk'
import remarkBreaks from 'remark-breaks'
import remarkGfm from 'remark-gfm'

export const CHAT_STREAMING_REMARK_PLUGINS = [...cjk.remarkPluginsBefore, remarkGfm, remarkBreaks]
