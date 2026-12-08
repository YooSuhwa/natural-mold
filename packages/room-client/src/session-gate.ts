
import { csrfStore } from './csrf'

type SessionExpiredHandler = () => void

let handler: SessionExpiredHandler | null = null
let fired = false

export const authGate = {
  setHandler(next: SessionExpiredHandler | null) {
    handler = next
  },
  fire() {
    if (fired) return
    fired = true
    csrfStore.clear()
    handler?.()
  },
  reset() {
    fired = false
  },
}
