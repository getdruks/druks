import { useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent, type RefObject } from 'react'
import { useQueries, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query'
import { ArrowLeft, BookOpen, Hash, Image, Info, Lock, MessageCircle, Phone, Plug, Plus, Search, Sparkles, TriangleAlert, Upload, Users, X } from 'lucide-react'
import { Link, useLocation, useSearch } from 'wouter'

import { api, ApiError } from '../api/client'
import { appLabel } from '../apps/registry'
import { chatApi } from '../chat/api'
import { ALLOWED_EFFORTS, type Account, type Agent, type AgentBilling, type AgentChannelInput, type AgentDraft, type AgentEffort, type AgentListEntry, type AgentService, type AgentUsage, type Billing, type Harness, type SkillCollection } from '../api/types'
import { AgentDeleteDialog } from '../components/AgentDeleteDialog'
import { AgentPreview } from '../components/AgentPreview'
import { Dialog } from '../components/ConnectionControls'
import { Button, Select } from '../components/Control'
import { Page } from '../components/Page'
import { ModelChooser } from '../components/SettingsPanes'
import { buildCatalog, type Catalog } from '../components/settings'
import { MarkdownEditor } from '../druksui/MarkdownEditor'
import { agentDraftKey, agentExamples, canEditAgent, canTalkToAgent, copyAgent, serviceSignIn } from '../lib/agents'
import { scheduleCadence } from '../lib/cron'
import { initials } from '../lib/format'
import { harnessLabel, payerLabel, subscriptionPlan } from '../lib/harnessDisplay'
import { useFormatters } from '../lib/preferences'
import '../agents.css'

const PICTURE_TYPES = ['image/png', 'image/jpeg', 'image/gif']
const SKILL_NOT_ENABLED = 'Not enabled in Settings → Skills. Remove it to save.'
const FIELD_LABELS: Record<keyof AgentDraft, string> = {
  name: 'name', description: 'description', parentId: 'shown under', picture: 'picture', instructions: 'instructions',
  skills: 'skills', services: 'services', harness: 'harness', model: 'model', effort: 'effort', isPrivate: 'who can use it',
  ownerId: 'owner', channels: 'channels',
}
const DRAFT_FIELDS = Object.keys(FIELD_LABELS) as (keyof AgentDraft)[]

const CHANNEL_SOURCES = [
  { source: 'slack', name: 'Slack', icon: Hash, address: 'a Slack channel', noneFree: 'No channel is free. Invite the bot to a Slack channel.', edit: 'Edit the Slack channel', answers: 'Answers your team. It works as the person who asks, with their apps and sign-ins.' },
  { source: 'whatsapp', name: 'WhatsApp', icon: MessageCircle, address: 'a number', noneFree: 'No number is free. Link a WhatsApp number to a public Bot.', edit: 'Edit the WhatsApp number', answers: 'Answers anyone who writes to this number.' },
  { source: 'call', name: 'Phone', icon: Phone, address: 'a number', noneFree: 'No number is free. Connect Twilio with a free phone number.', edit: 'Edit the phone number', answers: 'Answers anyone who calls this number.' },
] as const
// A WhatsApp number belongs to a public Bot, and a guest keeps the tools of that Bot.
const BOT_TOOLS_NOTE = ' The Bot of this number keeps its own tools.'

function channelAddress({ roomId, connectionId, sid }: AgentChannelInput) {
  return roomId ?? connectionId ?? sid
}

function changedFieldsOf(original: AgentDraft, draft: AgentDraft) {
  return DRAFT_FIELDS.filter((field) => JSON.stringify(draft[field]) !== JSON.stringify(original[field]))
}

function channelInput({ source, roomId, connectionId, instructions, guestApps }: AgentChannelInput) {
  return { source, roomId, connectionId, instructions, guestApps }
}

function billingText(billing: AgentBilling, isPrivate: boolean, viewerId: string, becomesPrivate: boolean) {
  if (billing.method === 'api_key') return isPrivate ? `It runs on ${payerLabel(billing, viewerId)}.` : `Everyone can use it, so it runs on ${payerLabel(billing, viewerId)}.`
  if (isPrivate) {
    const owner = billing.account!.id === viewerId ? 'you' : billing.account!.username
    return becomesPrivate
      ? `Only ${owner} will use it, so it will run on ${payerLabel(billing, viewerId)}.`
      : `Only ${owner} can use it, so it runs on ${payerLabel(billing, viewerId)}.`
  }
  return `There is no shared API key. It runs on the unattended account's ${subscriptionPlan(billing.providerLabel)} plan (${billing.account!.username}).`
}

export function AgentEditorPage({ id, account }: { id?: string; account: Account }) {
  const search = useSearch()
  const sourceId = id ?? new URLSearchParams(search).get('duplicate')
  // The editor has a read of its own that no cache keeps, so it never opens on old values.
  const agentQuery = useQuery({ queryKey: ['agents', sourceId, 'editor'], queryFn: () => api.agent(sourceId!), enabled: Boolean(sourceId), gcTime: 0 })
  const accountsQuery = useQuery({ queryKey: ['accounts'], queryFn: api.accounts })
  const skillsQuery = useQuery({ queryKey: ['skills'], queryFn: api.skillCollections })
  const servicesQuery = useQuery({ queryKey: ['agentServices'], queryFn: api.agentServices })
  const harnessesQuery = useQuery({ queryKey: ['harnesses'], queryFn: api.harnesses })
  const providersQuery = useQuery({ queryKey: ['providers'], queryFn: api.providers })
  const catalogsQuery = useQuery({ queryKey: ['providerCatalogs'], queryFn: api.providerCatalogs, refetchOnWindowFocus: 'always' })
  const settingsQuery = useQuery({ queryKey: ['settings'], queryFn: api.getSettings })
  const queries = [accountsQuery, skillsQuery, servicesQuery, harnessesQuery, providersQuery, catalogsQuery, settingsQuery, ...(sourceId ? [agentQuery] : [])]
  if (queries.some((query) => query.isError && !query.data)) return <Page inset><p role="alert">Could not load the agent editor. <Button onClick={() => queries.forEach((query) => void query.refetch())}>Try again</Button></p></Page>
  if (queries.some((query) => query.isPending)) return <Page inset><p role="status">Loading the agent editor…</p></Page>
  if (id && agentQuery.data && !canEditAgent(account, agentQuery.data)) return <Page inset><p role="alert">Only the owner or an admin can edit this agent.</p></Page>
  const catalogs = catalogsQuery.data!
  const harnesses = harnessesQuery.data!
  const catalog = buildCatalog(harnesses, providersQuery.data!, catalogs, [], [])
  const { defaultHarness, defaultModel, defaultEffort } = settingsQuery.data!
  // A new agent is private, so it starts on the Settings default model only when a subscription can run it.
  const isDefaultRunnable = harnesses.some((harness) => harness.name === defaultHarness && harness.hasChat && harness.billingOptions.includes('subscription'))
    && catalog.modelsOf(defaultHarness, 'subscription').some((model) => model.id === defaultModel)
  const saved = agentQuery.data
  // Only a change to a field of the form starts the editor again. The agent read also has its activity.
  const savedFields = saved && DRAFT_FIELDS.map((field) => field === 'channels' ? saved.channels.map(channelInput) : saved[field])
  return (
    <AgentEditor
      key={sourceId ? `${id ? 'edit' : 'copy'}:${JSON.stringify(savedFields)}` : 'new'}
      agent={id ? saved : undefined}
      duplicate={!id ? saved : undefined}
      account={account}
      accounts={accountsQuery.data!}
      collections={skillsQuery.data!}
      services={servicesQuery.data!}
      harnesses={harnesses.filter((harness) => harness.hasChat)}
      catalog={catalog}
      initialModel={isDefaultRunnable ? { harness: defaultHarness, model: defaultModel } : undefined}
      defaultEffort={defaultEffort}
      jobFromLink={!id && !sourceId ? new URLSearchParams(search).get('description') ?? '' : ''}
    />
  )
}

function AgentEditor({ agent, duplicate, account, accounts, collections, services, harnesses, catalog, initialModel, defaultEffort, jobFromLink }: {
  agent?: AgentListEntry
  duplicate?: Agent
  account: Account
  accounts: Account[]
  collections: SkillCollection[]
  services: AgentService[]
  harnesses: Harness[]
  catalog: Catalog
  initialModel?: { harness: string; model: string }
  defaultEffort: string
  jobFromLink: string
}) {
  const [location, navigate] = useLocation()
  const search = new URLSearchParams(useSearch())
  const tabName = search.get('tab')
  const isAgentTab = tabName !== 'skills' && tabName !== 'channels'
  const { clockTime } = useFormatters()
  const queryClient = useQueryClient()
  const storageKey = agentDraftKey(account.id, agent?.id, duplicate?.id)
  const [preview, setPreview] = useState<{ agentId: string | null; stored: boolean }>(() => {
    if (agent) return { agentId: agent.id, stored: true }
    try {
      return { agentId: localStorage.getItem(`${storageKey}:preview`), stored: true }
    } catch {
      return { agentId: null, stored: false }
    }
  })
  const [previewPending, setPreviewPending] = useState(false)
  const [original] = useState<AgentDraft>(() => agent ? {
    name: agent.name, description: agent.description, parentId: agent.parentId, instructions: agent.instructions,
    skills: agent.skills, services: agent.services, harness: agent.harness, model: agent.model, effort: agent.effort, isPrivate: agent.isPrivate,
    ownerId: agent.ownerId, channels: agent.channels.map(channelInput), picture: agent.picture,
  } : duplicate ? {
    ...copyAgent(duplicate), ownerId: account.id, picture: null,
  } : {
    name: '', description: '', instructions: '', skills: [], services: [], harness: initialModel?.harness ?? '', model: initialModel?.model ?? '',
    effort: null, isPrivate: true, ownerId: account.id, parentId: null, channels: [], picture: null,
  })
  const [savedDraft] = useState<{ original: AgentDraft; draft: AgentDraft; savedAt: string; job?: string; isDrafted?: boolean; lastFilled?: AgentDraft } | null>(() => {
    try {
      return JSON.parse(localStorage.getItem(storageKey) ?? 'null')
    } catch {
      return null
    }
  })
  const [draft, setDraft] = useState<AgentDraft>(() => {
    if (!savedDraft) return original
    // The agent can have changed since, so a kept draft gives only the fields that the person changed.
    const kept = changedFieldsOf(savedDraft.original, savedDraft.draft).map((field) => [field, savedDraft.draft[field]])
    const next = { ...original, ...Object.fromEntries(kept) }
    // A kept draft cannot make the agent of a file private.
    return agent?.fileName ? { ...next, isPrivate: false } : next
  })
  const [lastFilled, setLastFilled] = useState(savedDraft?.lastFilled ?? original)
  const [savedAt, setSavedAt] = useState<string | null>(savedDraft?.savedAt ?? null)
  const [saving, setSaving] = useState(false)
  const [job, setJob] = useState(jobFromLink || savedDraft?.job || '')
  const [isDrafted, setIsDrafted] = useState(savedDraft?.isDrafted ?? false)
  const [describeOpen, setDescribeOpen] = useState(!savedDraft?.isDrafted || Boolean(jobFromLink))
  const [assistance, setAssistance] = useState<'draft' | 'instructions' | null>(null)
  const [improvement, setImprovement] = useState<{ instructions: string } | null>(null)
  const busy = saving || previewPending || Boolean(assistance)
  const [error, setError] = useState<string | null>(null)
  const [storageError, setStorageError] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [channel, setChannel] = useState<AgentChannelInput | null>(null)
  const [skillsOpen, setSkillsOpen] = useState(false)
  const [servicesOpen, setServicesOpen] = useState(false)
  const [modelsOpen, setModelsOpen] = useState(false)
  const pictureInput = useRef<HTMLInputElement>(null)
  const jobInput = useRef<HTMLTextAreaElement>(null)
  const replaceDialog = useRef<HTMLDialogElement>(null)
  const active = useRef(true)
  useEffect(() => {
    active.current = true
    return () => { active.current = false }
  }, [])
  const isAdmin = account.role === 'admin'
  const becomesPrivate = Boolean(agent && !agent.isPrivate && draft.isPrivate)
  const owner = draft.ownerId === account.id ? 'you' : 'the owner'
  let privateAccessHelp = ''
  if (agent?.fileName) {
    privateAccessHelp = 'This agent comes from a file on the server, so it is for Everyone.'
  } else if (!draft.ownerId) {
    privateAccessHelp = 'Choose an owner before you make this agent private.'
  } else if (draft.channels.length) {
    privateAccessHelp = 'An agent with a channel is for Everyone. An admin removes its channels on the Channels tab.'
  }
  const usageQuery = useQuery({
    queryKey: ['agentUsage', agent?.id], queryFn: () => api.agentUsage(agent!.id), enabled: becomesPrivate,
  })
  const canEditChannels = isAdmin && !draft.isPrivate
  const roomsQuery = useQuery({
    queryKey: ['agentRooms'], queryFn: api.agentRooms, enabled: canEditChannels, retry: false,
  })
  const appsQuery = useQuery({ queryKey: ['appSettings'], queryFn: api.getAppSettings, enabled: canEditChannels })
  const guestApps = useQuery({ queryKey: ['guestApps'], queryFn: api.guestApps, enabled: canEditChannels })
  const agentsQuery = useQuery({ queryKey: ['agents'], queryFn: api.agents })
  const agents = agentsQuery.data ?? []
  const childCount = agent ? agents.filter((other) => other.parentId === agent.id).length : 0
  const parentChoices = agents
    .filter((other) => other.id !== agent?.id && !other.isPrivate && !other.parentId
      && (other.id === draft.parentId || canEditAgent(account, other)))
    .sort((left, right) => left.name.localeCompare(right.name))
  const parent = parentChoices.find((other) => other.id === draft.parentId)
  let parentHelp = ''
  if (childCount > 0) {
    parentHelp = `${childCount} ${childCount === 1 ? 'agent is' : 'agents are'} shown under ${agent?.name}, so it cannot be shown under another agent.`
  } else if (parent) {
    parentHelp = `On the Agents page, this agent is inside the row of ${parent.name}. People and workflows use it as before.`
  } else if (agentsQuery.isSuccess) {
    parentHelp = draft.parentId
      ? 'The agent in this field cannot have agents shown under it now. Choose another agent or No one.'
      : 'On the Agents page, this agent is a row of its own.'
  }
  const sessionsQueries = useQueries({
    queries: (appsQuery.data?.apps ?? []).filter((app) => app.botAccess === 'public').map((app) => ({
      queryKey: ['wahaSessions', app.name], queryFn: () => api.wahaSessions(app.name), enabled: canEditChannels,
    })),
  })
  const phoneNumbers = useQuery({
    queryKey: ['unlinkedNumbers'], queryFn: api.unlinkedNumbers, enabled: canEditChannels, retry: false,
  })
  const isTwilioDisconnected = phoneNumbers.error instanceof ApiError && phoneNumbers.error.status === 409
  const addressQueries = {
    slack: [roomsQuery],
    whatsapp: [appsQuery, agentsQuery, ...sessionsQueries],
    call: isTwilioDisconnected ? [] : [phoneNumbers],
  }
  const numbersQueries = [...addressQueries.whatsapp, ...addressQueries.call]
  const numbers = agentsQuery.isSuccess ? sessionsQueries.flatMap((query) => query.data ?? []) : []
  const phone = agent?.channels.find((entry) => entry.source === 'call')
  const addresses = {
    slack: (roomsQuery.data ?? []).map((room) => ({
      id: room.id, name: `#${room.name}`, label: `#${room.name}`,
      holder: room.agentId !== agent?.id ? room.agentName : null,
    })),
    whatsapp: numbers.flatMap(({ id, number, name, revokedAt }) => {
      if (!number || revokedAt) return []
      const holder = agents.find((other) => other.id !== agent?.id && other.channels.some((entry) => entry.connectionId === id))
      return [{ id, name: number, label: name ? `${number} · ${name}` : number, holder: holder?.name }]
    }),
    call: [
      ...(phone?.connectionId ? [{ id: phone.connectionId, name: phone.name, label: phone.name, holder: null }] : []),
      ...(phoneNumbers.isSuccess ? phoneNumbers.data : []).map(({ sid, number }) => ({ id: sid, name: number, label: number, holder: null })),
    ],
  }
  const availableSources = canEditChannels ? CHANNEL_SOURCES.filter(({ source }) =>
    !draft.channels.some((entry) => entry.source === source) && addresses[source].some((address) => !address.holder)) : []
  const sourceCount = draft.channels.length + availableSources.length
  const editing = draft.channels.find((entry) => entry.source === channel?.source)
  const isSlack = channel?.source === 'slack'
  const isPhone = channel?.source === 'call'
  const chosenApps = channel?.guestApps ?? []
  const addressId = channel && channelAddress(channel)
  const originalAddressId = editing && channelAddress(editing)
  const channelChoices = channel ? addresses[channel.source] : []
  const selectedAddress = channelChoices.find((choice) => choice.id === addressId)
  const channelQueries = channel ? addressQueries[channel.source] : []
  const failedAddressQuery = channelQueries.find((query) => query.isError)
  const hasAddressChoice = Boolean(addressId) || channelChoices.some((choice) => !choice.holder)
  const billingQuery = useQuery({
    queryKey: ['agentBilling', draft.harness, draft.model, draft.isPrivate, draft.ownerId],
    queryFn: () => api.agentBilling({ harness: draft.harness, model: draft.model, isPrivate: draft.isPrivate, ownerId: draft.ownerId }), enabled: Boolean(draft.harness && draft.model), retry: false,
  })
  // A private agent runs on its owner's plan, and a public one on the key or, with no key, on the unattended account's plan.
  const billings: Billing[] = draft.isPrivate ? ['subscription', 'api_key'] : ['api_key', 'subscription']
  const modelChoices = harnesses.flatMap(({ name, billingOptions }) => {
    const models = billings.filter((billing) => billingOptions.includes(billing)).map((billing) => catalog.modelsOf(name, billing)).find((list) => list.length) ?? []
    return models.map((model) => ({
      ...model, harness: name, harnessLabel: harnessLabel(name),
      harnessDescription: name === 'opencode' ? 'Any provider, on an API key' : `${model.providerLabel} models`,
    }))
  })
  const billingChoices = [...new Map(modelChoices.map((choice) => [`${choice.harness}/${choice.provider}`, choice])).values()]
  const billingQueries = useQueries({ queries: billingChoices.map((choice) => ({
    queryKey: ['agentModelBilling', choice.harness, choice.provider, draft.isPrivate, draft.ownerId],
    queryFn: () => api.agentBilling({ harness: choice.harness, model: choice.id, isPrivate: draft.isPrivate, ownerId: draft.ownerId }),
    enabled: modelsOpen, retry: false, staleTime: 30_000,
  })) })
  const checkedChoices = modelChoices.map((choice) => {
    const billing = billingQueries[billingChoices.findIndex((entry) => entry.harness === choice.harness && entry.provider === choice.provider)]!
    return { ...choice, enabled: billing.isSuccess, isRefused: billing.isError, unavailableReason: billing.error?.message ?? 'Checking who pays…' }
  })
  // Keep the current pick, because the trigger names it. When no model can run, keep them all, so that each one says why.
  const choices = checkedChoices.some((choice) => choice.enabled)
    ? checkedChoices.filter((choice) => !choice.isRefused || (choice.harness === draft.harness && choice.id === draft.model))
    : checkedChoices
  const hiddenReasons = [...new Set(checkedChoices.filter((choice) => !choices.includes(choice)).map((choice) => `${choice.providerLabel} models on ${choice.harnessLabel}: ${choice.unavailableReason}`))]
  const skills = collections.flatMap((collection) => collection.skills).filter((skill) => skill.enabled)
  const changedFields = changedFieldsOf(original, draft)

  function tab(name: string) {
    const params = new URLSearchParams(search)
    params.set('tab', name)
    return `${location}?${params}`
  }

  function channelName(entry: AgentChannelInput) {
    const id = channelAddress(entry)
    const saved = agent?.channels.find((item) => item.source === entry.source && channelAddress(item) === id)
    return saved?.name ?? addresses[entry.source].find((address) => address.id === id)?.name ?? id
  }

  function storeDraft(next: AgentDraft, nextJob = job, drafted = isDrafted, filled = lastFilled) {
    try {
      if (JSON.stringify(next) === JSON.stringify(original) && !nextJob && !drafted) {
        localStorage.removeItem(storageKey)
        setSavedAt(null)
      } else {
        const savedAt = new Date().toISOString()
        localStorage.setItem(storageKey, JSON.stringify({ original, draft: next, savedAt, job: nextJob, isDrafted: drafted, lastFilled: filled }))
        setSavedAt(savedAt)
      }
      setStorageError(false)
    } catch {
      setStorageError(true)
    }
  }

  function storePreview(agentId: string) {
    try {
      localStorage.setItem(`${storageKey}:preview`, agentId)
      setPreview({ agentId, stored: true })
    } catch {
      setPreview({ agentId, stored: false })
    }
  }

  function change(values: Partial<AgentDraft>) {
    const next = { ...draft, ...values }
    setDraft(next)
    storeDraft(next)
  }

  async function discard() {
    setSaving(true)
    setError(null)
    try {
      if (!agent && preview.agentId) await chatApi.deletePreview(preview.agentId)
      setDraft(original)
      setJob('')
      setIsDrafted(false)
      setLastFilled(original)
      setImprovement(null)
      storeDraft(original, '', false)
      if (!agent) {
        try { localStorage.removeItem(`${storageKey}:preview`) } catch { setStorageError(true) }
        navigate('/agents')
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setSaving(false)
    }
  }

  function describe(value: string) {
    setJob(value)
    storeDraft(draft, value)
    if (jobFromLink) navigate('/agents/new', { replace: true })
  }

  async function fillForm() {
    if (jobFromLink) {
      storeDraft(draft)
      navigate('/agents/new', { replace: true })
    }
    setAssistance('draft')
    setError(null)
    try {
      const { name, description, instructions, skills, services, harness, model, isPrivate } = await api.agentFromPrompt(job, { harness: draft.harness, model: draft.model, isPrivate: draft.isPrivate })
      if (!active.current) return
      const next = { ...draft, name, description, instructions, skills, services, harness, model, isPrivate }
      setDraft(next)
      setLastFilled(next)
      setIsDrafted(true)
      setDescribeOpen(false)
      setImprovement(null)
      storeDraft(next, job, true, next)
    } catch (caught) {
      if (active.current) setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      if (active.current) setAssistance(null)
    }
  }

  async function improveInstructions() {
    setAssistance('instructions')
    setError(null)
    try {
      const suggestion = await api.improveAgentInstructions(draft.instructions)
      if (active.current) setImprovement(suggestion)
    } catch (caught) {
      if (active.current) setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      if (active.current) setAssistance(null)
    }
  }

  async function uploadPicture(file: File) {
    if (!PICTURE_TYPES.includes(file.type)) {
      setError(`${file.name} is not a png, jpg or gif image. Choose one of these types.`)
      return
    }
    setSaving(true)
    setError(null)
    try {
      change({ picture: await api.upload('core', file) })
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setSaving(false)
    }
  }

  async function save(event: FormEvent) {
    event.preventDefault()
    setSaving(true)
    setError(null)
    try {
      const { ownerId, ...input } = { ...draft, picture: draft.picture?.id ?? null }
      const values = { ...input, ownerId }
      const saved = agent ? await api.updateAgent(agent.id, Object.fromEntries(changedFields.map((field) => [field, values[field]]))) : await api.createAgent(input)
      if (!agent && preview.agentId) void chatApi.deletePreview(preview.agentId).catch(() => {})
      storeDraft(original, '', false)
      if (!agent) {
        try { localStorage.removeItem(`${storageKey}:preview`) } catch { setStorageError(true) }
      }
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['agents'] }),
        queryClient.invalidateQueries({ queryKey: ['agents', saved.id] }),
        queryClient.invalidateQueries({ queryKey: ['agentSchedules', saved.id] }),
        queryClient.invalidateQueries({ queryKey: ['agentUsage', saved.id] }),
        queryClient.invalidateQueries({ queryKey: ['agentRooms'] }),
        queryClient.invalidateQueries({ queryKey: ['unlinkedNumbers'] }),
      ])
      navigate(canTalkToAgent(account, saved) ? `/agents/${saved.id}${agent ? '' : '?created=1'}` : '/agents')
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setSaving(false)
    }
  }
  return (<>
    <Page inset className="agent-editor-page">
      <Link className="agents-crumb" href={agent ? `/agents/${agent.id}` : '/agents'}><ArrowLeft size={16} aria-hidden="true" />{agent?.name ?? 'Agents'}</Link>
      <div className="agents-title">
        <h1>{agent ? `Edit ${agent.name}` : 'New agent'}</h1>
        <span className="druks-badge druks-badge--tinted">{draft.isPrivate ? <Lock size={16} aria-hidden="true" /> : <Users size={16} aria-hidden="true" />}{draft.isPrivate ? `Only ${owner}` : 'Everyone'}</span>
        {!agent && isDrafted && isAgentTab && <>
          <span className="druks-badge druks-badge--accent druks-badge--tinted"><Sparkles size={14} aria-hidden="true" />Drafted from your description</span>
          <button type="button" className="druks-action-link" disabled={busy} onClick={() => { setDescribeOpen(true); requestAnimationFrame(() => jobInput.current?.focus()) }}>Change the description</button>
        </>}
      </div>
      <nav className="druks-tabs agents-tabs" aria-label="Edit agent">
        <Link className="druks-tab" href={tab('agent')} aria-current={isAgentTab ? 'page' : undefined}>Agent</Link>
        <Link className="druks-tab" href={tab('skills')} aria-current={tabName === 'skills' ? 'page' : undefined}>Skills and services</Link>
        <Link className="druks-tab" href={tab('channels')} aria-current={tabName === 'channels' ? 'page' : undefined}>Channels</Link>
      </nav>
      <div className="agents-editor">
      <form className="agents-form" id="agent-editor" aria-label={agent ? 'Edit agent' : 'New agent'} onSubmit={(event) => void save(event)}>
        {isAgentTab && <>
        {!agent && describeOpen && <DescribeJob job={job} inputRef={jobInput} disabled={busy} isFilling={assistance === 'draft'} onDescribe={describe} onFill={() => {
          const fields = ['name', 'description', 'instructions', 'skills', 'services', 'harness', 'model', 'isPrivate'] as const
          if (fields.some((field) => JSON.stringify(draft[field]) !== JSON.stringify(lastFilled[field]))) replaceDialog.current!.showModal()
          else void fillForm()
        }} />}
        <section className="druks-panel agents-section" aria-labelledby="s-who">
          <div className="druks-section-header agents-section-head"><div><h2 id="s-who">Who it is</h2><p>People pick an agent by its name, in Chat and in Slack.</p></div></div>
          <div className="agents-identity">
            <div className="agents-picture">
              <button type="button" className="druks-avatar druks-avatar--large druks-avatar--upload" aria-label="Upload a picture" disabled={busy} onClick={() => pictureInput.current!.click()}>
                {draft.picture ? <img src={draft.picture.url} alt="" /> : <span aria-hidden="true">{initials(draft.name) || <Image size={24} />}</span>}
                <span className="druks-avatar__badge" aria-hidden="true"><Upload /></span>
              </button>
              <input ref={pictureInput} hidden type="file" aria-label="Picture" accept={PICTURE_TYPES.join(',')} disabled={busy} onChange={(event) => {
                const file = event.target.files?.[0]
                if (file) void uploadPicture(file)
                event.target.value = ''
              }} />
              {draft.picture && <Button variant="quiet" size="compact" onClick={() => change({ picture: null })} disabled={busy}>Remove picture</Button>}
            </div>
            <div className="agents-identity-fields">
              <div className="druks-field-group agents-field"><label htmlFor="agent-name">Name</label><span className="druks-field"><input id="agent-name" required value={draft.name} placeholder="For example: Security engineer" disabled={busy} onChange={(event) => change({ name: event.target.value })} /></span></div>
              <div className="druks-field-group agents-field"><label htmlFor="agent-description">Description</label><span className="druks-field"><input id="agent-description" value={draft.description} placeholder="What it does, in one line" disabled={busy} onChange={(event) => change({ description: event.target.value })} /></span>
                <span className="druks-field-help">{draft.description ? 'One line on what it does, so people know when to pick it. This is how Chat lists it:' : 'One line on what it does, so people know when to pick it in Chat and Slack.'}</span>
                {draft.description && <span className="agents-listing" aria-hidden="true"><span className="druks-avatar druks-avatar--small">{draft.picture ? <img src={draft.picture.url} alt="" /> : initials(draft.name) || <Image size={14} />}</span><strong>{draft.name}</strong><span>{draft.description}</span></span>}
              </div>
              <div className="druks-field-group agents-field">
                <label htmlFor="agent-parent">Shown under <span className="agents-optional">· optional</span></label>
                <Select
                  id="agent-parent" aria-describedby="agent-parent-help"
                  value={draft.parentId ?? ''} disabled={busy || childCount > 0 || !agentsQuery.isSuccess}
                  onChange={(event) => change({ parentId: event.target.value || null })}
                >
                  <option value="">No one</option>
                  {agentsQuery.isSuccess && draft.parentId && !parent && (
                    <option value={draft.parentId}>{agents.find((other) => other.id === draft.parentId)?.name ?? 'Not available now'}</option>
                  )}
                  {parentChoices.map((other) => (
                    <option key={other.id} value={other.id} disabled={!canEditAgent(account, other)}>{other.name}</option>
                  ))}
                </Select>
                <span className="druks-field-help" id="agent-parent-help">{parentHelp}</span>
                {agentsQuery.isError && <span role="alert">Could not load agents. <Button size="compact" onClick={() => void agentsQuery.refetch()}>Try again</Button></span>}
              </div>
            </div>
          </div>
        </section>
        <section className="druks-panel agents-section" aria-labelledby="s-access">
          <div className="druks-section-header agents-section-head"><div><h2 id="s-access">Who can use it</h2><p>This also decides who pays for its runs.</p></div></div>
          <fieldset className="agents-choices" disabled={busy}>
            <legend className="mcp-sr-only">Who can use it</legend>
            <label className="druks-choice-card">
              <input type="radio" name="access" value="private" checked={draft.isPrivate} disabled={Boolean(privateAccessHelp)} aria-describedby={privateAccessHelp ? 'agent-access-help' : undefined} onChange={() => change({ isPrivate: true })} />
              <Lock aria-hidden="true" />
              <span className="druks-choice-card__title">Only {draft.ownerId === account.id ? 'you' : 'the owner'}</span>
              <span className="druks-choice-card__text">{draft.ownerId === account.id ? 'Only you can see it. It runs on your own Claude or ChatGPT plan, or on the shared API key for a tool that takes no plan.' : "Only the owner can see it. It runs on the owner's Claude or ChatGPT plan, or on the shared API key for a tool that takes no plan."}</span>
            </label>
            <label className="druks-choice-card">
              <input type="radio" name="access" value="everyone" checked={!draft.isPrivate} onChange={() => change({ isPrivate: false })} />
              <Users aria-hidden="true" />
              <span className="druks-choice-card__title">Everyone</span>
              <span className="druks-choice-card__text">Everyone can find it and chat with it, in Druks and in Slack. It runs on the shared API key.</span>
            </label>
          </fieldset>
          {privateAccessHelp && <p className="druks-field-help" id="agent-access-help">{privateAccessHelp}</p>}
          {becomesPrivate && draft.ownerId && <AccessWarning usage={usageQuery} billing={billingQuery} ownerId={draft.ownerId} account={account} />}
          {agent && (
            <div className="druks-field-group agents-field">
              <label htmlFor="agent-owner">Owner</label>
              {isAdmin ? (
                <Select id="agent-owner" value={draft.ownerId ?? ''} disabled={busy} onChange={(event) => change({ ownerId: event.target.value || null })}>
                  {!draft.isPrivate && <option value="">No owner</option>}
                  {accounts.map((entry) => <option key={entry.id} value={entry.id}>{entry.username}{entry.id === account.id ? ' (you)' : ''}</option>)}
                </Select>
              ) : <output id="agent-owner">{accounts.find((entry) => entry.id === draft.ownerId)?.username}</output>}
              <span className="druks-field-help">{draft.isPrivate ? 'Only the owner can change this agent.' : draft.ownerId ? 'The owner and the admins can change this agent.' : 'Only admins can change this agent.'} Only an admin can change the owner.</span>
            </div>
          )}
        </section>
        <section className="druks-panel agents-section" aria-labelledby="s-runs">
          <div className="druks-section-header agents-section-head"><div><h2 id="s-runs">What it runs on</h2><p>Each model sits under the tool that runs it.</p></div></div>
          <div className="druks-field-group agents-field">
            <span className="druks-control-label">Model</span>
            <ModelChooser
              value={draft.model || null}
              harness={draft.harness}
              groupBy="harness"
              choices={choices}
              displayValue={draft.model || 'Choose a model'}
              label="Model"
              disabled={busy}
              onOpenChange={setModelsOpen}
              onPick={(model, harness) => { if (model && harness) change({ model, harness }) }}
              onAddProvider={() => navigate('/settings/providers')}
            />
          </div>
          {draft.model && (
            <p className="agents-note" role="status">
              <Info size={16} aria-hidden="true" />
              <span>
                {billingQuery.error?.message ?? (billingQuery.data ? billingText(billingQuery.data, draft.isPrivate, account.id, becomesPrivate) : 'Checking who pays…')}
                {billingQuery.isError && <Button size="compact" onClick={() => void billingQuery.refetch()}>Try again</Button>}
              </span>
            </p>
          )}
          {hiddenReasons.map((reason) => (
            <p className="agents-note" role="status" key={reason}>
              <Info size={16} aria-hidden="true" />
              <span>{reason}</span>
            </p>
          ))}
          <div className="druks-field-group agents-field">
            <label htmlFor="agent-effort">Effort</label>
            <Select id="agent-effort" value={draft.effort ?? ''} disabled={busy} onChange={(event) => change({ effort: (event.target.value || null) as AgentEffort | null })}>
              <option value="">default · {defaultEffort}</option>
              {ALLOWED_EFFORTS.map((effort) => <option key={effort} value={effort}>{effort}</option>)}
            </Select>
          </div>
        </section>
        <section className="druks-panel agents-section" aria-labelledby="s-instructions">
          <div className="druks-section-header agents-section-head"><div><h2 id="s-instructions">Instructions</h2><p>The agent reads these before every message.</p></div><Button size="compact" disabled={busy || Boolean(improvement) || !draft.instructions.trim()} onClick={() => void improveInstructions()}><Sparkles size={16} aria-hidden="true" />{assistance === 'instructions' ? 'Improving instructions…' : 'Improve with AI'}</Button></div>
          <MarkdownEditor
            id="agent-instructions"
            field={{ name: 'instructions', label: 'Instructions', placeholder: 'Say the area the agent works in, how it works, and what it must never do.', rows: 17, isRequired: false }}
            value={draft.instructions}
            onChange={(_, instructions) => change({ instructions })}
            describedBy="agent-instructions-help"
            isInvalid={false}
            disabled={busy || Boolean(improvement)}
            toolbar
          />
          <div className="agents-md-foot" id="agent-instructions-help"><span>Type # for a heading or - for a list. Druks keeps it as Markdown.</span><span>{draft.instructions.length} characters</span></div>
          {improvement && <InstructionDiff instructions={draft.instructions} improved={improvement.instructions} disabled={busy} onDiscard={() => setImprovement(null)} onAccept={() => { change({ instructions: improvement.instructions }); setImprovement(null) }} />}
        </section>
        {agent && <section className="druks-panel agents-danger" aria-labelledby="s-delete"><div><h2 id="s-delete">Delete this agent</h2><p>Its runs and schedules stop, and its conversations are deleted.</p></div><Button variant="danger" disabled={busy} onClick={() => setDeleting(true)}>Delete agent</Button></section>}
        </>}
        {tabName === 'skills' && <>
        <section className="druks-panel agents-section" aria-labelledby="s-skills">
          <div className="druks-section-header agents-section-head"><div><h2 id="s-skills">Skills <span className="agents-count">· {draft.skills.length} of {skills.length}</span></h2><p>Know-how the agent loads when a task needs it.</p></div><Button size="compact" onClick={() => setSkillsOpen(true)} disabled={busy}><Plus size={16} aria-hidden="true" />Add skills</Button></div>
          {draft.skills.length ? (
            <ul className="agents-skill-list">
              {draft.skills.map((name) => (
                <li className="agents-skill" key={name}>
                  <BookOpen size={16} aria-hidden="true" />
                  <span className="agents-skill-text">
                    <code>{name}</code>
                    <span>{skills.find((skill) => skill.name === name)?.description ?? SKILL_NOT_ENABLED}</span>
                  </span>
                  <Button variant="quiet" size="compact" iconOnly aria-label={`Remove ${name}`} title="Remove" disabled={busy} onClick={() => change({ skills: draft.skills.filter((skill) => skill !== name) })}>
                    <X size={16} aria-hidden="true" />
                  </Button>
                </li>
              ))}
            </ul>
          ) : <p className="agents-skill-empty">{agent ? 'No skills yet. Add some.' : 'No skills yet. Add some, or let Druks pick them from your description.'}</p>}
          <span className="druks-field-help">An admin adds more skills in Settings → Skills.</span>
        </section>
        <section className="druks-panel agents-section" aria-labelledby="s-services">
          <div className="druks-section-header agents-section-head"><div><h2 id="s-services">Services <span className="agents-count">· {draft.services.length} of {services.length}</span></h2><p>The agent reaches these services, and no other, with the sign-in of the person it works for.</p></div><Button size="compact" onClick={() => setServicesOpen(true)} disabled={busy}><Plus size={16} aria-hidden="true" />Add services</Button></div>
          {draft.services.length ? (
            <ul className="agents-skill-list">
              {draft.services.map((name) => {
                const service = services.find((entry) => entry.name === name)
                return (
                  <li className="agents-skill" key={name}>
                    <Plug size={16} aria-hidden="true" />
                    <span className="agents-skill-text">
                      <strong>{service?.title ?? name}</strong>
                      <span>{service ? serviceSignIn(service) : 'Not available now. Remove it to save.'}</span>
                    </span>
                    <Button variant="quiet" size="compact" iconOnly aria-label={`Remove ${service?.title ?? name}`} title="Remove" disabled={busy} onClick={() => change({ services: draft.services.filter((entry) => entry !== name) })}>
                      <X size={16} aria-hidden="true" />
                    </Button>
                  </li>
                )
              })}
            </ul>
          ) : <p className="agents-skill-empty">{agent ? 'No services yet. The agent reaches none.' : 'No services yet. Add some, or let Druks pick them from your description.'}</p>}
          <span className="druks-field-help">Each person connects a service of their own in Settings → Connections, or in Settings → MCP.</span>
        </section>
        </>}
        {tabName === 'channels' && (
          <section className="druks-panel agents-section" aria-labelledby="s-channels">
            <div className="druks-section-header agents-section-head">
              <div>
                <h2 id="s-channels">Channels <span className="agents-count">· {draft.channels.length}{isAdmin && sourceCount > 0 && ` of ${sourceCount}`}</span></h2>
                <p>Where people reach this agent outside Druks. Each channel adds its own instructions to the agent's.</p>
              </div>
              {availableSources.length > 0 && (
                <Button size="compact" disabled={busy} onClick={() => setChannel({ source: availableSources[0]!.source, roomId: null, connectionId: null, instructions: '' })}>
                  <Plus size={16} aria-hidden="true" />Add channel
                </Button>
              )}
            </div>
            {draft.isPrivate ? (
              <p className="agents-note">Only {owner} can use this agent, so it has no channels. To add one, choose Everyone on the Agent tab.</p>
            ) : draft.channels.length ? (
              <ul className="agents-channels">
                {CHANNEL_SOURCES.map(({ source, name, icon: Icon, address, answers }) => {
                  const entry = draft.channels.find((item) => item.source === source)
                  if (!entry) return null
                  const hasAddress = Boolean(channelAddress(entry))
                  const action = hasAddress ? 'Edit' : `Select ${address}`
                  const titles = (entry.guestApps ?? []).map((name) =>
                    guestApps.data?.find((app) => app.name === name)?.title ?? appLabel(name))
                  const apps = new Intl.ListFormat('en-GB').format(titles)
                  return (
                    <li key={source}>
                      <Icon size={18} aria-hidden="true" />
                      <div>
                        <p><strong>{name}</strong> {hasAddress ? channelName(entry) : `Needs ${address}`}</p>
                        {hasAddress
                          ? <p>{answers}{source !== 'slack' && ` A guest can use ${apps || 'no app'}.`}{source === 'whatsapp' && BOT_TOOLS_NOTE}</p>
                          : apps && <p>A guest can use {apps} after an admin saves a number.</p>}
                        <p>{entry.instructions ? `“${entry.instructions}”` : 'No instructions for this channel.'}</p>
                      </div>
                      {isAdmin && (
                        <Button variant="quiet" size="compact" disabled={busy} onClick={() => setChannel(entry)}
                          aria-label={hasAddress ? `Edit ${name}` : source === 'slack' ? action : `${action} for ${name}`}>
                          {action}
                        </Button>
                      )}
                    </li>
                  )
                })}
              </ul>
            ) : <p className="agents-note">People reach this agent in Druks only.</p>}
            {canEditChannels && !availableSources.length && !draft.channels.length && roomsQuery.isSuccess && numbersQueries.every((query) => query.isSuccess) && (
              <p className="agents-note">No channel is free. Invite the bot to a Slack channel, link a WhatsApp number to a public Bot, or connect Twilio with a free phone number.</p>
            )}
            {canEditChannels && roomsQuery.isError && <span role="alert">Could not load Slack channels. <Button size="compact" onClick={() => void roomsQuery.refetch()}>Try again</Button></span>}
            {canEditChannels && numbersQueries.some((query) => query.isError) && <span role="alert">Could not load numbers. <Button size="compact" onClick={() => numbersQueries.forEach((query) => void query.refetch())}>Try again</Button></span>}
            <span className="druks-field-help">An admin adds and changes channels.</span>
          </section>
        )}
      </form>
      <AgentPreview agent={agent} draft={draft} account={account} previewAgentId={preview.agentId} previewStored={preview.stored} disabled={saving} onPendingChange={setPreviewPending} onPreviewAgentId={storePreview} billing={billingQuery.data} billingError={billingQuery.error?.message ?? ''} />
      </div>
      <dialog ref={replaceDialog} className="druks-dialog agents-dialog agents-dialog--small" role="alertdialog" aria-labelledby="replace-draft-title">
        <div className="agents-dialog-body"><p id="replace-draft-title">Replace your edits with a new draft?</p></div>
        <footer className="agents-dialog-foot"><Button autoFocus onClick={() => replaceDialog.current!.close()}>Keep my changes</Button><Button variant="primary" onClick={() => { replaceDialog.current!.close(); void fillForm() }}>Replace</Button></footer>
      </dialog>
      {deleting && agent && <AgentDeleteDialog agent={agent} account={account} onClose={() => setDeleting(false)} onDeleted={() => navigate('/agents')} />}
      {channel && (
        <Dialog
          title={editing ? CHANNEL_SOURCES.find(({ source }) => source === editing.source)!.edit : 'Add a channel'}
          description={isPhone ? `Anyone who calls this number talks to ${draft.name || 'this agent'}.` : undefined}
          submit={editing ? 'Done' : 'Add channel'}
          busy={busy}
          disabled={!addressId || (selectedAddress ? Boolean(selectedAddress.holder) : addressId !== originalAddressId)}
          onClose={() => setChannel(null)}
          onSubmit={() => {
            const others = draft.channels.filter((entry) => entry.source !== channel.source)
            change({ channels: [...others, channel].sort((a, b) => a.source.localeCompare(b.source)) })
            setChannel(null)
          }}
          extra={editing && (
            <button type="button" className="druks-button druks-button--quiet druks-button--danger druks-button--compact" onClick={() => {
              change({ channels: draft.channels.filter((entry) => entry.source !== channel.source) })
              setChannel(null)
            }}>Remove channel</button>
          )}
        >
          {!editing && (
            <div className="druks-field-group agents-field">
              <label htmlFor="agent-source">Channel</label>
              <Select id="agent-source" value={channel.source} onChange={(event) => setChannel({
                source: event.target.value as AgentChannelInput['source'], roomId: null, connectionId: null, instructions: channel.instructions,
              })}>
                {availableSources.map(({ source, name }) => <option key={source} value={source}>{name}</option>)}
              </Select>
            </div>
          )}
          <div className="druks-field-group agents-field">
            <label htmlFor="agent-address">{isSlack ? 'Slack channel' : 'Number'}</label>
            <Select id="agent-address" value={addressId ?? ''} onChange={(event) => {
              const id = event.target.value
              const isFreeNumber = isPhone && id !== phone?.connectionId
              setChannel({
                ...channel, roomId: isSlack ? id : null, connectionId: isSlack || isFreeNumber ? null : id,
                sid: isFreeNumber ? id : undefined,
              })
            }}>
              <option value="" disabled>{isSlack ? 'Choose a Slack channel' : 'Choose a number'}</option>
              {editing && originalAddressId && !channelChoices.some((choice) => choice.id === originalAddressId) && (
                <option value={originalAddressId}>{channelName(editing)}</option>
              )}
              {channelChoices.map(({ id, label, holder }) => (
                <option key={id} value={id} disabled={Boolean(holder)}>{label}{holder && ` · ${holder} answers there`}</option>
              ))}
            </Select>
            {!hasAddressChoice && failedAddressQuery && (
              <span role="alert">Could not load {isSlack ? 'Slack channels' : 'numbers'}. <Button size="compact" onClick={() => void failedAddressQuery.refetch()}>Try again</Button></span>
            )}
            {!hasAddressChoice && channelQueries.every((query) => query.isSuccess) && (
              <span className="druks-field-help" role="status">{CHANNEL_SOURCES.find(({ source }) => source === channel.source)!.noneFree}</span>
            )}
            {hasAddressChoice && <span className="druks-field-help">{isSlack
              ? 'In this channel, a message to @Druks that names no other agent goes to this agent.'
              : isPhone ? `On this number, ${draft.name || 'this agent'} works as the number's own account: no sign-ins, and a guest sees only their own rows.`
              : "Each person who writes to this public Bot's number talks to this agent."}</span>}
          </div>
          <div className="druks-field-group agents-field">
            <label htmlFor="agent-channel-instructions">Instructions for this channel <span className="agents-optional">· optional</span></label>
            <span className="druks-field"><textarea id="agent-channel-instructions" rows={3} value={channel.instructions} onChange={(event) => setChannel({ ...channel, instructions: event.target.value })} /></span>
            <span className="druks-field-help">{isPhone
              ? "A voice model speaks on a call. It reads the agent's instructions and these."
              : 'The agent reads these after its own instructions, only on this channel.'}</span>
          </div>
          {!isSlack && (
            <section className="agents-pick-group" role="group" aria-labelledby="guest-apps">
              <h3><span id="guest-apps">Apps a guest can use</span>{guestApps.data && <span>{chosenApps.length} of {guestApps.data.length}</span>}</h3>
              {guestApps.isPending && <p role="status">Loading apps…</p>}
              {guestApps.isError && <p role="alert">Could not load apps. <Button size="compact" onClick={() => void guestApps.refetch()}>Try again</Button></p>}
              {guestApps.data?.length === 0 && <p role="status">No app has a record for guests.</p>}
              {guestApps.data?.map((app) => (
                <label className="agents-pick" key={app.name}>
                  <input
                    className="druks-checkbox"
                    type="checkbox"
                    checked={chosenApps.includes(app.name)}
                    onChange={(event) => {
                      const names = event.target.checked ? [...chosenApps, app.name] : chosenApps.filter((name) => name !== app.name)
                      setChannel({ ...channel, guestApps: names })
                    }}
                  />
                  <strong>{app.title}</strong>
                  <span>{appsQuery.data?.apps.find((entry) => entry.name === app.name)?.description}</span>
                </label>
              ))}
              <span className="druks-field-help">{chosenApps.length
                ? `A guest reaches ${chosenApps.length} ${chosenApps.length === 1 ? 'app' : 'apps'}, and no other.`
                : 'A guest reaches no app.'}{channel.source === 'whatsapp' && BOT_TOOLS_NOTE}</span>
            </section>
          )}
        </Dialog>
      )}
      {servicesOpen && <ServicesDialog services={services} chosen={draft.services} name={draft.name || 'The agent'} onChange={(chosen) => change({ services: chosen })} onClose={() => setServicesOpen(false)} />}
      {skillsOpen && <SkillsDialog collections={collections} chosen={draft.skills} name={draft.name || 'The agent'} onChange={(skills) => change({ skills })} onClose={() => setSkillsOpen(false)} />}
    </Page>
    {/* Outside the page's scroll, so that the bar never covers the form. */}
    <div className="settings-save-bar agents-save-bar">
      <div className="agents-save-state" aria-live="polite">
        <span>{agent ? changedFields.length ? `Unsaved ${changedFields.length === 1 ? 'change' : 'changes'}: ${changedFields.map((field) => FIELD_LABELS[field]).join(', ')}` : 'No unsaved changes' : savedAt ? `Draft saved at ${clockTime(savedAt)}` : 'A name and a model are enough to create it'}</span>
        {storageError && <span>The browser could not keep this draft. Save before you reload.</span>}
        {error && <span className="mcp-error" role="alert">{error}</span>}
      </div>
      <div>
        <Button disabled={busy} onClick={() => void discard()}>{agent ? 'Discard' : savedAt ? 'Discard draft' : 'Cancel'}</Button>
        <Button variant="primary" type="submit" form="agent-editor" disabled={busy || !draft.name.trim() || !draft.model || (becomesPrivate && !usageQuery.isSuccess) || Boolean(agent && !changedFields.length)}>
          {saving ? 'Saving…' : agent ? 'Save changes' : 'Create agent'}
        </Button>
      </div>
    </div>
  </>)
}

