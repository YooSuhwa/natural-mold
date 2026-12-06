export * from '@moldy/room-client/api-client'
// Screen-facing error mapping (plan 13.1) through the one allowed API entry point.
export { isNotFoundError, mapApiErrorToUiState, type ApiErrorUiKind } from './error-ui'
