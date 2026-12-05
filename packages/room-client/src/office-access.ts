type Setting = { key: string; value: unknown; reason?: string | null };

/** Rooms may retain read access after creation is disabled at company or organization level. */
export function officeAccess(settings: readonly Setting[] | undefined) {
  const office = settings?.find(row => row.key === 'projects.rooms.office');
  const rooms = settings?.find(row => row.key === 'projects.rooms');
  const canRead = office?.value === true && office.reason !== 'operator_stop' &&
    rooms != null && rooms.reason !== 'operator_stop';
  return { canRead, canCreate: canRead && rooms?.value === true };
}