function DescribeJob({ job, inputRef, disabled, isFilling, onDescribe, onFill }: {
  job: string; inputRef: RefObject<HTMLTextAreaElement | null>; disabled: boolean; isFilling: boolean
  onDescribe: (job: string) => void; onFill: () => void
}) {
  const [, navigate] = useLocation()
  const [copyOpen, setCopyOpen] = useState(false)
  const copiesQuery = useQuery({ queryKey: ['agents'], queryFn: api.agents, enabled: copyOpen })
  return (
    <section className="druks-panel agents-section agents-describe" aria-labelledby="s-describe">
      <div className="druks-section-header agents-section-head"><div><h2 id="s-describe">Describe the job</h2><p>Druks fills in the form below. You check it, try it, then save.</p></div></div>
      <span className="druks-field"><textarea ref={inputRef} aria-labelledby="s-describe" rows={3} value={job} disabled={disabled} placeholder="For example: review our pull requests for security problems, and post what you find in #security." onChange={(event) => onDescribe(event.target.value)} /></span>
      <div className="agents-describe-actions">
        <Button variant="primary" size="compact" disabled={disabled || !job.trim()} onClick={onFill}><Sparkles size={16} aria-hidden="true" />{isFilling ? 'Filling in the form…' : 'Fill in the form'}</Button>
        <span className="agents-examples">Or: {agentExamples.filter((example) => example.description !== job).map((example) => <Button key={example.label} size="compact" disabled={disabled} onClick={() => { onDescribe(example.description); inputRef.current!.focus() }}>{example.label}</Button>)}</span>
        <button type="button" className="druks-action-link" disabled={disabled} onClick={() => setCopyOpen(!copyOpen)}>Copy an existing agent</button>
      </div>
      {copyOpen && <div className="druks-field-group">
        <label htmlFor="agent-copy">Copy an existing agent</label>
        {copiesQuery.isPending && <p role="status">Loading agents…</p>}
        {copiesQuery.isError && <p role="alert">Could not load agents. <Button size="compact" onClick={() => void copiesQuery.refetch()}>Try again</Button></p>}
        {copiesQuery.isSuccess && <Select id="agent-copy" value="" disabled={disabled} onChange={(event) => { if (event.target.value) navigate(`/agents/new?duplicate=${encodeURIComponent(event.target.value)}`) }}>
          <option value="">{copiesQuery.data.length ? 'Choose an agent' : 'No agents to copy'}</option>
          {copiesQuery.data.map((source) => <option key={source.id} value={source.id}>{source.name}</option>)}
        </Select>}
      </div>}
    </section>
  )
}

