import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

import {
  EditFileToolUI,
  isFilesystemPermissionDenied,
  isWriteFileUnavailable,
  shouldFileToolDefaultExpand,
} from '../code-tool-ui'

vi.mock('next-intl', () => ({
  useTranslations: () => (key: string) =>
    key === 'permissionDenied' ? 'Localized permission denial' : key,
}))

type EditToolRenderer = (props: {
  readonly args: {
    readonly file_path?: string
    readonly path?: string
    readonly old_string?: string
    readonly new_string?: string
  }
  readonly result: unknown
  readonly status: { readonly type: string }
}) => ReactNode

const renderEditTool = EditFileToolUI as unknown as EditToolRenderer

describe('code tool UI expansion policy', () => {
  it('keeps read_file results collapsed by default', () => {
    expect(
      shouldFileToolDefaultExpand({
        operation: 'read' as const,
        status: 'success',
        hasPreview: true,
      }),
    ).toBe(false)
  })

  it('expands a read_file error when it has a safe user-facing preview', () => {
    expect(
      shouldFileToolDefaultExpand({
        operation: 'read' as const,
        status: 'error',
        hasPreview: true,
      }),
    ).toBe(true)
  })

  it('keeps write/edit previews expanded by default', () => {
    expect(
      shouldFileToolDefaultExpand({
        operation: 'write' as const,
        status: 'success',
        hasPreview: true,
      }),
    ).toBe(true)
    expect(
      shouldFileToolDefaultExpand({
        operation: 'edit' as const,
        status: 'success',
        hasPreview: true,
      }),
    ).toBe(true)
  })

  it('recognizes only the exact runtime filesystem permission denial contract', () => {
    expect(isFilesystemPermissionDenied('Error: filesystem permission denied')).toBe(true)
    expect(isFilesystemPermissionDenied('Error: filesystem permission denied for /runtime/x')).toBe(
      false,
    )
    expect(isFilesystemPermissionDenied('Previous error: filesystem permission denied')).toBe(false)
    expect(isFilesystemPermissionDenied('error: filesystem permission denied')).toBe(false)
    expect(isFilesystemPermissionDenied('wrote /conversations/thread/report.md')).toBe(false)
  })

  it('renders a localized denied edit state without rendering the proposed diff or raw error', () => {
    const proposedOldContent = 'before the denied edit'
    const proposedNewContent = 'after the denied edit'
    const rawDeniedResult = 'Error: filesystem permission denied'

    render(
      renderEditTool({
        args: {
          file_path: '/conversations/thread-1/blocked.md',
          old_string: proposedOldContent,
          new_string: proposedNewContent,
        },
        result: rawDeniedResult,
        status: { type: 'complete' },
      }),
    )

    expect(screen.getByTestId('filesystem-edit-denied')).toHaveTextContent(
      'Localized permission denial',
    )
    expect(screen.queryByText(proposedOldContent)).not.toBeInTheDocument()
    expect(screen.queryByText(proposedNewContent)).not.toBeInTheDocument()
    expect(screen.queryByText(rawDeniedResult)).not.toBeInTheDocument()
  })

  it('recognizes only bounded write-file unavailability results', () => {
    expect(isWriteFileUnavailable('Error: write_file is not a valid tool')).toBe(true)
    expect(isWriteFileUnavailable('Error: read_file is not a valid tool')).toBe(false)
    expect(isWriteFileUnavailable('wrote /conversations/thread/report.md')).toBe(false)
  })
})

it('keeps working drafts closed while ordinary files and failures stay reviewable', () => {
  const args = {
    operation: 'write' as const,
    filePath: '/conversations/123/.moldy-work/analysis.json',
    status: 'success' as const,
    hasPreview: true,
  }
  expect(shouldFileToolDefaultExpand(args)).toBe(false)
  expect(shouldFileToolDefaultExpand({ ...args, status: 'error' })).toBe(true)
  expect(shouldFileToolDefaultExpand({ ...args, filePath: '/report.json' })).toBe(true)
})
