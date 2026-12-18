import { useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent, type RefObject } from 'react'
import { useQueries, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query'
import { ArrowLeft, BookOpen, Image, Info, Lock, Plug, Plus, Search, Sparkles, TriangleAlert, Upload, Users, X } from 'lucide-react'
import { Link, useLocation, useSearch } from 'wouter'

import { ApiError, api } from '../api/client'
import { chatApi } from '../chat/api'
import type { Account, Agent, AgentBilling, AgentLesson, AgentListEntry, AgentService, AgentUsage, SkillCollection } from '../api/types'
import { AgentDeleteDialog } from '../components/AgentDeleteDialog'
import { AgentPreview } from '../components/AgentPreview'
import { Button, Select } from '../components/Control'
import { Page } from '../components/Page'
import { ModelChooser } from '../components/SettingsPanes'
import { buildCatalog, type Catalog } from '../components/settings'
import { MarkdownEditor } from '../druksui/MarkdownEditor'
import { agentDraftKey, agentExamples, canEditAgent, copyAgent, serviceSignIn } from '../lib/agents'
import { scheduleCadence } from '../lib/cron'
import { initials } from '../lib/format'
import { harnessLabel, payerLabel, subscriptionPlan } from '../lib/harnessDisplay'
import '../agents.css'

type AgentDraft = Omit<Agent, 'id' | 'slug' | 'version'>

const PICTURE_TYPES = ['image/png', 'image/jpeg', 'image/gif']
const SKILL_NOT_ENABLED = 'Not enabled in Settings → Skills. Remove it to save.'
const FIELD_LABELS: Record<keyof AgentDraft, string> = {
  name: 'name', description: 'description', picture: 'picture', instructions: 'instructions',
  skills: 'skills', services: 'services', harness: 'harness', model: 'model', isPrivate: 'who can use it',
  ownerId: 'owner', channelId: 'Slack channel', numberId: 'WhatsApp number',
}
const DRAFT_FIELDS = Object.keys(FIELD_LABELS) as (keyof AgentDraft)[]

function savedFields(agent: Agent): AgentDraft {
  return {
    name: agent.name, description: agent.description, instructions: agent.instructions,
    skills: agent.skills, services: agent.services, harness: agent.harness, model: agent.model, isPrivate: agent.isPrivate,
    ownerId: agent.ownerId, channelId: agent.channelId, numberId: agent.numberId, picture: agent.picture,
  }
}

// This form's instructions, with the lessons that it moved into them, after a save that came
// first changed the instructions too. The browser draft keeps them until the person decides.
type Conflict = { instructions: string; moved: string[] }

function billingText(billing: AgentBilling, isPrivate: boolean, viewerId: string, becomesPrivate: boolean) {
  if (billing.method === 'api_key') return `Everyone can use it, so it runs on ${payerLabel(billing, viewerId)}.`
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
  const agentQuery = useQuery({ queryKey: ['agents', sourceId], queryFn: () => api.agent(sourceId!), enabled: Boolean(sourceId) })
  const accountsQuery = useQuery({ queryKey: ['accounts'], queryFn: api.accounts })
  const skillsQuery = useQuery({ queryKey: ['skills'], queryFn: api.skillCollections })
  const servicesQuery = useQuery({ queryKey: ['agentServices'], queryFn: api.agentServices })
  const harnessesQuery = useQuery({ queryKey: ['harnesses'], queryFn: api.harnesses })
  const providersQuery = useQuery({ queryKey: ['providers'], queryFn: api.providers })
  const catalogsQuery = useQuery({ queryKey: ['providerCatalogs'], queryFn: api.providerCatalogs })
  const settingsQuery = useQuery({ queryKey: ['settings'], queryFn: api.getSettings })
  // Move to instructions on the agent's page opens the editor with the lesson's id. The
  // editor reads the lessons for it, and for the moves that the browser draft holds already.
  const moveId = id ? new URLSearchParams(search).get('move') : null
  const [hasStoredMoves] = useState(() => {
    try {
      const stored = JSON.parse(localStorage.getItem(agentDraftKey(account.id, id)) ?? '{}')
      return Boolean(id && (stored.moved?.length || stored.conflict?.moved.length))
    } catch {
      return false
    }
  })
  // The other fields that a save that came first changed too. It outlives the editor that the
  // refused save starts again, and only that one shows it.
  const [staleFields, setStaleFields] = useState<string[] | null>(null)
  const readsLessons = Boolean(moveId) || hasStoredMoves
  const lessonsQuery = useQuery({ queryKey: ['agentLessons', id], queryFn: () => api.agentLessons(id!), enabled: readsLessons })
  const queries = [accountsQuery, skillsQuery, servicesQuery, harnessesQuery, providersQuery, catalogsQuery, settingsQuery, ...(sourceId ? [agentQuery] : []), ...(readsLessons ? [lessonsQuery] : [])]
  if (queries.some((query) => query.isError && !query.data)) return <Page inset><p role="alert">Could not load the agent editor. <Button onClick={() => queries.forEach((query) => void query.refetch())}>Try again</Button></p></Page>
  if (queries.some((query) => query.isPending)) return <Page inset><p role="status">Loading the agent editor…</p></Page>
  if (id && agentQuery.data && !canEditAgent(account, agentQuery.data)) return <Page inset><p role="alert">Only the owner or an admin can edit this agent.</p></Page>
  const catalogs = catalogsQuery.data!
  const harnesses = harnessesQuery.data!
  const catalog = buildCatalog(harnesses, providersQuery.data!, catalogs, [], [])
  const { defaultHarness, defaultModel } = settingsQuery.data!
  // A new agent is private, so it starts on the Settings default model only when a subscription can run it.
  const isDefaultRunnable = harnesses.some((harness) => harness.name === defaultHarness && harness.hasChat && harness.billingOptions.includes('subscription'))
    && catalog.modelsOf(defaultHarness, 'subscription').some((model) => model.id === defaultModel)
  const saved = agentQuery.data
  // Only a change to a field of the form starts the editor again. The agent read also has its activity.
  const fields = saved && DRAFT_FIELDS.map((field) => saved[field])
  return (
    <AgentEditor
      key={sourceId ? `${id ? 'edit' : 'copy'}:${JSON.stringify(fields)}` : 'new'}
      agent={id ? saved : undefined}
      duplicate={!id ? saved : undefined}
      account={account}
      accounts={accountsQuery.data!}
      collections={skillsQuery.data!}
      services={servicesQuery.data!}
      harnesses={harnesses.filter((harness) => harness.hasChat).map((harness) => harness.name)}
      catalog={catalog}
      initialModel={isDefaultRunnable ? { harness: defaultHarness, model: defaultModel } : undefined}
      jobFromLink={!id && !sourceId ? new URLSearchParams(search).get('description') ?? '' : ''}
      moveId={moveId}
      accepted={readsLessons ? lessonsQuery.data!.filter((lesson) => lesson.state === 'accepted') : undefined}
      staleFields={staleFields}
      onStale={setStaleFields}
    />
  )
}

function AgentEditor({ agent, duplicate, account, accounts, collections, services, harnesses, catalog, initialModel, jobFromLink, moveId, accepted, staleFields, onStale }: {
  agent?: AgentListEntry
  duplicate?: Agent
  account: Account
  accounts: Account[]
  collections: SkillCollection[]
  services: AgentService[]
  harnesses: string[]
  catalog: Catalog
  initialModel?: { harness: string; model: string }
  jobFromLink: string
  // The lesson to add to the end of the instructions, and the agent's accepted lessons, read
  // when there is a lesson to move.
  moveId: string | null
  accepted?: AgentLesson[]
  staleFields: string[] | null
  onStale: (fields: string[]) => void
}) {
  const [, navigate] = useLocation()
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
  const [original] = useState<AgentDraft>(() => agent ? savedFields(agent) : duplicate ? {
    ...copyAgent(duplicate), ownerId: account.id, picture: null,
  } : {
    name: '', description: '', instructions: '', skills: [], services: [], harness: initialModel?.harness ?? '', model: initialModel?.model ?? '',
    isPrivate: true, ownerId: account.id, channelId: null, numberId: null, picture: null,
  })
  const [savedDraft] = useState<{ draft: AgentDraft; savedAt: string; job?: string; isDrafted?: boolean; lastFilled?: AgentDraft; moved?: string[]; conflict?: Conflict } | null>(() => {
    try {
      const saved = localStorage.getItem(storageKey)
      if (saved) {
        const parsed = JSON.parse(saved)
        if ((!agent && !duplicate) || JSON.stringify(parsed.original) === JSON.stringify(original)) return parsed
        localStorage.removeItem(storageKey)
      }
    } catch {
      return null
    }
    return null
  })
  // The move adds the lesson to the form as the editor holds it, so an edit that is not saved
  // yet stays. Saving the agent marks the lesson moved; a draft that moved it already does not
  // add it twice. The draft stops moving a lesson that is no longer accepted.
  const [moves] = useState(() => {
    const stored = savedDraft?.moved ?? []
    const isAccepted = (lessonId: string) => !accepted || accepted.some((lesson) => lesson.id === lessonId)
    const kept = stored.filter(isAccepted)
    const offered = savedDraft?.conflict?.moved ?? []
    const keptOffered = offered.filter(isAccepted)
    const lesson = moveId && !kept.includes(moveId) && !offered.includes(moveId) ? accepted?.find((entry) => entry.id === moveId) : undefined
    return {
      kept, keptOffered, dropped: stored.length - kept.length + offered.length - keptOffered.length, lesson,
      isRefused: Boolean(moveId && !stored.includes(moveId) && !offered.includes(moveId) && !isAccepted(moveId)),
    }
  })
  const [draft, setDraft] = useState<AgentDraft>(() => {
    const restored = { ...original, ...savedDraft?.draft }
    return moves.lesson ? { ...restored, instructions: [restored.instructions.trimEnd(), moves.lesson.text].filter(Boolean).join('\n\n') } : restored
  })
  const [moved, setMoved] = useState(() => [...moves.kept, ...(moves.lesson ? [moves.lesson.id] : [])])
  const [lastFilled, setLastFilled] = useState(savedDraft?.lastFilled ?? original)
  const [savedAt, setSavedAt] = useState<string | null>(savedDraft?.savedAt ?? null)
  const [saving, setSaving] = useState(false)
  const [job, setJob] = useState(jobFromLink || savedDraft?.job || '')
  const [isDrafted, setIsDrafted] = useState(savedDraft?.isDrafted ?? false)
  const [describeOpen, setDescribeOpen] = useState(!savedDraft?.isDrafted || Boolean(jobFromLink))
  const [assistance, setAssistance] = useState<'draft' | 'instructions' | null>(null)
  const [conflict, setConflict] = useState<Conflict | null>(() => savedDraft?.conflict ? { ...savedDraft.conflict, moved: moves.keptOffered } : null)
  // A suggestion for the instructions: from Improve with AI, or the form's own text of a conflict.
  const [improvement, setImprovement] = useState<{ instructions: string } | null>(() => conflict && { instructions: conflict.instructions })
  const busy = saving || previewPending || Boolean(assistance)
  const [error, setError] = useState<string | null>(() => [
    (staleFields || conflict) && [
      'Someone saved this agent after you opened the editor. The form now holds their save, with your other changes on top.',
      conflict && 'They changed the instructions too: review your version below, and accept it only if nothing of theirs should go.',
      staleFields?.length && `They also changed the ${staleFields.join(', ')}: set ${staleFields.length === 1 ? 'it' : 'them'} again if you need to.`,
      'Then save again.',
    ].filter(Boolean).join(' '),
    moves.dropped > 0 && `${moves.dropped === 1 ? 'A lesson that you moved' : `${moves.dropped} lessons that you moved`} changed since, so saving no longer moves ${moves.dropped === 1 ? 'it' : 'them'}. Check the instructions: the text stays there.`,
    moves.isRefused && 'The lesson is no longer accepted, so there is nothing to move.',
  ].filter(Boolean).join(' ') || null)
  const [storageError, setStorageError] = useState(false)
  const [deleting, setDeleting] = useState(false)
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
  const usageQuery = useQuery({
    queryKey: ['agentUsage', agent?.id], queryFn: () => api.agentUsage(agent!.id), enabled: becomesPrivate,
  })
  const channelsQuery = useQuery({
    queryKey: ['agentChannels'], queryFn: api.agentChannels, enabled: isAdmin && !draft.isPrivate, retry: false,
  })
  const appsQuery = useQuery({ queryKey: ['appSettings'], queryFn: api.getAppSettings, enabled: isAdmin && !draft.isPrivate })
  const agentsQuery = useQuery({ queryKey: ['agents'], queryFn: api.agents, enabled: isAdmin && !draft.isPrivate })
  const sessionsQueries = useQueries({
    queries: (appsQuery.data?.apps ?? []).filter((app) => app.botAccess === 'public').map((app) => ({
      queryKey: ['wahaSessions', app.name], queryFn: () => api.wahaSessions(app.name),
    })),
  })
  const numbersQueries = [appsQuery, agentsQuery, ...sessionsQueries]
  const numbers = sessionsQueries.flatMap((query) => query.data ?? []).filter((number) => number.number && !number.revokedAt)
  // Only an admin reads the numbers, so a member sees the field only when the agent has one.
  const hasNumberField = Boolean(draft.numberId || numbers.length || numbersQueries.some((query) => query.isError))
  const billingQuery = useQuery({
    queryKey: ['agentBilling', draft.harness, draft.model, draft.isPrivate, draft.ownerId],
    queryFn: () => api.agentBilling({ harness: draft.harness, model: draft.model, isPrivate: draft.isPrivate, ownerId: draft.ownerId }), enabled: Boolean(draft.harness && draft.model), retry: false,
  })
  const modelChoices = harnesses.flatMap((harness) => catalog.modelsOf(harness, 'api_key').map((model) => ({
    ...model, harness, harnessLabel: harnessLabel(harness),
    harnessDescription: harness === 'opencode' ? 'Any provider, on an API key' : `${model.providerLabel} models`,
  })))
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
  const skills = collections.flatMap((collection) => collection.skills).filter((skill) => skill.enabled)
  const changedFields = DRAFT_FIELDS.filter((field) => JSON.stringify(draft[field]) !== JSON.stringify(original[field]))

  function storeDraft(next: AgentDraft, nextJob = job, drafted = isDrafted, filled = lastFilled, nextMoved = moved, nextConflict = conflict) {
    try {
      if (JSON.stringify(next) === JSON.stringify(original) && !nextJob && !drafted && !nextConflict) {
        localStorage.removeItem(storageKey)
        setSavedAt(null)
      } else {
        const savedAt = new Date().toISOString()
        localStorage.setItem(storageKey, JSON.stringify({ original, draft: next, savedAt, job: nextJob, isDrafted: drafted, lastFilled: filled, moved: nextMoved, conflict: nextConflict ?? undefined }))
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
      setMoved([])
      setConflict(null)
      storeDraft(original, '', false, lastFilled, [], null)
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
      const { ownerId, ...input } = { ...draft, picture: draft.picture?.id ?? null, channelId: draft.isPrivate ? null : draft.channelId, numberId: draft.isPrivate ? null : draft.numberId }
      const saved = agent ? await api.updateAgent(agent.id, { ...input, ownerId, version: agent.version, movedLessonIds: moved }) : await api.createAgent(input)
      if (!agent && preview.agentId) void chatApi.deletePreview(preview.agentId).catch(() => {})
      storeDraft(original, '', false, lastFilled, [], null)
      if (!agent) {
        try { localStorage.removeItem(`${storageKey}:preview`) } catch { setStorageError(true) }
      }
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['agents'] }),
        queryClient.invalidateQueries({ queryKey: ['agents', saved.id] }),
        queryClient.invalidateQueries({ queryKey: ['agentSchedules', saved.id] }),
        queryClient.invalidateQueries({ queryKey: ['agentUsage', saved.id] }),
        queryClient.invalidateQueries({ queryKey: ['agentChannels'] }),
        queryClient.invalidateQueries({ queryKey: ['agentLessons', saved.id] }),
      ])
      navigate(`/agents/${saved.id}${agent ? '' : '?created=1'}`)
    } catch (caught) {
      const message = caught instanceof Error ? caught.message : String(caught)
      if (agent && caught instanceof ApiError && caught.status === 409) {
        // Another save came first. Start the editor again from that save, with this form's
        // changes on top. A field that both saves changed keeps their value, and the person
        // sees what of theirs would go before taking this form's value.
        try {
          const latest = await api.agent(agent.id)
          const fields = savedFields(latest)
          const differs = (one: AgentDraft, other: AgentDraft, field: keyof AgentDraft) => JSON.stringify(one[field]) !== JSON.stringify(other[field])
          const changed = DRAFT_FIELDS.filter((field) => differs(draft, original, field))
          const conflicts = changed.filter((field) => differs(fields, original, field) && differs(draft, fields, field))
          const kept = Object.fromEntries(changed.filter((field) => !conflicts.includes(field)).map((field) => [field, draft[field]]))
          // The lessons that this form moved go with its instructions, and move only if the
          // person takes them. The new editor keeps only the ones that are still accepted.
          const offer = conflicts.includes('instructions') ? { instructions: draft.instructions, moved } : undefined
          localStorage.setItem(storageKey, JSON.stringify({ original: fields, draft: { ...fields, ...kept }, savedAt: new Date().toISOString(), job, isDrafted, lastFilled, moved: offer ? [] : moved, conflict: offer }))
          onStale(conflicts.filter((field) => field !== 'instructions').map((field) => FIELD_LABELS[field]))
          await queryClient.invalidateQueries({ queryKey: ['agentLessons', agent.id] })
          queryClient.setQueryData(['agents', agent.id], latest)
          return
        } catch {
          setError(`${message} Copy your changes before you reload: the editor could not keep them.`)
          return
        }
      }
      setError(message)
    } finally {
      setSaving(false)
    }
  }
  return (<>
    <Page inset className="agent-editor-page">
      <Link className="agents-crumb" href={agent ? `/agents/${agent.id}` : '/agents'}><ArrowLeft size={16} aria-hidden="true" />{agent?.name ?? 'Agents'}</Link>
      <div className="agents-title">
        <h1>{agent ? `Edit ${agent.name}` : 'New agent'}</h1>
        {!agent && isDrafted && <>
          <span className="druks-badge druks-badge--accent druks-badge--tinted"><Sparkles size={14} aria-hidden="true" />Drafted from your description</span>
          <button type="button" className="druks-action-link" disabled={busy} onClick={() => { setDescribeOpen(true); requestAnimationFrame(() => jobInput.current?.focus()) }}>Change the description</button>
        </>}
      </div>
      <div className="agents-editor">
      <form className="agents-form" id="agent-editor" aria-label={agent ? 'Edit agent' : 'New agent'} onSubmit={(event) => void save(event)}>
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
            </div>
          </div>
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
          {moved.length > 0 && <p className="agents-note"><Info size={16} aria-hidden="true" /><span>{moved.length === 1 ? 'A lesson moves' : `${moved.length} lessons move`} into the instructions when you save. The agent stops reading {moved.length === 1 ? 'it as a lesson' : 'them as lessons'}.</span></p>}
          {improvement && <InstructionDiff instructions={draft.instructions} improved={improvement.instructions} disabled={busy} onDiscard={() => {
            setImprovement(null)
            if (conflict) {
              setConflict(null)
              storeDraft(draft, job, isDrafted, lastFilled, moved, null)
            }
          }} onAccept={() => {
            const next = { ...draft, instructions: improvement.instructions }
            // Only the conflict's own text carries the lessons that it moved.
            const offered = conflict && improvement.instructions === conflict.instructions ? conflict.moved : []
            const nextMoved = [...new Set([...moved, ...offered])]
            setDraft(next)
            setMoved(nextMoved)
            setConflict(null)
            storeDraft(next, job, isDrafted, lastFilled, nextMoved, null)
            setImprovement(null)
          }} />}
        </section>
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
          <span className="druks-field-help">Each person connects a service of their own in Settings → Connections → Services, or in Settings → MCP servers.</span>
        </section>
        <section className="druks-panel agents-section" aria-labelledby="s-access">
          <div className="druks-section-header agents-section-head"><div><h2 id="s-access">Who can use it</h2><p>This also decides who pays for its runs.</p></div></div>
          <fieldset className="agents-choices" disabled={busy}>
            <legend className="mcp-sr-only">Who can use it</legend>
            <label className="druks-choice-card">
              <input type="radio" name="access" value="private" checked={draft.isPrivate} onChange={() => change({ isPrivate: true })} />
              <Lock aria-hidden="true" />
              <span className="druks-choice-card__title">Only {draft.ownerId === account.id ? 'you' : 'the owner'}</span>
              <span className="druks-choice-card__text">{draft.ownerId === account.id ? 'Only you and the admins can see it. It runs on your own Claude or ChatGPT plan.' : "Only the owner and the admins can see it. It runs on the owner's Claude or ChatGPT plan."}</span>
            </label>
            <label className="druks-choice-card">
              <input type="radio" name="access" value="everyone" checked={!draft.isPrivate} onChange={() => change({ isPrivate: false })} />
              <Users aria-hidden="true" />
              <span className="druks-choice-card__title">Everyone</span>
              <span className="druks-choice-card__text">Everyone can find it and chat with it, in Druks and in Slack. It runs on the shared API key.</span>
            </label>
          </fieldset>
          {!draft.isPrivate && (<>
            <div className="druks-field-group agents-field">
              <label htmlFor="agent-channel">Slack channel <span className="agents-optional">· optional, set by an admin</span></label>
              {isAdmin ? (
                <Select id="agent-channel" value={draft.channelId ?? ''} disabled={busy || channelsQuery.isPending || channelsQuery.isError} onChange={(event) => change({ channelId: event.target.value || null })}>
                  <option value="">No channel</option>
                  {draft.channelId && !channelsQuery.data?.some((channel) => channel.id === draft.channelId) && <option value={draft.channelId}>{draft.channelId}</option>}
                  {channelsQuery.data?.map((channel) => (
                    <option key={channel.id} value={channel.id} disabled={Boolean(channel.agentId && channel.agentId !== agent?.id)}>
                      #{channel.name}{channel.agentId && channel.agentId !== agent?.id ? ` · ${channel.agentName} answers there` : ''}
                    </option>
                  ))}
                </Select>
              ) : <output id="agent-channel">{draft.channelId ? `#${agent?.channelName ?? draft.channelId}` : 'No channel'}</output>}
              <span className="druks-field-help">In this channel, a message to @Druks that names no other agent goes to this agent.</span>
              {channelsQuery.isError && <span role="alert">Could not load Slack channels. <Button size="compact" onClick={() => void channelsQuery.refetch()}>Try again</Button></span>}
            </div>
            {hasNumberField && (
              <div className="druks-field-group agents-field">
                <label htmlFor="agent-number">WhatsApp number <span className="agents-optional">· optional, set by an admin</span></label>
                {isAdmin ? (
                  <Select id="agent-number" value={draft.numberId ?? ''} disabled={busy || numbersQueries.some((query) => query.isPending || query.isError)} onChange={(event) => change({ numberId: event.target.value || null })}>
                    <option value="">No number</option>
                    {draft.numberId && !numbers.some((number) => number.id === draft.numberId) && <option value={draft.numberId}>{agent?.number ?? draft.numberId}</option>}
                    {numbers.map((number) => {
                      const holder = agentsQuery.data?.find((other) => other.numberId === number.id && other.id !== agent?.id)
                      return (
                        <option key={number.id} value={number.id} disabled={Boolean(holder)}>
                          {number.number}{number.name ? ` · ${number.name}` : ''}{holder ? ` · ${holder.name} answers there` : ''}
                        </option>
                      )
                    })}
                  </Select>
                ) : <output id="agent-number">{agent?.number ?? draft.numberId}</output>}
                <span className="druks-field-help">Each person who writes to this public Bot's number talks to this agent.</span>
                {numbersQueries.some((query) => query.isError) && <span role="alert">Could not load numbers. <Button size="compact" onClick={() => numbersQueries.forEach((query) => void query.refetch())}>Try again</Button></span>}
              </div>
            )}
          </>)}
          {becomesPrivate && <AccessWarning usage={usageQuery} billing={billingQuery} ownerId={draft.ownerId} account={account} />}
          {agent && (
            <div className="druks-field-group agents-field">
              <label htmlFor="agent-owner">Owner</label>
              {isAdmin ? (
                <Select id="agent-owner" value={draft.ownerId} disabled={busy} onChange={(event) => change({ ownerId: event.target.value })}>
                  {accounts.map((entry) => <option key={entry.id} value={entry.id}>{entry.username}{entry.id === account.id ? ' (you)' : ''}</option>)}
                </Select>
              ) : <output id="agent-owner">{accounts.find((entry) => entry.id === draft.ownerId)?.username}</output>}
              <span className="druks-field-help">The owner and the admins can change this agent. Only an admin gives it to someone else.</span>
            </div>
          )}
        </section>
        {agent && <section className="druks-panel agents-danger" aria-labelledby="s-delete"><div><h2 id="s-delete">Delete this agent</h2><p>Its runs and schedules stop, and its conversations are deleted.</p></div><Button variant="danger" disabled={busy} onClick={() => setDeleting(true)}>Delete agent</Button></section>}
      </form>
      <AgentPreview agent={agent} draft={draft} account={account} previewAgentId={preview.agentId} previewStored={preview.stored} disabled={saving} onPendingChange={setPreviewPending} onPreviewAgentId={storePreview} billing={billingQuery.data} billingError={billingQuery.error?.message ?? ''} />
      </div>
      <dialog ref={replaceDialog} className="druks-dialog agents-dialog agents-dialog--small" role="alertdialog" aria-labelledby="replace-draft-title">
        <div className="agents-dialog-body"><p id="replace-draft-title">Replace your edits with a new draft?</p></div>
        <footer className="agents-dialog-foot"><Button autoFocus onClick={() => replaceDialog.current!.close()}>Keep my changes</Button><Button variant="primary" onClick={() => { replaceDialog.current!.close(); void fillForm() }}>Replace</Button></footer>
      </dialog>
      {deleting && agent && <AgentDeleteDialog agent={agent} account={account} onClose={() => setDeleting(false)} onDeleted={() => navigate('/agents')} />}
      {servicesOpen && <ServicesDialog services={services} chosen={draft.services} name={draft.name || 'The agent'} onChange={(chosen) => change({ services: chosen })} onClose={() => setServicesOpen(false)} />}
      {skillsOpen && <SkillsDialog collections={collections} chosen={draft.skills} name={draft.name || 'The agent'} onChange={(skills) => change({ skills })} onClose={() => setSkillsOpen(false)} />}
    </Page>
    {/* Outside the page's scroll, so that the bar never covers the form. */}
    <div className="settings-save-bar agents-save-bar">
      <div className="agents-save-state" aria-live="polite">
        <span>{agent ? changedFields.length ? `Unsaved ${changedFields.length === 1 ? 'change' : 'changes'}: ${changedFields.map((field) => FIELD_LABELS[field]).join(', ')}` : 'No unsaved changes' : savedAt ? `Draft saved at ${new Date(savedAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}` : 'A name and a model are enough to create it'}</span>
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
  const otherConversations = (usage.data?.conversations ?? []).filter((entry) => entry.account.id !== ownerId)
  const otherSchedules = (usage.data?.schedules ?? []).filter((entry) => entry.account.id !== ownerId)
  const affectedAccounts = [...new Map([...otherConversations, ...otherSchedules].map((entry) => [entry.account.id, entry.account])).values()]
  return (
    <div className="druks-callout druks-callout--warning agents-callout" role="status">
      <TriangleAlert size={20} aria-hidden="true" />
      <div>
        <strong>What changes when only {ownerId === account.id ? 'you' : 'the owner'} can use it</strong>
        {usage.isPending && <p>Loading the accounts and schedules…</p>}
        {usage.isError && <p role="alert">Could not load the access warning. <Button size="compact" onClick={() => void usage.refetch()}>Try again</Button></p>}
        {usage.data && (
          <ul>
            <li>{affectedAccounts.length ? <>{affectedAccounts.length} {affectedAccounts.length === 1 ? 'coworker who uses it loses' : 'coworkers who use it lose'} it, in Druks and in Slack. <span>({affectedAccounts.map((entry) => entry.username).join(', ')})</span></> : 'No other account has conversations or schedules with this agent.'}</li>
            {otherSchedules.map((schedule) => {
              const cadence = scheduleCadence(schedule.cron)
              return (
                <li key={schedule.id}>
                  {schedule.account.username}'s {cadence.name && `${cadence.name} `}schedule with it stops. <span>({schedule.tool}, {cadence.description})</span>
                </li>
              )
            })}
            {usage.data.channelId && <li>In #{usage.data.channelName}, @Druks answers as plain Druks again.</li>}
            <li>{billing.error?.message ?? (billing.data ? `It runs on ${payerLabel(billing.data, account.id)}, not the shared key.` : 'Checking who pays after this change…')}</li>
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
