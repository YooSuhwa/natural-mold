import { createPortal } from 'react-dom'
import type { ColumnDef } from '@tanstack/react-table'
import { render, screen, userEvent } from '../../test-utils'
import { DataTable } from '@/components/ui/data-table'

let lastOnValueChange: ((value: string) => void) | undefined
vi.mock('@/components/ui/select', () => ({
  Select: ({
    children,
    onValueChange,
  }: {
    children: React.ReactNode
    onValueChange?: (value: string) => void
  }) => {
    lastOnValueChange = onValueChange
    return <div>{children}</div>
  },
  SelectTrigger: ({ children }: { children: React.ReactNode }) => (
    <button type="button">{children}</button>
  ),
  SelectValue: ({ placeholder }: { placeholder?: string }) => <span>{placeholder}</span>,
  SelectContent: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  SelectItem: ({ children, value }: { children: React.ReactNode; value: string }) => (
    <button type="button" data-value={value} onClick={() => lastOnValueChange?.(value)}>
      {children}
    </button>
  ),
}))

interface Row {
  id: string
  name: string
}

const columns: ColumnDef<Row>[] = [
  {
    accessorKey: 'name',
    header: '이름',
    cell: ({ row }) => row.original.name,
  },
]

describe('DataTable', () => {
  it('preserves the column label and names each selection in the compact layout', () => {
    render(
      <DataTable
        columns={columns}
        data={[{ id: 'a', name: '테스트' }]}
        compactRows
        enableRowSelection
        getRowLabel={(row) => row.name}
      />,
    )
    expect(screen.getByRole('checkbox', { name: /테스트/ })).toBeInTheDocument()
    expect(
      screen.getByText('테스트').closest('td')?.querySelector('[data-cell-label]'),
    ).toHaveTextContent('이름')
  })
  it('keeps nested controls and portal clicks separate from row activation', async () => {
    const openRow = vi.fn()
    const toggle = vi.fn()
    const user = userEvent.setup()
    render(
      <DataTable<Row>
        columns={[
          ...columns,
          {
            id: 'actions',
            cell: () => (
              <>
                <button type="button" onClick={toggle}>
                  <span>Select item</span>
                </button>
                <span
                  role="button"
                  tabIndex={0}
                  onClick={toggle}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') toggle()
                  }}
                >
                  Change selection
                </span>
                {createPortal(<div>Dialog content</div>, document.body)}
              </>
            ),
          },
        ]}
        data={[{ id: '1', name: 'Example' }]}
        onRowClick={openRow}
      />,
    )

    await user.click(screen.getByText('Select item'))
    expect(toggle).toHaveBeenCalledTimes(1)
    expect(openRow).not.toHaveBeenCalled()
    await user.click(screen.getByText('Change selection'))
    expect(toggle).toHaveBeenCalledTimes(2)
    expect(openRow).not.toHaveBeenCalled()
    await user.click(screen.getByText('Dialog content'))
    expect(openRow).not.toHaveBeenCalled()
    await user.click(screen.getByText('Example'))
    expect(openRow).toHaveBeenCalledExactlyOnceWith({ id: '1', name: 'Example' })
  })

  it('uses Korean default empty text', () => {
    render(<DataTable columns={columns} data={[]} />)

    expect(screen.getByText('항목이 없어요')).toBeInTheDocument()
  })

  it('uses Korean pagination labels', () => {
    render(
      <DataTable
        columns={columns}
        data={[
          { id: '1', name: '첫 번째' },
          { id: '2', name: '두 번째' },
        ]}
        pageSize={1}
      />,
    )

    expect(screen.getByText('1페이지 / 2페이지 · 2개 항목')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /이전/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /다음/ })).toBeInTheDocument()
  })

  it('does not recompute global search results on same-prop rerenders', async () => {
    const data = [
      { id: '1', name: '첫 번째' },
      { id: '2', name: '두 번째' },
    ]
    const filterFn = vi.fn((row: Row, query: string) => row.name.toLowerCase().includes(query))

    const { rerender } = render(
      <DataTable columns={columns} data={data} searchable globalFilterFn={filterFn} />,
    )

    await userEvent.type(screen.getByPlaceholderText('검색...'), '첫')
    const callsAfterSearch = filterFn.mock.calls.length

    rerender(<DataTable columns={columns} data={data} searchable globalFilterFn={filterFn} />)

    expect(filterFn).toHaveBeenCalledTimes(callsAfterSearch)
  })

  it('loading 플리커(쿼리 키 변경으로 data가 잠시 []) 동안 선택을 지우지 않는다', () => {
    const rows = [
      { id: '1', name: '첫 번째' },
      { id: '2', name: '두 번째' },
    ]
    const onStateChange = vi.fn()
    const controlled = {
      columns,
      enableRowSelection: true,
      rowSelectionState: { '1': true },
      onRowSelectionStateChange: onStateChange,
    }
    const { rerender } = render(<DataTable {...controlled} data={rows} />)

    rerender(<DataTable {...controlled} data={[]} loading />)
    expect(onStateChange).not.toHaveBeenCalled()

    rerender(<DataTable {...controlled} data={[rows[1]]} loading={false} />)
    expect(onStateChange).toHaveBeenCalled()
  })

  it('내부 검색으로 가려진 선택 행은 prune되지 않는다', async () => {
    const rows = [
      { id: '1', name: '첫 번째' },
      { id: '2', name: '두 번째' },
    ]
    const onStateChange = vi.fn()
    render(
      <DataTable
        columns={columns}
        data={rows}
        searchable
        enableRowSelection
        rowSelectionState={{ '1': true }}
        onRowSelectionStateChange={onStateChange}
      />,
    )

    await userEvent.type(screen.getByPlaceholderText('검색...'), '두')
    expect(screen.queryByText('첫 번째')).not.toBeInTheDocument()
    expect(onStateChange).not.toHaveBeenCalled()
  })

  it('내부 검색으로 가려진 선택 행도 부모 통지 payload에 유지된다 (R6)', async () => {
    const rows = [
      { id: '1', name: '첫 번째' },
      { id: '2', name: '두 번째' },
    ]
    const onSelectionChange = vi.fn()
    render(
      <DataTable
        columns={columns}
        data={rows}
        searchable
        enableRowSelection
        rowSelectionState={{ '1': true }}
        onRowSelectionStateChange={vi.fn()}
        onRowSelectionChange={onSelectionChange}
      />,
    )
    expect(onSelectionChange).toHaveBeenLastCalledWith([rows[0]])
    const callsBeforeSearch = onSelectionChange.mock.calls.length

    await userEvent.type(screen.getByPlaceholderText('검색...'), '두')

    expect(onSelectionChange).toHaveBeenCalledTimes(callsBeforeSearch)
    expect(onSelectionChange).toHaveBeenLastCalledWith([rows[0]])
  })

  it('id 없는 행도 검색 중 선택이 올바른 행을 통지한다 — 객체 참조 Map id 공간 (R7)', async () => {
    interface Anon {
      name: string
    }
    const rows: Anon[] = [{ name: 'A행' }, { name: 'B행' }, { name: 'C행' }]
    const onSelectionChange = vi.fn()
    const anonColumns: ColumnDef<Anon>[] = [
      { accessorKey: 'name', header: '이름', cell: ({ row }) => row.original.name },
    ]
    render(
      <DataTable
        columns={anonColumns}
        data={rows}
        searchable
        enableRowSelection
        onRowSelectionChange={onSelectionChange}
      />,
    )

    await userEvent.type(screen.getByPlaceholderText('검색...'), 'C행')
    await userEvent.click(screen.getByRole('checkbox', { name: '행 선택' }))

    expect(onSelectionChange).toHaveBeenLastCalledWith([rows[2]])
  })

  it('컬럼 필터로 줄어든 표는 범위 밖 페이지에 좌초하지 않는다', async () => {
    interface TypedRow extends Row {
      type: string
    }
    const typedColumns: ColumnDef<TypedRow>[] = [
      { accessorKey: 'name', header: '이름', cell: ({ row }) => row.original.name },
      { accessorKey: 'type', header: '종류', cell: ({ row }) => row.original.type },
    ]
    const rows: TypedRow[] = [
      { id: '1', name: 'A행', type: 'x' },
      { id: '2', name: 'B행', type: 'x' },
      { id: '3', name: 'C행', type: 'y' },
    ]
    render(
      <DataTable
        columns={typedColumns}
        data={rows}
        pageSize={1}
        filters={[{ columnId: 'type', label: '종류', options: [{ value: 'x', label: 'X만' }] }]}
      />,
    )

    await userEvent.click(screen.getByRole('button', { name: /다음/ }))
    await userEvent.click(screen.getByRole('button', { name: /다음/ }))
    expect(screen.getByText('C행')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'X만' }))

    expect(screen.getByText('B행')).toBeInTheDocument()
    expect(screen.getByText('2페이지 / 2페이지 · 2개 항목')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '전체 종류' }))
    expect(screen.getByText('A행')).toBeInTheDocument()
    expect(screen.getByText('1페이지 / 3페이지 · 3개 항목')).toBeInTheDocument()
  })
})
