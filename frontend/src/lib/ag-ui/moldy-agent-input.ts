import type { Message, RunAgentInput } from '@ag-ui/core'
import { composerRefsSchema } from './composer-refs'
import { z } from 'zod'
import { resourceContextReferencesSchema } from '@/lib/chat/context/resource-context'

const attachmentId = z.string().uuid()
export const mainContextSchema = z
  .object({
    main_conversation_id: z.string().uuid(),
    main_generation: z.number().int().nonnegative(),
    context_revision: z.number().int().positive(),
    checkpoint_id: z.string().min(1).max(64).nullable(),
  })
  .strict()
export type MainContext = z.infer<typeof mainContextSchema>

const commandOptions = z
  .object({
    composerRefs: composerRefsSchema.optional(),
    attachmentIds: z.array(attachmentId).optional(),
    resourceContext: z.object({ resources: resourceContextReferencesSchema }).strict().optional(),
    checkpointId: z.string().min(1).optional(),
    expectedHead: z.string().min(1).optional(),
    operation: z.enum(['edit', 'regenerate', 'retry']).optional(),
    retryInputId: z.string().uuid().optional(),
    strategy: z.enum(['enqueue', 'interrupt']).optional(),
    workflowRevision: z.number().int().positive().optional(),
  })
  .strict()

export type MoldyRunOptions = z.input<typeof commandOptions>

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

export function initialChatRunId(conversationId: string, forwardedProps: unknown) {
  const config = record(record(forwardedProps).runConfig)
  if (config.initialSkillBuilderRequest === true) return `skill-builder-initial:${conversationId}`
  if (config.initialAgentBuilderRequest === true) return `agent-builder-initial:${conversationId}`
  if (config.initialAssistantRequest === true) return `assistant-initial:${conversationId}`
  return undefined
}

function normalizeDelta(message: Message, options: MoldyRunOptions): Message {
  if (message.role !== 'user') throw new Error('A new chat command requires a user message.')
  if (typeof message.content === 'string') {
    return { role: 'user', id: message.id, content: message.content }
  }
  const fileIds = new Set<string>()
  const content = message.content.map((part) => {
    if (part.type === 'text') return { type: 'text' as const, text: part.text }
    const { source } = part
    if (source.type !== 'file' || (source.provider !== undefined && source.provider !== 'moldy')) {
      throw new Error('The attachment has not been uploaded to this conversation.')
    }
    const id = attachmentId.parse(source.value)
    fileIds.add(id)
    return {
      type: part.type,
      source: {
        type: 'file' as const,
        value: id,
        provider: 'moldy',
        ...(source.mimeType && { mimeType: source.mimeType }),
      },
    }
  })
  if (fileIds.size > 0) {
    if (
      options.attachmentIds &&
      (new Set(options.attachmentIds).size !== fileIds.size ||
        options.attachmentIds.some((id) => !fileIds.has(id)))
    ) {
      throw new Error('The submitted attachment references do not match.')
    }
    options.attachmentIds = [...fileIds]
  }
  return { role: 'user', id: message.id, content }
}

export function moldyCommandInput(
  input: RunAgentInput,
  conversationId: string,
  workflowRevision?: number,
  webCommandId?: string,
  main?: MainContext,
  accessRevision?: string,
): RunAgentInput {
  if (input.threadId !== conversationId) throw new Error('Chat thread changed during submission.')
  const command: RunAgentInput = {
    threadId: conversationId,
    runId: input.runId,
    protocolVersion: '1.0',
    messages: [],
    state: {},
    tools: [],
    context: [],
    forwardedProps: {},
  }
  if (input.resume?.length) return { ...command, resume: input.resume }

  const props = record(input.forwardedProps)
  const config = record(props.runConfig)
  const options = commandOptions.parse(config.moldy ?? props.moldy ?? {})
  if (options.operation === undefined && workflowRevision !== undefined)
    options.workflowRevision = workflowRevision
  if (config.resource_context !== undefined) {
    const resources = resourceContextReferencesSchema.parse(config.resource_context)
    options.resourceContext = { resources }
  }

  if (options.operation !== 'regenerate' && options.operation !== 'retry') {
    const delta = input.messages.at(-1)
    if (!delta) throw new Error('A new chat command requires a message.')
    const message = normalizeDelta(delta, options)
    if (
      (!options.operation && webCommandId === input.runId) ||
      initialChatRunId(conversationId, input.forwardedProps) === input.runId
    ) {
      message.id = input.runId
    }
    if (config.moldy_refs !== undefined)
      options.composerRefs = composerRefsSchema.parse(config.moldy_refs)
    command.messages = [message]
  }
  if (options.composerRefs) {
    const { bindings, segments } = options.composerRefs
    const count = options.resourceContext?.resources.length ?? 0
    const content = command.messages[0]?.content
    const text =
      typeof content === 'string'
        ? content
        : Array.isArray(content)
          ? content.flatMap((part) => (part.type === 'text' ? [part.text] : [])).join('\n')
          : ''
    if (
      !main ||
      options.operation ||
      bindings.length + count > 8 ||
      segments.some((s) => 'resourceIndex' in s && s.resourceIndex >= count) ||
      text !== segments.map((s) => ('text' in s ? s.text : s.display)).join('')
    )
      throw new Error('Invalid composer selections')
  }
  if (accessRevision !== undefined && !main)
    throw new Error('Access requires the active main conversation.')
  if (main !== undefined)
    command.forwardedProps = {
      moldy: {
        ...options,
        main: mainContextSchema.parse(main),
        ...(accessRevision !== undefined && {
          accessRevision: z
            .string()
            .regex(/^[0-9a-f]{64}$/)
            .parse(accessRevision),
        }),
      },
    }
  else if (Object.keys(options).length) command.forwardedProps = { moldy: options }
  return command
}