function InstructionDiff({ instructions, improved, disabled, onAccept, onDiscard }: {
  instructions: string; improved: string; disabled: boolean
  onAccept: () => void; onDiscard: () => void
}) {
  const lines = useMemo(() => {
    if (improved === instructions) return []
    const before = instructions.split('\n')
    const after = improved.split('\n')
    // shared[beforeIndex][afterIndex] counts the lines that the two texts keep in order from those lines on.
    const shared = Array.from({ length: before.length + 1 }, () => new Array<number>(after.length + 1).fill(0))
    for (let beforeIndex = before.length - 1; beforeIndex >= 0; beforeIndex -= 1) {
      for (let afterIndex = after.length - 1; afterIndex >= 0; afterIndex -= 1) {
        shared[beforeIndex]![afterIndex] = before[beforeIndex] === after[afterIndex]
          ? shared[beforeIndex + 1]![afterIndex + 1]! + 1
          : Math.max(shared[beforeIndex + 1]![afterIndex]!, shared[beforeIndex]![afterIndex + 1]!)
      }
    }
    const changes: { prefix: string; text: string }[] = []
    let beforeIndex = 0
    let afterIndex = 0
    while (beforeIndex < before.length || afterIndex < after.length) {
      if (beforeIndex < before.length && afterIndex < after.length && before[beforeIndex] === after[afterIndex]) {
        changes.push({ prefix: ' ', text: before[beforeIndex]! })
        beforeIndex += 1
        afterIndex += 1
      } else if (beforeIndex < before.length && (afterIndex === after.length || shared[beforeIndex + 1]![afterIndex]! >= shared[beforeIndex]![afterIndex + 1]!)) {
        changes.push({ prefix: '−', text: before[beforeIndex]! })
        beforeIndex += 1
      } else {
        changes.push({ prefix: '+', text: after[afterIndex]! })
        afterIndex += 1
      }
    }
    return changes
  }, [instructions, improved])
  return (
    <section className="agents-diff" aria-labelledby="instructions-diff-title">
      <h3 id="instructions-diff-title">Review the changes</h3>
      {lines.length ? <><p>− Removed lines. + Added lines.</p><pre tabIndex={0}>{lines.map((line) => `${line.prefix}${line.text}`).join('\n')}</pre></> : <p>No changes suggested.</p>}
      <div className="agents-describe-actions"><Button disabled={disabled} onClick={onDiscard}>Discard changes</Button><Button variant="primary" disabled={disabled || !lines.length} onClick={onAccept}>Accept changes</Button></div>
    </section>
  )
}

