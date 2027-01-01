import type { RunState, RunSummary, SubjectStatus } from '../api/types'

export const isActiveRun = (run: Pick<RunSummary | SubjectStatus, 'state'>) =>
  run.state === 'running' || run.state === 'parked' || run.state === 'scheduled'

export function workState(status?: Pick<SubjectStatus, 'state' | 'gate'>) {
  const state = status?.state
  if (!state || state === 'finished') return state
  if (status.gate) return 'waiting'
  if (state === 'failed' || state === 'cancelled' || state === 'orphaned') return 'stopped'
  return 'working'
}

export function questionWord(approval?: boolean, waitingFor?: string | null) {
  if (waitingFor) return `Waiting for ${waitingFor.split('@')[0]}`
  return approval ? 'Needs your approval' : 'Needs you'
}

export function finishedWord(approved?: boolean | null) {
  return approved == null ? 'Finished' : approved ? 'Approved' : 'Rejected'
}

interface StateStyle {
  color: string
  glyph: string
  label: string
}

export const STATES: Record<RunState, StateStyle> = {
  scheduled: { color: 'var(--druks-color-status-info)', glyph: '●', label: 'in-progress' },
  running: { color: 'var(--druks-color-status-info)', glyph: '●', label: 'in-progress' },
  parked: { color: 'var(--druks-color-status-warning)', glyph: '◆', label: 'waiting-on-you' },
  finished: { color: 'var(--druks-color-status-success)', glyph: '✓', label: 'finished' },
  failed: { color: 'var(--druks-color-status-danger)', glyph: '✕', label: 'failed' },
  cancelled: { color: 'var(--druks-color-text-tertiary)', glyph: '◯', label: 'cancelled' },
  orphaned: { color: 'var(--druks-color-status-danger)', glyph: '⚠', label: 'orphaned' },
}

// What a subject with no run wears: it holds none of the states above.
export const NO_RUN: StateStyle = {
  color: 'var(--druks-color-text-tertiary)',
  glyph: '◌',
  label: 'never run',
}

// The words for a DBOS workflow status, such as a schedule's due time.
export const RUN_LABELS: Record<string, string> = {
  SUCCESS: 'Finished', ERROR: 'Failed', MAX_RECOVERY_ATTEMPTS_EXCEEDED: 'Failed',
  PENDING: 'Running', ENQUEUED: 'Queued', DELAYED: 'Queued', CANCELLED: 'Cancelled',
}
