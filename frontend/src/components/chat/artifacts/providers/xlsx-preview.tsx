import { useEffect, useMemo, useState } from 'react'
import { sheetFormat, type GridCell } from './sheet-format'
import { usePreviewSheet, useScopedPreview } from '@/lib/hooks/use-preview-page'
import { useOfficeFrame } from '@/lib/hooks/use-office-frame'
import type { ArtifactSummary } from '@/lib/types'
import { Button } from '@/components/ui/button'
import type { ArtifactPreviewProvider, ArtifactPreviewProps } from '../preview-registry'
import { DocumentPreviewShell } from './document-preview-shell'
import { useArtifactArrayBuffer } from './use-artifact-binary'
import { useTranslations } from 'next-intl'
import { formatDisplayDate } from '@/lib/utils/display-format'

const MAX_ROWS = 200
const MAX_COLUMNS = 50

const showCharts = process.env.NEXT_PUBLIC_MOLDY_CHART === 'true'

function SheetChart({ bytes }: { bytes: ArrayBuffer }) {
  const t = useTranslations('chat.rightRail.artifacts.documentPreview')
  const { frame, ready } = useOfficeFrame('chart', bytes)
  return (
    <div className="border-t border-border/40">
      <div role="status" className="px-3 py-2 text-xs text-muted-foreground">
        {ready === false ? t('chartUnavailable') : ready ? t('chartBody') : t('loading')}
      </div>
      <iframe
        ref={frame}
        data-testid="sheet-chart"
        title={t('chartBody')}
        className={ready ? 'block h-64 w-full border-0' : 'hidden'}
        sandbox="allow-scripts"
        referrerPolicy="no-referrer"
      />
    </div>
  )
}

interface SheetPreview {
  hasChart: boolean
  name: string
  firstRow: number
  columns: string[]
  widths?: (number | undefined)[]
  rows: string[][]
  format: GridCell[][]
  totalRows: number
  totalColumns: number
  truncated: boolean
}

function normalizeRows(rows: unknown[][]): SheetPreview['rows'] {
  return rows.slice(0, MAX_ROWS).map((row) =>
    row.slice(0, MAX_COLUMNS).map((cell) => {
      if (cell === null || cell === undefined) return ''
      if (cell instanceof Date) return cell.toISOString().slice(0, 10)
      return String(cell)
    }),
  )
}

export function XlsxPreview(props: ArtifactPreviewProps) {
  const scoped = useScopedPreview()
  return (
    <SheetBody
      key={scoped ? props.artifact.id : (props.artifact.version_id ?? props.artifact.id)}
      {...props}
    />
  )
}