function AccessWarning({ usage, billing, ownerId, account }: {
  usage: UseQueryResult<AgentUsage>; billing: UseQueryResult<AgentBilling>; ownerId: string; account: Account
}) {
  const otherSchedules = (usage.data?.schedules ?? []).filter((entry) => entry.account.id !== ownerId)
  const coworkers = [...(usage.data?.conversations ?? []), ...otherSchedules].flatMap(({ account }) =>
    account && account.id !== ownerId ? [account] : [])
  const affectedAccounts = [...new Map(coworkers.map((person) => [person.id, person])).values()]
  return (
    <div className="druks-callout druks-callout--warning agents-callout" role="status">
      <TriangleAlert size={20} aria-hidden="true" />
      <div>
        <strong>What changes when only {ownerId === account.id ? 'you' : 'the owner'} can use it</strong>
        {usage.isPending && <p>Loading the accounts and schedules…</p>}
        {usage.isError && <p role="alert">Could not load the access warning. <Button size="compact" onClick={() => void usage.refetch()}>Try again</Button></p>}
        {usage.data && (
          <ul>
            <li>{affectedAccounts.length ? <>{affectedAccounts.length} {affectedAccounts.length === 1 ? 'coworker who uses it loses' : 'coworkers who use it lose'} it, in Druks and in Slack. <span>({affectedAccounts.map((entry) => entry.username).join(', ')})</span></> : 'No coworker has conversations or schedules with this agent.'}</li>
            {otherSchedules.map((schedule) => {
              const cadence = scheduleCadence(schedule.cron)
              return (
                <li key={schedule.id}>
                  {schedule.account.username}'s {cadence.name && `${cadence.name} `}schedule with it stops. <span>({schedule.tool}, {cadence.description})</span>
                </li>
              )
            })}
            <li>{billing.error?.message ?? (billing.data ? `It runs on ${payerLabel(billing.data, account.id)}${billing.data.method === 'subscription' ? ', not the shared key' : ''}.` : 'Checking who pays after this change…')}</li>
          </ul>
        )}
      </div>
    </div>
  )
}

