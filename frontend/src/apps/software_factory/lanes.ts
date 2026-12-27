import type { SubjectStatus } from '../../api/types'
import type { WorkItemRow } from './api'

/** Druks schedules a run before it starts it, so both states are in flight. */
export function isInFlight(status: SubjectStatus | undefined): boolean {
  return status?.state === 'running' || status?.state === 'scheduled'
}

export function splitLanes(rows: WorkItemRow[]) {
  return {
    needsYou: rows.filter((row) => row.status.state != null && !isInFlight(row.status)),
    inFlight: rows.filter((row) => isInFlight(row.status)),
    notStarted: rows.filter((row) => row.status.state == null),
  }
}
