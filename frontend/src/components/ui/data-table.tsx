'use client'

import { useDeferredValue, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import {
  type ColumnDef,
  type ColumnFiltersState,
  type RowSelectionState,
  type SortingState,
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  useReactTable,
} from '@tanstack/react-table'
import { ArrowUpDown, ChevronLeft, ChevronRight } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Skeleton } from '@/components/ui/skeleton'
import { SearchInput } from '@/components/shared/search-input'
import { EmptyState } from '@/components/shared/empty-state'
import { reportClientWarning } from '@/lib/logging/client-logger'

export interface FilterDef {
  columnId: string
  label: string
  options: Array<{ value: string; label: string }>
}

export interface DataTableProps<T> {
  columns: ColumnDef<T, unknown>[]
  data: T[]
  searchable?: boolean
  searchPlaceholder?: string
  globalFilterFn?: (row: T, query: string) => boolean
  filters?: FilterDef[]
  onRowClick?: (row: T) => void
  pageSize?: number
  initialPage?: number
  loading?: boolean
  emptyTitle?: string
  emptyDescription?: string
  emptyAction?: ReactNode
  compactRows?: boolean
  getRowLabel?: (row: T) => string
  enableRowSelection?: boolean
  onRowSelectionChange?: (rows: T[]) => void
  rowSelectionState?: RowSelectionState
  onRowSelectionStateChange?: (
    updater: RowSelectionState | ((previous: RowSelectionState) => RowSelectionState),
  ) => void
  getRowId?: (row: T, index: number) => string
  toolbar?: ReactNode
}

