const uuid = /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i

export function officeBuilderRoom(search: Pick<URLSearchParams, 'get'>): string | null {
  const room = search.get('officeRoom')
  return room && uuid.test(room) ? room.toLowerCase() : null
}

export function keepOfficeBuilderRoom(path: string, room: string | null): string {
  return room ? path + '?' + new URLSearchParams({ officeRoom: room }) : path
}

export function returnNewAgentToOffice(agentId: string): boolean {
  const room = officeBuilderRoom(new URLSearchParams(window.location.search))
  if (!room || !uuid.test(agentId)) return false
  window.location.assign(
    '/office/rooms/' + room + '?' + new URLSearchParams({ createdAgent: agentId }),
  )
  return true
}
