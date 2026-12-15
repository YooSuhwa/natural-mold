export function conversionNotice(filename: string, target?: string) {
  if (target === 'pdf') return /\.hwpx?$/i.test(filename) ? 'printLoss' : 'officePrintLoss'
  if (target === 'csv') return 'csvLoss'
  if (target === 'md') return 'textLoss'
  if (target === 'docx' && /\.hwpx?$/i.test(filename)) return 'formLoss'
  if (target === 'hwpx' && /\.(docx|md|markdown)$/i.test(filename)) return 'reportLoss'
  return 'layoutLoss'
}
