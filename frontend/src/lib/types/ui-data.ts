export interface UIDataEventPayload {
  schema_version?: number
  type: string
  message_id?: string | null
  run_id?: string | null
  tool_call_id?: string | null
  props: Record<string, unknown>
}

export interface UIDataItem {
  type: string
  props: Record<string, unknown>
  tool_call_id?: string | null
}
