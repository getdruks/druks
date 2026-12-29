import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { CalendarClock, CircleStop, Copy, Hash, MessageSquare, Phone } from 'lucide-react'

import { api } from '../api/client'
import type { Account, Agent, SavedAgent } from '../api/types'
import { agentDraftKey, copyAgent } from '../lib/agents'
import { Button } from './Control'

export function AgentDeleteDialog({ agent, account, onClose, onDeleted }: {
  agent: Agent; account: Account; onClose: () => void; onDeleted: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const queryClient = useQueryClient()
  const usage = useQuery({ queryKey: ['agentUsage', agent.id], queryFn: () => api.agentUsage(agent.id) })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { dialog.current!.showModal() }, [])
  const [copy, setCopy] = useState<SavedAgent | null>(null)
  const phone = agent.channels.find((channel) => channel.source === 'call')
  const running = usage.data?.runs.running ?? 0
  const waiting = usage.data?.runs.waiting ?? 0
  const waitsForYou = usage.data?.runs.waitingForYou === waiting
  const owners = [...new Map(usage.data?.schedules.map((schedule) => [schedule.account.id, schedule.account]) ?? []).values()]
  const scheduleOwners = new Intl.ListFormat('en', { style: 'long', type: 'conjunction' }).format(owners.map((owner) => owner.id === account.id ? 'yours' : `${owner.username}'s`))

  async function duplicateAgent() {
    setBusy(true)
    setError(null)
    try {
      setCopy(await api.createAgent(copyAgent(agent)))
      await queryClient.invalidateQueries({ queryKey: ['agents'], exact: true })
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setBusy(false)
    }
  }

  async function deleteAgent() {
    setBusy(true)
    setError(null)
    try {
      await api.deleteAgent(agent.id)
      try {
        localStorage.removeItem(agentDraftKey(account.id, agent.id))
      } catch {
        // A stored draft cannot open once its agent is deleted.
      }
      await Promise.all([
        // Only the list is read again. A read of the deleted agent would answer 404 on the page that waits here.
        queryClient.invalidateQueries({ queryKey: ['agents'], exact: true }),
        queryClient.invalidateQueries({ queryKey: ['chat'] }),
        queryClient.invalidateQueries({ queryKey: ['agentRooms'] }),
        queryClient.invalidateQueries({ queryKey: ['unlinkedNumbers'] }),
      ])
      onDeleted()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setBusy(false)
    }
  }

  return <dialog ref={dialog} className="druks-dialog agents-dialog agents-dialog--small" role="alertdialog" aria-labelledby="delete-title" aria-describedby="delete-what" onCancel={(event) => { event.preventDefault(); if (!busy) onClose() }}>
    <header className="agents-dialog-head"><h2 id="delete-title">Delete {agent.name}?</h2></header>
    <div className="agents-dialog-body">
      <p id="delete-what">You cannot undo this.</p>
      {usage.isPending && <p role="status">Loading the runs, conversations and schedules…</p>}
      {usage.isError && <p role="alert">Could not load what this delete affects. <Button onClick={() => void usage.refetch()}>Try again</Button></p>}
      {usage.data && <ul className="agents-consequences">
        <li><CircleStop size={16} aria-hidden="true" /><span>{running} running {running === 1 ? 'run' : 'runs'} and {waiting} {waiting === 1 ? 'run that waits' : 'runs that wait'} for {waitsForYou ? 'your' : 'an'} answer stop now.</span></li>
        <li><CalendarClock size={16} aria-hidden="true" /><span>{usage.data.schedules.length} {usage.data.schedules.length === 1 ? 'schedule stops' : 'schedules stop'}{scheduleOwners ? `: ${scheduleOwners}` : ''}.</span></li>
        {usage.data.channelId && <li><Hash size={16} aria-hidden="true" /><span>In #{usage.data.channelName}, @Druks answers as plain Druks again.</span></li>}
        {phone && <li><Phone size={16} aria-hidden="true" /><span>Druks stops answering calls to {phone.name}.</span></li>}
        <li><MessageSquare size={16} aria-hidden="true" /><span>Its {usage.data.conversations.length} {usage.data.conversations.length === 1 ? 'conversation is' : 'conversations are'} deleted, for everyone who had one.</span></li>
      </ul>}
      {copy && <p role="status">{copy.name} was created for Only you.</p>}
      {error && <p role="alert">{error}</p>}
    </div>
    <footer className="agents-dialog-foot">
      <Button variant="quiet" disabled={busy || Boolean(copy)} onClick={() => void duplicateAgent()}><Copy size={16} aria-hidden="true" />Duplicate first</Button>
      <div><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="danger" onClick={() => void deleteAgent()} disabled={busy || !usage.isSuccess}>Delete agent</Button></div>
    </footer>
  </dialog>
}
