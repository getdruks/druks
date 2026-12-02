import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { RotateCcw } from 'lucide-react'

import type { Account, Agent, AgentBilling } from '../api/types'
import { chatApi } from '../chat/api'
import { money } from '../lib/format'
import { subscriptionPlan } from '../lib/harnessDisplay'
import { ConversationThread } from '../pages/ChatPage'
import { Button } from './Control'

export function AgentPreview({ agent, draft, account, previewKey, previewStored, billing, billingError, disabled, onPendingChange }: {
  agent?: Agent
  draft: Omit<Agent, 'id'>
  account: Account
  previewKey: string
  previewStored: boolean
  disabled: boolean
  onPendingChange: (pending: boolean) => void
  billing?: AgentBilling
  billingError: string
}) {
  const queryClient = useQueryClient()
  const [message, setMessage] = useState('')
  const [cost, setCost] = useState(0)
  const [restarting, setRestarting] = useState(false)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState('')
  const queryKey = ['agentPreview', account.id, previewKey, draft.ownerId, draft.isPrivate, agent?.isPrivate]
  const conversation = useQuery({ queryKey, queryFn: () => chatApi.getPreview(previewKey, draft, agent?.id), retry: false })
  const disabledReason = disabled ? 'Finishing the draft…'
    : restarting ? 'Starting over…'
      : conversation.isPending ? 'Loading your preview…'
        : conversation.error?.message || billingError || (!billing ? 'Checking who pays…' : '')
  const values = {
    name: draft.name, description: draft.description, instructions: draft.instructions,
    skills: draft.skills, harness: draft.harness, model: draft.model,
    isPrivate: draft.isPrivate, ownerId: draft.ownerId,
  }
  let paidWith = ''
  if (billing && conversation.isSuccess && !disabled) {
    paidWith = billing.method === 'api_key'
      ? `the shared ${billing.providerLabel} API key`
      : `${billing.account!.id === account.id ? 'your' : `${billing.account!.username}'s`} ${subscriptionPlan(billing.providerLabel)} plan`
  }

  async function startOver() {
    setRestarting(true)
    onPendingChange(true)
    setError('')
    try {
      const fresh = await chatApi.preview(previewKey, values, agent?.id, '', true)
      queryClient.setQueryData(queryKey, fresh)
      setMessage('')
      setCost(0)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setRestarting(false)
      onPendingChange(false)
    }
  }

  return <section className="druks-panel agents-try" aria-labelledby="try-title">
    <header className="agents-try-head">
      <div><h2 id="try-title">Try it</h2>
        {paidWith && <p>Runs for real, on {paidWith}. Schedules, reminders and new chats stay off in the preview.</p>}
      </div>
      <div className="agents-try-head-end">
        <output className="agents-cost" aria-label="Preview cost" title="What this preview has cost so far">{money(cost)}</output>
        <Button variant="quiet" size="compact" aria-label="Start over" title="Start over" disabled={Boolean(disabled || sending || restarting || conversation.isPending || conversation.isError)} onClick={() => void startOver()}><RotateCcw size={16} aria-hidden="true" /></Button>
      </div>
    </header>
    {conversation.isError && <Button onClick={() => void conversation.refetch()}>Try again</Button>}
    {error && <p className="chat-error" role="alert">{error}</p>}
    {!previewStored && <p className="chat-notice" role="alert">The browser could not keep this preview. It will not reopen after you leave.</p>}
    <ConversationThread
      key={conversation.data?.id ?? 'empty'}
      id={conversation.data?.id}
      draft={message}
      onDraft={setMessage}
      preview={{
        name: draft.name,
        disabledReason,
        onCost: setCost,
        onDeleted: () => {
          queryClient.setQueryData(queryKey, null)
          void queryClient.invalidateQueries({ queryKey })
          setMessage('')
          setCost(0)
        },
        send: async (body) => {
          setSending(true)
          onPendingChange(true)
          try {
            const next = await chatApi.preview(previewKey, values, agent?.id, body)
            queryClient.setQueryData(queryKey, next)
            setMessage((current) => current === body ? '' : current)
            return next
          } finally {
            setSending(false)
            onPendingChange(false)
          }
        },
      }}
    />
    <p className="agents-try-limit">This preview stays out of Chat.</p>
  </section>
}
