import { useEffect, useState, type RefObject } from 'react'

export function useVisible(host: RefObject<Element | null>): boolean {
  const [visible, setVisible] = useState(() => typeof IntersectionObserver === 'undefined')
  useEffect(() => {
    if (!host.current || typeof IntersectionObserver === 'undefined') return
    const observer = new IntersectionObserver((entries) => {
      setVisible(entries.at(-1)?.isIntersecting ?? false)
    })
    observer.observe(host.current)
    return () => observer.disconnect()
  }, [host])
  return visible
}
