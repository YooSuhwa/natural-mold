const PER_MILLION = 1_000_000

export function formatTokenPrice(perToken: number | null | undefined): string {
  if (perToken === null || perToken === undefined) return '—'
  const perMillion = Number(perToken) * PER_MILLION
  if (!Number.isFinite(perMillion)) return '—'
  const rounded = perMillion.toFixed(6).replace(/\.?0+$/, '')
  return `$${rounded} / 1M`
}

export function tokenPriceToPerMillion(perToken: number | null | undefined): number | '' {
  if (perToken === null || perToken === undefined) return ''
  const perMillion = Number(perToken) * PER_MILLION
  if (!Number.isFinite(perMillion)) return ''
  return Number(perMillion.toFixed(6))
}

export function perMillionToTokenPrice(
  perMillion: number | string | null | undefined,
): number | null {
  if (perMillion === null || perMillion === undefined || perMillion === '') {
    return null
  }
  const n = Number(perMillion)
  if (!Number.isFinite(n)) return null
  return n / PER_MILLION
}
