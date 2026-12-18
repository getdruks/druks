import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { RotateCcw } from 'lucide-react'

import type { Account, Agent, AgentBilling } from '../api/types'
import { chatApi } from '../chat/api'
import type { Conversation } from '../chat/state'
import { canTalkToAgent } from '../lib/agents'
import { money } from '../lib/format'
import { payerLabel } from '../lib/harnessDisplay'
import { ConversationThread } from '../pages/ChatPage'
import { Button } from './Control'

export function AgentPreview({ agent, draft, account, previewAgentId, previewStored, billing, billingError, disabled, onPendingChange, onPreviewAgentId }: {
  agent?: Agent
  draft: Omit<Agent, 'id' | 'slug' | 'version'>
  account: Account
  previewAgentId: string | null
  previewStored: boolean
  disabled: boolean
  onPendingChange: (pending: boolean) => void
  onPreviewAgentId: (agentId: string) => void
  billing?: AgentBilling
  billingError: string
}) {
  const queryClient = useQueryClient()
  const [message, setMessage] = useState('')
  const [cost, setCost] = useState(0)
  const [restarting, setRestarting] = useState(false)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState('')
  const queryKey = ['agentPreview', account.id, previewAgentId]
  const conversation = useQuery({ queryKey, queryFn: () => chatApi.getPreview(previewAgentId!), enabled: Boolean(previewAgentId), retry: false })
  const canTalk = canTalkToAgent(account, draft) && (!agent || canTalkToAgent(account, agent))
  const disabledReason = disabled ? 'Finishing the draft…'
    : restarting ? 'Starting over…'
      : !canTalk ? 'Only the owner can talk to this private agent.'
        : conversation.isLoading ? 'Loading your preview…'
          : conversation.error?.message || (!draft.model ? 'Choose a model to try it.' : billingError || (!billing ? 'Checking who pays…' : ''))
  const values = {
    name: draft.name, description: draft.description, instructions: draft.instructions,
    skills: draft.skills, services: draft.services, harness: draft.harness, model: draft.model,
    isPrivate: draft.isPrivate, ownerId: draft.ownerId,
  }
  const paidWith = billing && canTalk && !conversation.isLoading && !conversation.isError && !disabled ? payerLabel(billing, account.id) : ''

  // The first reply to a new agent's preview names the draft that later calls address.
  function keepPreview(next: Conversation) {
    const agentId = agent?.id ?? next.agentId!
    queryClient.setQueryData(['agentPreview', account.id, agentId], next)
    if (agentId !== previewAgentId) onPreviewAgentId(agentId)
  }

  async function startOver() {
    setRestarting(true)
    onPendingChange(true)
    setError('')
    try {
      keepPreview(await chatApi.preview(previewAgentId, values, '', true))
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
        <Button variant="quiet" size="compact" aria-label="Start over" title="Start over" disabled={Boolean(disabled || sending || restarting || !canTalk || conversation.isLoading || conversation.isError)} onClick={() => void startOver()}><RotateCcw size={16} aria-hidden="true" /></Button>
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
            const next = await chatApi.preview(previewAgentId, values, body)
            keepPreview(next)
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
