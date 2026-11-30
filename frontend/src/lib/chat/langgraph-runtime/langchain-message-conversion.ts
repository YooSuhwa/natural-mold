'use client'

import { convertLangChainBaseMessage } from '@assistant-ui/react-langchain'
import type { useExternalMessageConverter } from '@assistant-ui/react'
import type { BaseMessage } from '@langchain/core/messages'
import type { TokenUsageBreakdown } from '@/lib/types'
import type { UIDataItem } from '@/lib/types/ui-data'
import { MOLDY_UI_DATA_PART_NAME } from '@/lib/chat/data-ui-registry'
import { compactionFromMessage, type CompactionMarker } from './compaction-events'
import {
  TERMINAL_NOTICE_BOUNDARY_METADATA_KEY,
  terminalNoticeFromMessage,
  type TerminalNoticeStatus,
} from './terminal-notice'
import { isRecord, usageFromMessage } from './usage-normalization'

type ConvertedMessage = useExternalMessageConverter.Message
type ConvertedMessageResult = ReturnType<typeof convertLangChainBaseMessage>
type ConverterMetadata = Parameters<typeof convertLangChainBaseMessage>[1]

type MetadataCarrier = ConvertedMessage & {
  readonly metadata?: unknown
  readonly role?: string
}

function attachUsageMetadata(
  converted: ConvertedMessage,
  usage: TokenUsageBreakdown | null,
): ConvertedMessage {
  if (!usage) return converted

  const carrier = converted as MetadataCarrier
  if (carrier.role === 'tool') return converted

  const metadata = isRecord(carrier.metadata) ? carrier.metadata : {}
  const custom = isRecord(metadata.custom) ? metadata.custom : {}
  return {
    ...converted,
    metadata: {
      ...metadata,
      custom: {
        ...custom,
        usage,
      },
    },
  } as ConvertedMessage
}

function attachCompactionMetadata(
  converted: ConvertedMessage,
  compaction: CompactionMarker | null,
): ConvertedMessage {
  if (!compaction) return converted

  const carrier = converted as MetadataCarrier
  if (carrier.role === 'tool') return converted

  const metadata = isRecord(carrier.metadata) ? carrier.metadata : {}
  const custom = isRecord(metadata.custom) ? metadata.custom : {}
  return {
    ...converted,
    metadata: {
      ...metadata,
      custom: {
        ...custom,
        compaction,
      },
    },
  } as ConvertedMessage
}

function attachTerminalNoticeMetadata(
  converted: ConvertedMessage,
  notice: TerminalNoticeStatus | null,
): ConvertedMessage {
  if (!notice) return converted

  const carrier = converted as MetadataCarrier
  if (carrier.role === 'tool') return converted

  const metadata = isRecord(carrier.metadata) ? carrier.metadata : {}
  const custom = isRecord(metadata.custom) ? metadata.custom : {}
  return {
    ...converted,
    metadata: {
      ...metadata,
      custom: {
        ...custom,
        terminalNotice: notice,
      },
    },
  } as ConvertedMessage
}

function attachTerminalNoticeBoundary(
  converted: ConvertedMessage,
  message: BaseMessage,
): ConvertedMessage {
  const additionalKwargs = isRecord(message.additional_kwargs) ? message.additional_kwargs : {}
  const metadata = isRecord(additionalKwargs.metadata) ? additionalKwargs.metadata : {}
  if (metadata[TERMINAL_NOTICE_BOUNDARY_METADATA_KEY] !== true) return converted
  if (converted.role === 'tool') return converted
  return {
    ...converted,
    convertConfig: {
      ...converted.convertConfig,
      joinStrategy: 'none',
    },
  } as ConvertedMessage
}

function attachUIDataParts(
  converted: ConvertedMessage,
  uiData: readonly UIDataItem[] | null,
): ConvertedMessage {
  if (!uiData || uiData.length === 0) return converted

  const carrier = converted as MetadataCarrier
  if (carrier.role !== 'assistant') return converted

  const content = (converted as { content?: unknown }).content
  if (!Array.isArray(content)) return converted

  // Path A producer: inject one ``moldy_ui`` data part per item carrying
  // ``{type, props}``. The registered ``makeAssistantDataUI`` dispatcher
  // (data-ui.tsx) renders it via the allowlist registry + Zod fail-safe.
  const dataParts = uiData.map((item) => ({
    type: 'data' as const,
    name: MOLDY_UI_DATA_PART_NAME,
    data: { type: item.type, props: item.props },
  }))
  return { ...converted, content: [...content, ...dataParts] } as ConvertedMessage
}

export function convertMoldyLangChainMessage(
  message: BaseMessage,
  metadata: ConverterMetadata,
): ConvertedMessageResult {
  const usage = usageFromMessage(message)
  const compaction = compactionFromMessage(message)
  const terminalNotice = terminalNoticeFromMessage(message)
  const uiData = (message as BaseMessage & { uiData?: UIDataItem[] | null }).uiData ?? null
  const converted = convertLangChainBaseMessage(message, metadata)
  const response = isRecord(message.response_metadata) ? message.response_metadata : {}
  if (
    converted.role === 'user' &&
    (converted.metadata?.custom?.isInboxInput !== undefined ||
      isRecord(response.moldy_steer_position) ||
      response.moldy_inbox_input === true)
  ) {
    return {
      ...converted,
      metadata: {
        ...converted.metadata,
        custom: {
          ...converted.metadata?.custom,
          ...(isRecord(response.moldy_steer_position) && { isSteer: true }),
          isInboxInput: response.moldy_inbox_input === true,
        },
      },
    }
  }
  return attachTerminalNoticeBoundary(
    attachUIDataParts(
      attachTerminalNoticeMetadata(
        attachCompactionMetadata(attachUsageMetadata(converted, usage), compaction),
        terminalNotice,
      ),
      uiData,
    ),
    message,
  )
}
