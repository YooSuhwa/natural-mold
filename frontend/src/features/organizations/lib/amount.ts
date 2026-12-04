/** The database stores nonnegative NUMERIC(20,8) values. */
const AMOUNT = /^\d{1,12}(\.\d{1,8})?$/

export function isAmount(value: string): boolean {
  return AMOUNT.test(value.trim())
}

export function toAmount(value: string | null): string | null {
  if (value === null || !isAmount(value)) return null
  const [whole, fraction = ''] = value.trim().split('.')
  const integer = whole.replace(/^0+(?=\d)/, '')
  const decimals = fraction.replace(/0+$/, '')
  return decimals ? `${integer}.${decimals}` : integer
}

/** Pydantic may serialize Decimal("0.00000001") as "1E-8". Expand it before editing. */
export function savedAmount(value: string | null | undefined): string | null {
  if (value == null) return null
  const scientific = /^(\d)(?:\.(\d+))?E-([1-8])$/i.exec(value)
  if (!scientific) return toAmount(value)
  const [, digit, fraction = '', exponent] = scientific
  return toAmount(`0.${'0'.repeat(parseInt(exponent, 10) - 1)}${digit}${fraction}`)
}

export function exceeds(amount: string | null, cap: string | null): boolean {
  if (amount === null || cap === null) return false
  const [a, af = ''] = amount.split('.')
  const [b, bf = ''] = cap.split('.')
  return a.length !== b.length
    ? a.length > b.length
    : a !== b
      ? a > b
      : af.padEnd(8, '0') > bf.padEnd(8, '0')
}

export function usd(value: string | null | undefined, showCents = false): string | null {
  const normalized = savedAmount(value)
  if (normalized === null) return null
  const [whole, fraction = ''] = normalized.split('.')
  return showCents ? `$${whole}.${fraction.padEnd(2, '0')}` : `$${normalized}`
}
