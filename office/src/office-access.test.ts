import { describe, expect, it } from 'vitest'
import { officeAccess } from '@moldy/room-client/office-access'

const office = { key: 'projects.rooms.office', value: true }
const rooms = { key: 'projects.rooms', value: true }

describe('officeAccess', () => {
  it('requires both settings and an enabled office', () => {
    for (const settings of [undefined, [office], [rooms], [rooms, { ...office, value: false }]]) {
      expect(officeAccess(settings)).toEqual({ canRead: false, canCreate: false })
    }
  })
  it('keeps existing rooms readable when creation has been disabled', () => {
    expect(officeAccess([office, { ...rooms, value: false, reason: 'organization_off' }])).toEqual({
      canRead: true, canCreate: false,
    })
  })
  it('honors the stop switch and allows creation when both features are enabled', () => {
    expect(officeAccess([office, { ...rooms, value: false, reason: 'operator_stop' }]).canRead).toBe(false)
    expect(officeAccess([office, rooms])).toEqual({ canRead: true, canCreate: true })
  })
})