export function DataTable<T>({
  columns,
  data,
  searchable = false,
  searchPlaceholder,
  globalFilterFn,
  filters,
  onRowClick,
  pageSize = 10,
  initialPage = 0,
  loading = false,
  emptyTitle,
  emptyDescription,
  emptyAction,
  compactRows = false,
  getRowLabel,
  enableRowSelection = false,
  onRowSelectionChange,
  rowSelectionState,
  onRowSelectionStateChange,
  getRowId,
  toolbar,
}: DataTableProps<T>) {
  const t = useTranslations('common.dataTable')
  const resolvedEmptyTitle = emptyTitle ?? t('emptyDefault')
  const [sorting, setSorting] = useState<SortingState>([])
  const [columnFilters, setColumnFilters] = useState<ColumnFiltersState>([])
  const [search, setSearch] = useState('')
  const [internalRowSelection, setInternalRowSelection] = useState<RowSelectionState>({})
  const rowSelection = rowSelectionState ?? internalRowSelection
  const setRowSelection = onRowSelectionStateChange ?? setInternalRowSelection
  const deferredSearch = useDeferredValue(search)
  const normalizedSearch = useMemo(() => deferredSearch.trim().toLowerCase(), [deferredSearch])

  const filtered = useMemo(() => {
    if (!normalizedSearch) return data

    return data.filter((row) => {
      if (globalFilterFn) return globalFilterFn(row, normalizedSearch)
      const r = row as unknown as Record<string, unknown>
      const name = String(r.name ?? '').toLowerCase()
      const description = String(r.description ?? '').toLowerCase()
      return name.includes(normalizedSearch) || description.includes(normalizedSearch)
    })
  }, [data, globalFilterFn, normalizedSearch])

  const tableColumns = useMemo(() => {
    if (!enableRowSelection) return columns

    return [
      {
        id: '__select',
        header: ({ table }) => (
          <Checkbox
            aria-label={t('selectAll')}
            checked={table.getIsAllPageRowsSelected()}
            indeterminate={table.getIsSomePageRowsSelected()}
            onCheckedChange={(value) => table.toggleAllPageRowsSelected(Boolean(value))}
            onClick={(e) => e.stopPropagation()}
          />
        ),
        cell: ({ row }) => (
          <Checkbox
            aria-label={
              getRowLabel
                ? t('selectNamedRow', { name: getRowLabel(row.original) })
                : t('selectRow')
            }
            checked={row.getIsSelected()}
            disabled={!row.getCanSelect()}
            onCheckedChange={(value) => row.toggleSelected(Boolean(value))}
            onClick={(e) => e.stopPropagation()}
          />
        ),
        enableSorting: false,
        size: 32,
      } as ColumnDef<T, unknown>,
      ...columns,
    ] as ColumnDef<T, unknown>[]
  }, [columns, enableRowSelection, getRowLabel, t])

  const resolveRowId = useMemo(() => {
    if (getRowId) return getRowId
    return (row: T, index: number) => {
      const r = row as unknown as { id?: string }
      return r.id ?? String(index)
    }
  }, [getRowId])
  const rowIdByObject = useMemo(() => {
    const map = new Map<T, string>()
    data.forEach((row, index) => map.set(row, resolveRowId(row, index)))
    return map
  }, [data, resolveRowId])
  const rowIdOf = (row: T, index: number) => rowIdByObject.get(row) ?? resolveRowId(row, index)
  if (
    process.env.NODE_ENV !== 'production' &&
    enableRowSelection &&
    !getRowId &&
    data.some((row) => (row as unknown as { id?: string }).id === undefined)
  ) {
    reportClientWarning(
      'DataTable',
      'DataTable: enableRowSelection with id-less rows needs an explicit getRowId — index fallback ids are unstable when the data reorders.',
    )
  }

  const table = useReactTable({
    data: filtered,
    columns: tableColumns,
    state: { sorting, columnFilters, rowSelection },
    onSortingChange: setSorting,
    onColumnFiltersChange: setColumnFilters,
    onRowSelectionChange: setRowSelection,
    enableRowSelection,
    getRowId: rowIdOf,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    autoResetPageIndex: false,
    initialState: { pagination: { pageSize, pageIndex: initialPage } },
  })

  useEffect(() => {
    if (loading) return
    const pageCount = table.getPageCount()
    const pageIndex = table.getState().pagination.pageIndex
    if (pageIndex > 0 && pageIndex >= pageCount) {
      table.setPageIndex(Math.max(0, pageCount - 1))
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filtered, pageSize, columnFilters, loading])

  if (
    process.env.NODE_ENV !== 'production' &&
    (rowSelectionState === undefined) !== (onRowSelectionStateChange === undefined)
  ) {
    reportClientWarning(
      'DataTable',
      'DataTable: rowSelectionState and onRowSelectionStateChange must be passed together.',
    )
  }

  useEffect(() => {
    if (!enableRowSelection || loading) return
    const validIds = new Set(data.map((row, index) => rowIdOf(row, index)))
    const staleKeys = Object.keys(rowSelection).filter((key) => !validIds.has(key))
    if (staleKeys.length === 0) return
    setRowSelection((previous) => {
      const next = { ...previous }
      for (const key of staleKeys) delete next[key]
      return next
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rowSelection, data, loading, enableRowSelection])

  const lastSelectionSignature = useRef('')
  useEffect(() => {
    if (!enableRowSelection || !onRowSelectionChange || loading) return
    const selectedIds: string[] = []
    const selectedRows: T[] = []
    data.forEach((row, index) => {
      const id = rowIdOf(row, index)
      if (rowSelection[id]) {
        selectedIds.push(id)
        selectedRows.push(row)
      }
    })
    const signature = selectedIds.join('\u0000')
    if (signature === lastSelectionSignature.current) return
    lastSelectionSignature.current = signature
    onRowSelectionChange(selectedRows)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rowSelection, data, loading, enableRowSelection])

  return (
    <div className="space-y-3">
      {(searchable || filters?.length || toolbar) && (
        <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border/70 bg-card/70 p-3">
          {searchable && (
            <SearchInput
              containerClassName="w-full sm:w-72"
              aria-label={searchPlaceholder ?? t('searchPlaceholder')}
              placeholder={searchPlaceholder ?? t('searchPlaceholder')}
              value={search}
              onChange={(e) => {
                setSearch(e.target.value)
                table.setPageIndex(0)
              }}
            />
          )}
          {filters?.map((filter) => (
            <DataTableFilter
              key={filter.columnId}
              filter={filter}
              value={(table.getColumn(filter.columnId)?.getFilterValue() as string) ?? ''}
              onValueChange={(value) => {
                if (value === 'all') table.setPageIndex(0)
                table
                  .getColumn(filter.columnId)
                  ?.setFilterValue(value === 'all' ? undefined : value)
              }}
            />
          ))}
          {toolbar && <div className="ml-auto flex items-center gap-2">{toolbar}</div>}
        </div>
      )}

      <div className="@container overflow-hidden rounded-2xl border border-border/70 bg-card/90">
        <Table data-compact-rows={compactRows || undefined}>
          <TableHeader>
            {table.getHeaderGroups().map((headerGroup) => (
              <TableRow key={headerGroup.id}>
                {headerGroup.headers.map((header) => {
                  const sortable = header.column.getCanSort()
                  return (
                    <TableHead key={header.id}>
                      {header.isPlaceholder ? null : sortable ? (
                        <button
                          type="button"
                          onClick={header.column.getToggleSortingHandler()}
                          className="inline-flex items-center gap-1 text-left font-medium"
                        >
                          {flexRender(header.column.columnDef.header, header.getContext())}
                          <ArrowUpDown className="size-3 text-muted-foreground" />
                        </button>
                      ) : (
                        flexRender(header.column.columnDef.header, header.getContext())
                      )}
                    </TableHead>
                  )
                })}
              </TableRow>
            ))}
          </TableHeader>
          <TableBody>
            {loading ? (
              Array.from({ length: 4 }).map((_, i) => (
                <TableRow key={`skeleton-${i}`}>
                  {tableColumns.map((_col, j) => (
                    <TableCell key={j}>
                      <Skeleton className="h-4 w-full" />
                    </TableCell>
                  ))}
                </TableRow>
              ))
            ) : table.getRowModel().rows.length === 0 ? (
              <TableRow>
                <TableCell colSpan={tableColumns.length} className="p-0">
                  <EmptyState
                    title={resolvedEmptyTitle}
                    description={emptyDescription}
                    action={emptyAction}
                    className="border-0"
                  />
                </TableCell>
              </TableRow>
            ) : (
              table.getRowModel().rows.map((row) => (
                <TableRow
                  key={row.id}
                  data-clickable={onRowClick ? '' : undefined}
                  className={onRowClick ? 'cursor-pointer' : undefined}
                  onClick={
                    onRowClick
                      ? (event) => {
                          const target = event.target
                          if (event.defaultPrevented || !(target instanceof Element)) return
                          if (target.closest('tr') !== event.currentTarget) return

                          const control = target.closest(
                            'button, a, input, select, textarea, label, summary, [tabindex], ' +
                              '[contenteditable]:not([contenteditable="false"]), ' +
                              '[role="button"], [role="link"], [role="checkbox"], [role="switch"], ' +
                              '[role="combobox"], [role="menu"], [role="menuitem"], ' +
                              '[role="menuitemcheckbox"], [role="menuitemradio"], [role="option"]',
                          )
                          if (control && event.currentTarget.contains(control)) return
                          onRowClick(row.original)
                        }
                      : undefined
                  }
                >
                  {row.getVisibleCells().map((cell) => (
                    <TableCell key={cell.id} data-column={cell.column.id}>
                      {compactRows &&
                        typeof cell.column.columnDef.header === 'string' &&
                        cell.column.columnDef.header && (
                          <span
                            aria-hidden="true"
                            data-cell-label=""
                            className="hidden text-xs font-medium text-muted-foreground"
                          >
                            {cell.column.columnDef.header}
                          </span>
                        )}
                      {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </TableCell>
                  ))}
                </TableRow>
              ))
            )}
          </TableBody>
        </Table>
      </div>

      {table.getPageCount() > 1 && (
        <div className="flex items-center justify-between text-xs text-muted-foreground">
          <span>
            {t('pagination', {
              page: table.getState().pagination.pageIndex + 1,
              totalPages: table.getPageCount(),
              count: table.getFilteredRowModel().rows.length,
            })}
          </span>
          <div className="flex gap-1">
            <Button
              variant="outline"
              size="sm"
              onClick={() => table.previousPage()}
              disabled={!table.getCanPreviousPage()}
            >
              <ChevronLeft className="size-4" />
              {t('previous')}
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={() => table.nextPage()}
              disabled={!table.getCanNextPage()}
            >
              {t('next')}
              <ChevronRight className="size-4" />
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}

function DataTableFilter({
  filter,
  value,
  onValueChange,
}: {
  filter: FilterDef
  value: string
  onValueChange: (value: string) => void
}) {
  const t = useTranslations('common.dataTable')
  return (
    <Select value={value || 'all'} onValueChange={(v) => v !== null && onValueChange(v)}>
      <SelectTrigger className="h-8 w-40" aria-label={filter.label}>
        <SelectValue placeholder={filter.label}>
          {filter.options.find((option) => option.value === value)?.label ??
            t('allFilter', { label: filter.label })}
        </SelectValue>
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="all">{t('allFilter', { label: filter.label })}</SelectItem>
        {filter.options.map((opt) => (
          <SelectItem key={opt.value} value={opt.value}>
            {opt.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