function ServicesDialog({ services, chosen, name, onChange, onClose }: {
  services: AgentService[]; chosen: string[]; name: string
  onChange: (services: string[]) => void; onClose: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [original] = useState(chosen)
  useEffect(() => { dialog.current!.showModal() }, [])
  function finish() {
    dialog.current!.close()
    onClose()
  }
  function cancel() {
    onChange(original)
    finish()
  }
  return (
    <dialog ref={dialog} className="druks-dialog agents-dialog" aria-labelledby="services-title" onCancel={(event) => { event.preventDefault(); cancel() }}>
      <header className="agents-dialog-head">
        <div><h2 id="services-title">Add services</h2><p>{name} reaches only the services that you choose.</p></div>
        <Button variant="quiet" size="compact" iconOnly aria-label="Close" title="Close" onClick={cancel}><X size={16} aria-hidden="true" /></Button>
      </header>
      <div className="agents-dialog-body">
        {services.map((service) => (
          <label className="agents-pick" key={service.name}>
            <input
              className="druks-checkbox"
              type="checkbox"
              checked={chosen.includes(service.name)}
              onChange={(event) => onChange(event.target.checked ? [...chosen, service.name] : chosen.filter((entry) => entry !== service.name))}
            />
            <strong>{service.title}</strong><span>{serviceSignIn(service)}</span>
          </label>
        ))}
        {services.length === 0 && <p role="status">No service has a sign-in, and no MCP server is enabled.</p>}
      </div>
      <footer className="agents-dialog-foot">
        <span>{chosen.length} chosen</span>
        <div><Button onClick={cancel}>Cancel</Button><Button variant="primary" onClick={finish}>Done</Button></div>
      </footer>
    </dialog>
  )
}

function SkillsDialog({ collections, chosen, name, onChange, onClose }: {
  collections: SkillCollection[]; chosen: string[]; name: string
  onChange: (skills: string[]) => void; onClose: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const searchInput = useRef<HTMLInputElement>(null)
  const focusedSkill = useRef<string | null>(null)
  const [original] = useState(chosen)
  const [search, setSearch] = useState('')
  useEffect(() => { dialog.current!.showModal() }, [])
  useLayoutEffect(() => {
    if (focusedSkill.current) {
      const inputs = dialog.current!.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')
      const focusTarget = Array.from(inputs).find((input) => input.value === focusedSkill.current) ?? searchInput.current!
      focusTarget.focus()
      focusedSkill.current = null
    }
  }, [chosen])
  const skills = collections.flatMap((collection) => collection.skills).filter((skill) => skill.enabled)
  const chosenSkills = chosen.map((name) => skills.find((skill) => skill.name === name) ?? { name, description: SKILL_NOT_ENABLED })
  const groups = [
    { id: 'chosen', name: 'Chosen', skills: chosenSkills },
    ...collections.map((collection) => ({
      ...collection,
      skills: collection.skills.filter((skill) => skill.enabled && !chosen.includes(skill.name)),
    })),
  ]
  const visible = groups.map((group) => ({
    ...group,
    skills: group.skills.filter((skill) => `${skill.name} ${skill.description}`.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase())),
  }))
  function finish() {
    dialog.current!.close()
    onClose()
  }
  function cancel() {
    onChange(original)
    finish()
  }
  return (
    <dialog ref={dialog} className="druks-dialog agents-dialog" aria-labelledby="skills-title" onCancel={(event) => { event.preventDefault(); cancel() }}>
      <header className="agents-dialog-head">
        <div><h2 id="skills-title">Add skills</h2><p>{name} loads a skill only when a task needs it.</p></div>
        <Button variant="quiet" size="compact" iconOnly aria-label="Close" title="Close" onClick={cancel}><X size={16} aria-hidden="true" /></Button>
      </header>
      <div className="agents-dialog-body">
        <label className="druks-field druks-field--compact">
          <Search size={16} aria-hidden="true" />
          <input ref={searchInput} autoFocus type="search" aria-label="Search skills" placeholder={`Search ${skills.length} skills`} value={search} onChange={(event) => setSearch(event.target.value)} />
        </label>
        {visible.filter((group) => group.skills.length).map((group) => (
          <section className="agents-pick-group" key={group.id} aria-label={group.name}>
            <h3>{group.name}<span>{group.skills.length}{group.id === 'chosen' ? '' : ' more'}</span></h3>
            {group.skills.map((skill) => (
              <label className="agents-pick" key={skill.name}>
                <input
                  className="druks-checkbox"
                  type="checkbox"
                  value={skill.name}
                  checked={chosen.includes(skill.name)}
                  onChange={(event) => {
                    focusedSkill.current = skill.name
                    onChange(event.target.checked ? [...chosen, skill.name] : chosen.filter((name) => name !== skill.name))
                  }}
                />
                <code>{skill.name}</code><span>{skill.description}</span>
              </label>
            ))}
          </section>
        ))}
        {!visible.some((group) => group.skills.length) && <p role="status">No skills match this search.</p>}
      </div>
      <footer className="agents-dialog-foot">
        <span>{chosen.length} chosen</span>
        <div><Button onClick={cancel}>Cancel</Button><Button variant="primary" onClick={finish}>Done</Button></div>
      </footer>
    </dialog>
  )
}