function SheetBody({ artifact }: ArtifactPreviewProps) {
  const t = useTranslations('chat.rightRail.artifacts.documentPreview')
  const binary = useArtifactArrayBuffer(artifact)
  const [sheets, setSheets] = useState<SheetPreview[]>([])
  const [activeSheetName, setActiveSheetName] = usePreviewSheet()
  const [renderError, setRenderError] = useState<string | null>(null)
  const [parsed, setParsed] = useState<ArrayBuffer | null>(null)

  useEffect(() => {
    if (!binary.data) return
    let cancelled = false
    void (async () => {
      try {
        setRenderError(null)
        const XLSX = await import('xlsx')
        const workbook = XLSX.read(binary.data, {
          type: 'array',
          cellDates: true,
          bookFiles: true,
          cellStyles: true,
          cellNF: true,
        })
        const hasChart =
          showCharts &&
          'keys' in workbook &&
          Array.isArray(workbook.keys) &&
          workbook.keys.some(
            (name: unknown) => typeof name === 'string' && /^xl\/charts\/[^/]+\.xml$/i.test(name),
          )
        const nextSheets = workbook.SheetNames.map((name) => {
          const sheet = workbook.Sheets[name]
          const range = XLSX.utils.decode_range(sheet['!ref'] ?? 'A1')
          const totalRows = range.e.r - range.s.r + 1
          const totalColumns = range.e.c - range.s.c + 1
          const visible = {
            s: range.s,
            e: {
              r: Math.min(range.e.r, range.s.r + MAX_ROWS - 1),
              c: Math.min(range.e.c, range.s.c + MAX_COLUMNS - 1),
            },
          }
          const rawRows = XLSX.utils.sheet_to_json<unknown[]>(sheet, {
            header: 1,
            raw: false,
            blankrows: true,
            range: visible,
          })
          const widths = Array.from({ length: Math.min(MAX_COLUMNS, totalColumns) }, (_, i) => {
            const col = sheet['!cols']?.[range.s.c + i]
            const px = col?.wpx
            return !col?.hidden && typeof px === 'number' && Number.isFinite(px) && px > 0
              ? Math.min(256, Math.max(16, Math.round(px)))
              : undefined
          })
          const rows = normalizeRows(rawRows)
          rows.forEach((row, r) => {
            row.forEach((_, c) => {
              const cell = sheet[XLSX.utils.encode_cell({ r: range.s.r + r, c: range.s.c + c })]
              if (typeof cell?.z !== 'string') return
              if (cell.t === 'n' && /^₩#,##0(?:;(?:-₩#,##0|\(₩#,##0\))(?:;"-")?)?$/.test(cell.z)) {
                row[c] = XLSX.SSF.format(cell.z.replaceAll('₩', '"₩"'), cell.v)
              }
              if (
                cell.t === 'd' &&
                cell.v instanceof Date &&
                /^(?:\[\$-(?:0?412|ko-KR)\])?(?:[ymd ./()-]|"\p{Script=Hangul}{1,8}")*a{3,4}\)?$/iu.test(
                  cell.z,
                )
              ) {
                if (Number.isFinite(cell.v.getTime()))
                  row[c] = row[c].replace(/a{3,4}/i, (token) =>
                    formatDisplayDate(cell.v, {
                      format: { weekday: token.length === 4 ? 'long' : 'short' },
                      locale: 'ko-KR',
                      timeZone: 'UTC',
                    }),
                  )
              }
            })
          })
          return {
            name,
            hasChart,
            firstRow: range.s.r + 1,
            widths,
            columns: Array.from({ length: Math.min(MAX_COLUMNS, totalColumns) }, (_, i) =>
              XLSX.utils.encode_col(range.s.c + i),
            ),
            rows,
            format: sheet['!ref']
              ? sheetFormat(workbook, rows, {
                  range: visible,
                  merges: sheet['!merges'],
                  widths,
                  cellAt: (position) => {
                    const address = XLSX.utils.encode_cell(position)
                    return { address, cell: sheet[address] }
                  },
                })
              : [],
            totalRows,
            totalColumns,
            truncated: totalRows > MAX_ROWS || totalColumns > MAX_COLUMNS,
          }
        })
        if (!cancelled) {
          setParsed(binary.data)
          setSheets(nextSheets)
          setActiveSheetName((current) =>
            nextSheets.some((s) => s.name === current) ? current : (nextSheets[0]?.name ?? null),
          )
        }
      } catch (error) {
        if (!cancelled) setRenderError(error instanceof Error ? error.message : String(error))
      }
    })()
    return () => {
      cancelled = true
    }
  }, [binary.data, setActiveSheetName])

  const activeSheet = useMemo(
    () => sheets.find((sheet) => sheet.name === activeSheetName) ?? sheets[0] ?? null,
    [activeSheetName, sheets],
  )
  const error = binary.error ? String(binary.error) : renderError
  const pending = !error && (binary.isLoading || (!!binary.data && parsed !== binary.data))
  const columnCount = activeSheet?.rows.reduce((max, row) => Math.max(max, row.length), 0) ?? 0
  const columnIndexes = Array.from({ length: columnCount }, (_, index) => index)

  return (
    <DocumentPreviewShell
      artifact={artifact}
      title={artifact.display_name}
      isLoading={pending && !parsed}
      refreshing={pending && !!parsed}
      error={error}
      toolbar={
        sheets.length > 1 ? (
          <div className="flex max-w-64 items-center gap-1 overflow-x-auto">
            {sheets.map((sheet) => (
              <Button
                key={sheet.name}
                variant={sheet.name === activeSheet?.name ? 'secondary' : 'ghost'}
                size="xs"
                onClick={() => setActiveSheetName(sheet.name)}
              >
                {sheet.name}
              </Button>
            ))}
          </div>
        ) : null
      }
    >
      {activeSheet && columnCount > 0 ? (
        <div data-slot="sheet-scroll" className="overflow-auto" style={{ overflowAnchor: 'none' }}>
          <table
            data-sheet-name={activeSheet.name}
            className="w-full border-collapse text-left text-xs"
          >
            <thead className="bg-muted text-center font-mono text-xs text-muted-foreground">
              <tr>
                <th aria-hidden="true" />
                {columnIndexes.map((i) => (
                  <th
                    key={i}
                    style={{ minWidth: activeSheet.widths?.[i] }}
                    scope="col"
                    className="border border-border/60 py-1 font-medium"
                  >
                    {activeSheet.columns[i]}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {activeSheet.rows.map((row, rowIndex) => (
                <tr key={`${activeSheet.name}-${rowIndex}`} className="border-b border-border/40">
                  <th
                    scope="row"
                    className="w-8 border border-border/60 bg-muted px-1 text-center font-mono text-xs font-medium text-muted-foreground"
                  >
                    {activeSheet.firstRow + rowIndex}
                  </th>
                  {columnIndexes.map((columnIndex) => {
                    const cell = activeSheet.format[rowIndex]?.[columnIndex]
                    if (cell?.skip) return null
                    return (
                      <td
                        data-cell={
                          activeSheet.columns[columnIndex] + (activeSheet.firstRow + rowIndex)
                        }
                        key={columnIndex}
                        title={
                          activeSheet.columns[columnIndex] +
                          (activeSheet.firstRow + rowIndex) +
                          (cell?.formula ? ' · =' + cell.formula : '')
                        }
                        style={cell?.style}
                        colSpan={cell?.colSpan}
                        rowSpan={cell?.rowSpan}
                        className="max-w-64 border border-border/60 px-1.5 py-2 align-middle text-foreground last:border-r-0"
                      >
                        {cell?.overflowWidth ? (
                          <div style={{ contain: 'inline-size' }}>
                            <span
                              className="relative block w-max break-keep break-words"
                              style={{
                                maxWidth: `calc(100% + ${cell.overflowWidth}px)`,
                                backgroundColor: cell.style?.backgroundColor ?? 'var(--card)',
                              }}
                            >
                              {row[columnIndex]}
                            </span>
                          </div>
                        ) : (
                          <span className="break-keep break-words">{row[columnIndex] ?? ''}</span>
                        )}
                      </td>
                    )
                  })}
                </tr>
              ))}
            </tbody>
          </table>
          {activeSheet.hasChart && parsed ? (
            <SheetChart key={activeSheet.name} bytes={parsed} />
          ) : null}
          {activeSheet.truncated ? (
            <div className="border-t border-border/60 px-3 py-2 text-xs text-muted-foreground">
              {t('truncatedGrid', { rows: MAX_ROWS, columns: MAX_COLUMNS })}
            </div>
          ) : null}
        </div>
      ) : (
        <div className="px-4 py-8 text-center text-sm text-muted-foreground">{t('loading')}</div>
      )}
    </DocumentPreviewShell>
  )
}

export const XlsxPreviewProvider: ArtifactPreviewProvider = {
  id: 'xlsx',
  priority: 87,
  requiresText: false,
  extensions: ['xlsx', 'xls'],
  mimeTypes: [
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'application/vnd.ms-excel',
  ],
  render: (props) => <XlsxPreview {...props} />,
}

export function SheetChoices({
  artifact,
  selected,
  onSelect,
  disabled,
}: {
  artifact: ArtifactSummary
  selected: string | null
  onSelect: (name: string | null) => void
  disabled: boolean
}) {
  const t = useTranslations('chat.documentRevision')
  const { data, error } = useArtifactArrayBuffer(artifact)
  const [names, setNames] = useState<string[]>()
  useEffect(() => {
    let active = true
    if (!data) return
    void import('xlsx')
      .then((XLSX) => {
        if (!active) return
        const book = XLSX.read(data, {
          type: 'array',
          bookVBA: false,
          bookFiles: false,
          sheetRows: 1,
        })
        const visible = book.SheetNames.filter((_, i) => !book.Workbook?.Sheets?.[i]?.Hidden)
        if (book.SheetNames.length > 100 || !visible.length) throw Error('No worksheet')
        setNames(visible)
        if (book.SheetNames.length === 1) onSelect('')
      })
      .catch(() => {
        if (active) {
          setNames([])
          onSelect(null)
        }
      })
    return () => {
      active = false
    }
  }, [data, onSelect])
  if (error || names?.length === 0) return <p role="alert">{t('convertFailed')}</p>
  if (!names) return <p role="status">{t('preparingSheets')}</p>
  if (selected === '') return <p className="text-sm">{t('sourceSheet', { name: names[0] })}</p>
  return (
    <fieldset className="mt-3 max-h-48 overflow-y-auto" disabled={disabled}>
      <legend className="text-sm font-medium">{t('chooseSheet')}</legend>
      <div className="mt-2 flex flex-wrap gap-2">
        {names.map((name) => (
          <Button
            key={name}
            type="button"
            size="sm"
            variant={selected === name ? 'default' : 'outline'}
            aria-pressed={selected === name}
            onClick={() => onSelect(name)}
          >
            {name}
          </Button>
        ))}
      </div>
    </fieldset>
  )
}
