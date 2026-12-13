export function conversionNotice(filename: string, target?: string) {
  if (target === 'csv') return 'csvLoss'
  if (target === 'md') return 'textLoss'
  if (target === 'docx' && /\.hwpx$/i.test(filename)) return 'formLoss'
  return 'layoutLoss'
}
