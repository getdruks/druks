import { absTimeCompact } from './format'

// The phases a run pushes while it starts, in words. A running agent call names
// itself. Any other phase is the label of a wait or of a script step, shown as it is.
const PHASE_LINES: Record<string, string> = {
  provisioning_vm: 'Provisioning sandbox VM…',
  queued_for_vm: 'Waiting for a sandbox slot…',
  sandbox_building: 'Building sandbox…',
  waiting_for_quota: 'Waiting for the usage window…',
  waiting_for_credit: 'Waiting for credit on the API key…',
}

export function phaseLine(
  phase: string | null | undefined,
  endsAt?: string | null,
  timezone: string = 'UTC',
): string | null {
  if (!phase || phase === 'agent_running') return null
  if (phase === 'waiting_for_quota' && endsAt) {
    return `Waiting for the usage window, continues at ${absTimeCompact(endsAt, timezone)}`
  }
  return PHASE_LINES[phase] ?? phase
}
