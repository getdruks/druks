import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { TiptapEditorHTMLElement } from '@tiptap/core'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Router } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { api } from '../api/client'
import type { Account, AgentListEntry } from '../api/types'
import { chatApi } from '../chat/api'
import type { Conversation } from '../chat/state'
import { agentExamples } from '../lib/agents'
import { AgentEditorPage } from './AgentEditorPage'

const admin: Account = { id: 'admin', username: 'admin@example.com', isDefault: true, role: 'admin' }
const member: Account = { id: 'member', username: 'member@example.com', isDefault: false, role: 'member' }
const other: Account = { id: 'other', username: 'ana@example.com', isDefault: false, role: 'member' }
const agent: AgentListEntry = { id: 'agent-1', name: 'Reviewer', slug: 'reviewer', description: 'Reviews code', instructions: 'Be brief.', skills: ['review'], services: [], harness: 'claude', model: 'anthropic/opus', effort: 'max', isPrivate: false, ownerId: member.id, channels: [{ id: 'room', source: 'slack', roomId: 'C1', connectionId: null, instructions: '', guestApps: [], name: '#security' }], parentId: null, fileName: null, picture: null, owner: member, modelLabel: 'Claude Opus', activity: { runs: 0, costUsd: 0, people: 0, lastAskAt: null }, billing: null, channelName: 'security', workflows: [] }
const picture = { id: 'picture', name: 'face.png', contentType: 'image/png', size: 3, url: '/api/files/picture' }
const settings = { updatedAt: '', defaultHarness: 'claude', defaultModel: 'anthropic/opus', defaultBilling: 'subscription' as const, defaultEffort: 'high', fastMode: false, includeApps: false, defaultTimeout: 3600 }

function renderEditor(account = member, id?: string, search = '', client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  const location = memoryLocation({ path: id ? `/agents/${id}/edit${search}` : `/agents/new${search}`, record: true })
  const rendered = render(<QueryClientProvider client={client}><Router hook={location.hook}><AgentEditorPage account={account} id={id} /></Router></QueryClientProvider>)
  return { ...rendered, location, client }
}

beforeEach(() => {
  localStorage.clear()
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.spyOn(chatApi, 'getPreview').mockResolvedValue(null)
  vi.spyOn(chatApi, 'deletePreview').mockResolvedValue(undefined)
  vi.spyOn(api, 'agent').mockResolvedValue(agent)
  vi.spyOn(api, 'accounts').mockResolvedValue([admin, member, other])
  vi.spyOn(api, 'getSettings').mockResolvedValue(settings)
  vi.spyOn(api, 'skillCollections').mockResolvedValue([{ id: 'skills', name: 'Team skills', source: 'https://example.com/skills', isUpload: false, updatedAt: '', skills: [
    { name: 'review', description: 'Review code', enabled: true, updatedAt: '' },
    { name: 'testing', description: 'Test code', enabled: true, updatedAt: '' },
    { name: 'deploy', description: 'Deploy code', enabled: false, updatedAt: '' },
  ] }])
  vi.spyOn(api, 'agentServices').mockResolvedValue([
    { name: 'github', title: 'GitHub', credential: 'service_connection', connected: true, profile: { login: 'samlee' } },
    { name: 'linear', title: 'Linear', credential: 'grant', connected: false, profile: {} },
  ])
  vi.spyOn(api, 'harnesses').mockResolvedValue([
    { name: 'claude', provider: 'anthropic', billingOptions: ['api_key', 'subscription'], hasDirectoryProviders: false, hasChat: true },
    { name: 'codex', provider: 'openai', billingOptions: ['api_key', 'subscription'], hasDirectoryProviders: false, hasChat: true },
    { name: 'opencode', provider: null, billingOptions: ['api_key'], hasDirectoryProviders: true, hasChat: true },
    { name: 'pi', provider: null, billingOptions: ['api_key'], hasDirectoryProviders: false, hasChat: false },
  ])
  vi.spyOn(api, 'providers').mockResolvedValue([
    { id: 'anthropic', label: 'Anthropic', billingOptions: ['api_key', 'subscription'], signIn: '' },
    { id: 'openai', label: 'OpenAI', billingOptions: ['api_key', 'subscription'], signIn: '' },
  ])
  vi.spyOn(api, 'providerCatalogs').mockResolvedValue([
    { provider: 'anthropic', label: 'Anthropic', billing: 'api_key', models: [{ id: 'anthropic/opus', label: 'Claude Opus' }], fetchedAt: '' },
    { provider: 'openai', label: 'OpenAI', billing: 'api_key', models: [{ id: 'openai/gpt', label: 'GPT' }], fetchedAt: '' },
  ])
  vi.spyOn(api, 'agentBilling').mockImplementation(async (input) => {
    if (input.isPrivate && input.harness === 'opencode') throw new Error('add the Anthropic API key in Settings → Providers.')
    if (input.model === 'openai/gpt') throw new Error('No OpenAI credential can pay for this model.')
    return { method: input.isPrivate ? 'subscription' : 'api_key', providerLabel: 'Anthropic', account: input.isPrivate ? member : null }
  })
  vi.spyOn(api, 'agentRooms').mockResolvedValue([
    { id: 'C1', name: 'security', agentId: agent.id, agentName: agent.name },
    { id: 'C2', name: 'releases', agentId: 'agent-2', agentName: 'Writer' },
    { id: 'C3', name: 'sales', agentId: null, agentName: null },
  ])
  vi.spyOn(api, 'getAppSettings').mockResolvedValue({ allowedEfforts: [], channels: [], apps: [] })
  vi.spyOn(api, 'guestApps').mockResolvedValue([])
  vi.spyOn(api, 'unlinkedNumbers').mockResolvedValue([])
  vi.spyOn(api, 'agents').mockResolvedValue([])
  vi.spyOn(api, 'agentUsage').mockResolvedValue({
    runs: { running: 0, waiting: 0, waitingForYou: 0 },
    conversations: [{ account: member }, { account: other }, { account: null }],
    schedules: [{ id: 'own', tool: 'own_review', cron: '0 9 * * *', account: member }, { id: 'theirs', tool: 'daily_review', cron: '0 8 * * *', account: other }],
    channelId: 'C1', channelName: 'security',
  })
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('fills the form from a description, keeps a browser draft, and saves only on Create', async () => {
  const proposal = {
    name: 'Researcher', description: '<img src=x onerror=alert(1)>', instructions: '<script>alert(1)</script>',
    skills: ['testing'], services: ['github'], harness: 'claude', model: 'anthropic/opus', isPrivate: false,
    ownerId: other.id, channels: agent.channels, picture,
  }
  const draft = vi.spyOn(api, 'agentFromPrompt').mockResolvedValue(proposal)
  const create = vi.spyOn(api, 'createAgent').mockResolvedValue(agent)
  localStorage.setItem('druks:agent-draft:admin:new:preview', 'draft-1')
  const first = renderEditor(admin)
  fireEvent.change(await screen.findByRole('textbox', { name: 'Describe the job' }), { target: { value: 'Research companies' } })
  fireEvent.change(screen.getByLabelText('Effort'), { target: { value: 'low' } })
  fireEvent.click(screen.getByRole('button', { name: 'Fill in the form' }))
  await screen.findByText('Drafted from your description')
  expect(draft).toHaveBeenCalledWith('Research companies', { harness: 'claude', model: 'anthropic/opus', isPrivate: true })
  expect(screen.getByLabelText('Name')).toHaveProperty('value', proposal.name)
  expect(screen.getByLabelText('Description')).toHaveProperty('value', proposal.description)
  expect(document.querySelector('script, img')).toBeNull()
  expect(screen.getByRole('radio', { name: /^Everyone/ })).toHaveProperty('checked', true)
  fireEvent.click(screen.getByRole('link', { name: 'Skills and services' }))
  expect(screen.getByText('testing', { selector: 'code' })).toBeTruthy()
  expect(screen.getByText('GitHub', { selector: 'strong' }).closest('li')).toHaveProperty('textContent', 'GitHubYour sign-in: samlee')
  expect(create).not.toHaveBeenCalled()
  first.unmount()
  renderEditor(admin)
  await screen.findByText('Drafted from your description')
  fireEvent.click(screen.getByRole('button', { name: 'Change the description' }))
  expect(screen.getByRole('textbox', { name: 'Describe the job' })).toHaveProperty('value', 'Research companies')
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  expect(screen.getByRole('textbox', { name: 'Instructions in Markdown' })).toHaveProperty('value', proposal.instructions)
  fireEvent.click(screen.getByRole('button', { name: 'Create agent' }))
  await waitFor(() => expect(create).toHaveBeenCalledWith({
    name: proposal.name, description: proposal.description, instructions: proposal.instructions,
    skills: proposal.skills, services: proposal.services, harness: proposal.harness, model: proposal.model, effort: 'low', isPrivate: false,
    picture: null, channels: [], parentId: null,
  }))
  expect(localStorage.length).toBe(0)
  expect(chatApi.deletePreview).toHaveBeenCalledWith('draft-1')
  expect(vi.mocked(chatApi.deletePreview).mock.invocationCallOrder[0]).toBeGreaterThan(create.mock.invocationCallOrder[0]!)
})

it('keeps the preview and browser draft when Create fails', async () => {
  localStorage.setItem('druks:agent-draft:member:copy:agent-1:preview', 'draft-1')
  vi.spyOn(api, 'createAgent').mockRejectedValue(new Error('An agent with this name already exists.'))
  const editor = renderEditor(member, undefined, '?duplicate=agent-1')
  await screen.findByDisplayValue('Copy of Reviewer')
  fireEvent.click(screen.getByRole('button', { name: 'Create agent' }))
  await screen.findByText('An agent with this name already exists.')
  expect(chatApi.deletePreview).not.toHaveBeenCalled()
  expect(localStorage.getItem('druks:agent-draft:member:copy:agent-1:preview')).toBe('draft-1')
  expect(screen.getByLabelText('Name')).toHaveProperty('value', 'Copy of Reviewer')
  expect(editor.location.history.at(-1)).toBe('/agents/new?duplicate=agent-1')
})

it('fills the description from examples on New and from the empty list link', async () => {
  const draft = vi.spyOn(api, 'agentFromPrompt')
  renderEditor(member, undefined, `?description=${encodeURIComponent(agentExamples[0]!.description)}`)
  expect(await screen.findByRole('textbox', { name: 'Describe the job' })).toHaveProperty('value', agentExamples[0]!.description)
  expect(screen.queryByRole('button', { name: agentExamples[0]!.label })).toBeNull()
  for (const example of agentExamples.slice(1)) {
    fireEvent.click(screen.getByRole('button', { name: example.label }))
    expect(screen.getByRole('textbox', { name: 'Describe the job' })).toHaveProperty('value', example.description)
    expect(screen.queryByRole('button', { name: example.label })).toBeNull()
    expect(screen.getByRole('button', { name: agentExamples[0]!.label })).toBeTruthy()
  }
  expect(draft).not.toHaveBeenCalled()
})

it('keeps form values after a failed draft and permits a retry', async () => {
  const draft = vi.spyOn(api, 'agentFromPrompt').mockRejectedValue(new Error('Your Chat configuration cannot draft an agent.'))
  renderEditor()
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'My draft' } })
  fireEvent.change(screen.getByRole('textbox', { name: 'Describe the job' }), { target: { value: 'Review code' } })
  fireEvent.click(screen.getByRole('button', { name: 'Fill in the form' }))
  fireEvent.click(screen.getByRole('button', { name: 'Replace' }))
  expect(await screen.findByRole('alert')).toHaveProperty('textContent', 'Your Chat configuration cannot draft an agent.')
  expect(screen.getByLabelText('Name')).toHaveProperty('value', 'My draft')
  expect(screen.getByRole('textbox', { name: 'Describe the job' })).toHaveProperty('value', 'Review code')
  draft.mockResolvedValue({ ...agent, name: 'Reviewer draft' })
  fireEvent.click(screen.getByRole('button', { name: 'Fill in the form' }))
  fireEvent.click(screen.getByRole('button', { name: 'Replace' }))
  await screen.findByText('Drafted from your description')
  expect(screen.getByLabelText('Name')).toHaveProperty('value', 'Reviewer draft')
})

it('shows instruction changes as text and changes the form only after acceptance', async () => {
  const instructions = '<script>alert(1)</script>\n\nBe specific.'
  const improve = vi.spyOn(api, 'improveAgentInstructions').mockResolvedValue({ instructions })
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue(agent)
  renderEditor(member, agent.id)
  fireEvent.click(await screen.findByRole('button', { name: 'Improve with AI' }))
  const changes = await screen.findByRole('region', { name: 'Review the changes' })
  expect(changes.querySelector('pre')!.textContent).toContain('−Be brief.')
  expect(changes.querySelector('pre')!.textContent).toContain('+<script>alert(1)</script>')
  expect(document.querySelector('script')).toBeNull()
  expect(screen.getByRole('textbox', { name: 'Instructions' }).textContent).toBe('Be brief.')
  expect(localStorage.length).toBe(0)
  expect(update).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Discard changes' }))
  expect(screen.queryByRole('region', { name: 'Review the changes' })).toBeNull()
  expect(screen.getByRole('textbox', { name: 'Instructions' }).textContent).toBe('Be brief.')
  fireEvent.click(screen.getByRole('button', { name: 'Improve with AI' }))
  fireEvent.click(await screen.findByRole('button', { name: 'Accept changes' }))
  expect(improve).toHaveBeenLastCalledWith(agent.instructions)
  expect(document.querySelector('script')).toBeNull()
  expect(update).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({ instructions })))
})

it('marks only the changed lines when the first and the last instruction lines change', async () => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, instructions: 'One\nKeep\nTwo' })
  vi.spyOn(api, 'improveAgentInstructions').mockResolvedValue({ instructions: 'First\nKeep\nSecond' })
  renderEditor(member, agent.id)
  fireEvent.click(await screen.findByRole('button', { name: 'Improve with AI' }))
  const changes = await screen.findByRole('region', { name: 'Review the changes' })
  expect(changes.querySelector('pre')!.textContent).toBe('−One\n+First\n Keep\n−Two\n+Second')
})

it.each(['changes only its activity', 'fails'])('keeps the open editor when a later agent read %s', async (outcome) => {
  const { client } = renderEditor(member, agent.id, '?tab=skills')
  fireEvent.click(await screen.findByRole('button', { name: 'Add skills' }))
  if (outcome === 'fails') vi.mocked(api.agent).mockRejectedValue(new Error('Server error'))
  else vi.mocked(api.agent).mockResolvedValue({ ...agent, activity: { ...agent.activity, runs: 3 } })
  await act(async () => { await client.invalidateQueries({ queryKey: ['agents', agent.id] }) })
  await act(async () => { await new Promise((resolve) => setTimeout(resolve)) })
  expect(screen.getByRole('dialog', { name: 'Add skills' })).toBeTruthy()
})

it('opens the editor on a new read of the agent, never on the cached one', async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000 } } })
  client.setQueryData(['agents', agent.id], { ...agent, name: 'Old name' })
  renderEditor(member, agent.id, '', client)
  expect(await screen.findByLabelText('Name')).toHaveProperty('value', agent.name)
})

it('says that the agent did not load, and does not open on the cached one', async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000 } } })
  client.setQueryData(['agents', agent.id], { ...agent, name: 'Old name' })
  vi.mocked(api.agent).mockRejectedValue(new Error('Server error'))
  renderEditor(member, agent.id, '', client)
  expect((await screen.findByRole('alert')).textContent).toContain('Could not load the agent editor.')
  expect(screen.queryByLabelText('Name')).toBeNull()
})

it('asks before replacing edits after a draft and keeps that protection through a reload', async () => {
  const draft = vi.spyOn(api, 'agentFromPrompt').mockResolvedValue(agent)
  const first = renderEditor()
  fireEvent.click(await screen.findByRole('button', { name: agentExamples[0]!.label }))
  fireEvent.click(screen.getByRole('button', { name: 'Fill in the form' }))
  await screen.findByText('Drafted from your description')
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  fireEvent.change(screen.getByRole('textbox', { name: 'Instructions in Markdown' }), { target: { value: 'Keep my instructions.' } })
  first.unmount()
  renderEditor()
  fireEvent.click(await screen.findByRole('button', { name: 'Change the description' }))
  fireEvent.click(screen.getByRole('button', { name: 'Fill in the form' }))
  const dialog = screen.getByRole('alertdialog', { name: 'Replace your edits with a new draft?' })
  fireEvent.click(within(dialog).getByRole('button', { name: 'Keep my changes' }))
  expect(draft).toHaveBeenCalledTimes(1)
  expect(screen.getByRole('textbox', { name: 'Instructions' }).textContent).toBe('Keep my instructions.')
  fireEvent.click(screen.getByRole('button', { name: 'Fill in the form' }))
  fireEvent.click(screen.getByRole('button', { name: 'Replace' }))
  await waitFor(() => expect(draft).toHaveBeenCalledTimes(2))
  await waitFor(() => expect(screen.getByRole('textbox', { name: 'Instructions' }).textContent).toBe(agent.instructions))
})

it('cleans the example URL before drafting and ignores the reply after leaving the page', async () => {
  let reply!: (value: typeof agent) => void
  vi.spyOn(api, 'agentFromPrompt').mockReturnValue(new Promise((resolve) => { reply = resolve }))
  const editor = renderEditor(member, undefined, `?description=${encodeURIComponent(agentExamples[0]!.description)}`)
  fireEvent.click(await screen.findByRole('button', { name: 'Fill in the form' }))
  expect(editor.location.history.at(-1)).toBe('/agents/new')
  const stored = localStorage.getItem('druks:agent-draft:member:new')
  editor.unmount()
  editor.location.navigate('/agents')
  await act(async () => { reply(agent) })
  expect(editor.location.history.at(-1)).toBe('/agents')
  expect(localStorage.getItem('druks:agent-draft:member:new')).toBe(stored)
})

it('lists the agents for Everyone that you can change, in name order, and saves the choice on New agent', async () => {
  const parent = { ...agent, id: 'parent', name: 'Coordinator' }
  vi.mocked(api.agents).mockResolvedValue([
    agent, parent,
    { ...agent, id: 'private', name: 'Private', isPrivate: true },
    { ...agent, id: 'theirs', name: 'Writer', ownerId: other.id, owner: other },
    { ...agent, id: 'child', name: 'Reader', parentId: parent.id },
  ])
  const create = vi.spyOn(api, 'createAgent').mockResolvedValue(agent)
  renderEditor()
  await screen.findByRole('option', { name: parent.name })
  const field = screen.getByRole('combobox', { name: /Shown under/ })
  expect(within(field).getAllByRole('option').map((option) => option.textContent)).toEqual(['No one', parent.name, agent.name])
  fireEvent.change(field, { target: { value: parent.id } })
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Helper' } })
  fireEvent.click(screen.getByRole('button', { name: 'Create agent' }))
  await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({ parentId: parent.id })))
})

it('keeps the agent of a coworker on Edit and lets the owner discard or save No one', async () => {
  const parent = { ...agent, id: 'parent', name: 'Coordinator', ownerId: other.id, owner: other }
  const child = { ...agent, parentId: parent.id }
  vi.mocked(api.agent).mockResolvedValue(child)
  vi.mocked(api.agents).mockResolvedValue([parent, child])
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue(agent)
  renderEditor(member, agent.id)
  const field = await screen.findByDisplayValue(parent.name)
  fireEvent.change(field, { target: { value: '' } })
  expect(screen.getByText('Unsaved change: shown under')).toBeTruthy()
  expect(within(field).getAllByRole('option')).toHaveLength(1)
  fireEvent.click(screen.getByRole('button', { name: 'Discard' }))
  expect(field).toHaveProperty('value', parent.id)
  fireEvent.change(field, { target: { value: '' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({ parentId: null })))
})

it('disables Shown under for an agent with agents under it and counts only the agents in the list', async () => {
  vi.mocked(api.agents).mockResolvedValue([agent, { ...agent, id: 'child', name: 'Reader', parentId: agent.id }])
  renderEditor(member, agent.id)
  await screen.findByText('1 agent is shown under Reviewer, so it cannot be shown under another agent.')
  expect(screen.getByDisplayValue('No one')).toHaveProperty('disabled', true)
})

it('keeps a chosen parent in the field when it is no longer a choice', async () => {
  const parent = { ...agent, id: 'parent', name: 'Coordinator' }
  vi.mocked(api.agents).mockResolvedValue([parent])
  const first = renderEditor()
  await screen.findByRole('option', { name: parent.name })
  fireEvent.change(screen.getByRole('combobox', { name: /Shown under/ }), { target: { value: parent.id } })
  first.unmount()
  vi.mocked(api.agents).mockResolvedValue([{ ...parent, isPrivate: true }])
  renderEditor()
  expect(await screen.findByDisplayValue(parent.name)).toHaveProperty('value', parent.id)
})

it('opens a copy with the Duplicate fields from the chosen usable agent', async () => {
  const source = { ...agent, ownerId: other.id, owner: other, parentId: 'parent' }
  vi.mocked(api.agent).mockResolvedValue(source)
  vi.mocked(api.agents).mockResolvedValue([source, { ...agent, id: 'parent', name: 'Coordinator' }])
  vi.spyOn(api, 'agentFromPrompt').mockResolvedValue({ ...agent, name: 'Drafted copy' })
  const create = vi.spyOn(api, 'createAgent')
  const { location } = renderEditor()
  fireEvent.click(await screen.findByRole('button', { name: 'Copy an existing agent' }))
  await screen.findByRole('option', { name: agent.name })
  fireEvent.change(screen.getByRole('combobox', { name: 'Copy an existing agent' }), { target: { value: agent.id } })
  await waitFor(() => expect(screen.getByLabelText('Name')).toHaveProperty('value', `Copy of ${agent.name}`))
  expect(location.history).toContain(`/agents/new?duplicate=${agent.id}`)
  expect(screen.getByDisplayValue('No one')).toBeTruthy()
  expect(screen.getByRole('radio', { name: /^Only you/ })).toHaveProperty('checked', true)
  expect(screen.getByLabelText('Description')).toHaveProperty('value', agent.description)
  expect(screen.getByLabelText('Effort')).toHaveProperty('value', agent.effort)
  expect(screen.getByRole('textbox', { name: 'Instructions' }).textContent).toBe(agent.instructions)
  expect(create).not.toHaveBeenCalled()
  fireEvent.change(screen.getByRole('textbox', { name: 'Describe the job' }), { target: { value: 'Improve this copy' } })
  fireEvent.click(screen.getByRole('button', { name: 'Fill in the form' }))
  await screen.findByText('Drafted from your description')
  expect(screen.getByLabelText('Name')).toHaveProperty('value', 'Drafted copy')
  expect(localStorage.getItem('druks:agent-draft:member:copy:agent-1')).toContain('Drafted copy')
  expect(location.history.at(-1)).toBe(`/agents/new?duplicate=${agent.id}`)
})

it('starts a new agent on the default of the installation, before the five levels', async () => {
  const create = vi.spyOn(api, 'createAgent').mockResolvedValue({ ...agent, id: 'created' })
  renderEditor()
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Helper' } })
  const runsOn = within(screen.getByRole('region', { name: 'What it runs on' }))
  const effort = runsOn.getByLabelText<HTMLSelectElement>('Effort')
  expect(runsOn.getByRole('button', { name: /^Model:/ }).compareDocumentPosition(effort)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
  expect(within(effort).getAllByRole('option').map((option) => option.textContent)).toEqual(['default · high', 'low', 'medium', 'high', 'xhigh', 'max'])
  expect(effort.value).toBe('')
  fireEvent.click(screen.getByRole('button', { name: 'Create agent' }))
  await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({ name: 'Helper', effort: null })))
})

it('opens the saved effort and saves the default as no effort', async () => {
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue({ ...agent, effort: null })
  renderEditor(member, agent.id)
  const effort = await screen.findByLabelText<HTMLSelectElement>('Effort')
  expect(effort.value).toBe('max')
  fireEvent.change(effort, { target: { value: '' } })
  expect(screen.getByText('Unsaved change: effort')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, { effort: null }))
})

it('creates with a picture, an admin channel and a harness/model pair, then opens the agent page', async () => {
  vi.spyOn(api, 'upload').mockResolvedValue(picture)
  const create = vi.spyOn(api, 'createAgent').mockResolvedValue({ ...agent, id: 'created' })
  const { location } = renderEditor(admin)
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Helper' } })
  fireEvent.change(screen.getByLabelText('Picture'), { target: { files: [new File(['png'], 'face.png', { type: 'image/png' })] } })
  await screen.findByRole('button', { name: 'Remove picture' })
  fireEvent.click(screen.getByRole('radio', { name: /^Everyone/ }))
  fireEvent.click(screen.getByRole('button', { name: /^Model:/ }))
  const opencode = await screen.findByRole('group', { name: 'OpenCode' })
  await waitFor(() => expect((within(opencode).getByRole('button', { name: /Claude Opus/ }) as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(within(opencode).getByRole('button', { name: /Claude Opus/ }))
  fireEvent.click(screen.getByRole('link', { name: 'Channels' }))
  expect(screen.getByText('People reach this agent in Druks only.')).toBeTruthy()
  fireEvent.click(await screen.findByRole('button', { name: 'Add channel' }))
  const dialog = screen.getByRole('dialog', { name: 'Add a channel' })
  expect(within(dialog).getByRole('option', { name: '#releases · Writer answers there' })).toHaveProperty('disabled', true)
  fireEvent.change(within(dialog).getByLabelText('Slack channel'), { target: { value: 'C3' } })
  fireEvent.change(within(dialog).getByLabelText(/Instructions for this channel/), { target: { value: 'Link the thread.' } })
  fireEvent.click(within(dialog).getByRole('button', { name: 'Add channel' }))
  expect(screen.getByText('“Link the thread.”')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Create agent' }))
  await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({ name: 'Helper', harness: 'opencode', model: 'anthropic/opus', picture: picture.id, channels: [{ source: 'slack', roomId: 'C3', connectionId: null, instructions: 'Link the thread.' }], isPrivate: false })))
  await waitFor(() => expect(location.history).toContain('/agents/created?created=1'))
  expect(localStorage.length).toBe(0)
})

it.each([
  ['claude', 'Model: Claude Opus · Claude Code'],
  ['opencode', 'Model: Choose a model'],
])('starts a new agent on the Settings default model only when its owner can run it (%s)', async (harness, trigger) => {
  vi.mocked(api.getSettings).mockResolvedValue({ ...settings, defaultHarness: harness })
  vi.mocked(api.providerCatalogs).mockResolvedValue([{ provider: 'anthropic', label: 'Anthropic', billing: 'api_key', models: [{ id: 'anthropic/fable', label: 'Claude Fable' }, { id: 'anthropic/opus', label: 'Claude Opus' }], fetchedAt: '' }])
  renderEditor()
  expect(await screen.findByRole('button', { name: trigger })).toBeTruthy()
})

it('lists only the models that can run the agent, and its current pick', async () => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, isPrivate: true, channels: [], harness: 'opencode' })
  renderEditor(member, agent.id)
  fireEvent.click(await screen.findByRole('button', { name: /^Model:/ }))
  await waitFor(() => expect(within(screen.getByRole('group', { name: 'OpenCode' })).getAllByRole('button')).toHaveLength(1))
  const pick = within(screen.getByRole('group', { name: 'OpenCode' })).getByRole('button', { name: /Claude Opus/ }) as HTMLButtonElement
  expect(pick.disabled).toBe(true)
  expect(pick.textContent).toContain('add the Anthropic API key')
  expect((within(screen.getByRole('group', { name: 'Claude Code' })).getByRole('button') as HTMLButtonElement).disabled).toBe(false)
  expect(screen.queryByRole('group', { name: 'Codex' })).toBeNull()
  expect(screen.queryByRole('group', { name: 'pi' })).toBeNull()
})

const keyList = { provider: 'anthropic', label: 'Anthropic', billing: 'api_key' as const, models: [{ id: 'anthropic/opus', label: 'Claude Opus' }], fetchedAt: '' }
const planList = { ...keyList, billing: 'subscription' as const, models: [{ id: 'anthropic/fable', label: 'Claude Fable' }] }

it.each([
  ['a private agent', true, [keyList, planList], /Claude Fable/],
  ['a public agent', false, [keyList, planList], /Claude Opus/],
  ['a public agent with no key', false, [planList], /Claude Fable/],
])('offers %s the models of the list that pays for it', async (_, isPrivate, catalogs, model) => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, isPrivate, channels: isPrivate ? [] : agent.channels })
  vi.mocked(api.providerCatalogs).mockResolvedValue(catalogs)
  renderEditor(member, agent.id)
  fireEvent.click(await screen.findByRole('button', { name: /^Model:/ }))
  const group = await screen.findByRole('group', { name: 'Claude Code' })
  expect(within(group).getAllByRole('button')).toHaveLength(1)
  expect(within(group).getByRole('button', { name: model })).toBeTruthy()
})

it('says that a private agent on a tool that takes no plan runs on the shared key', async () => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, isPrivate: true, channels: [], harness: 'opencode', model: 'infomaniak/kimi' })
  vi.mocked(api.agentBilling).mockResolvedValue({ method: 'api_key', providerLabel: 'Infomaniak', account: null })
  renderEditor(member, agent.id)
  expect(await screen.findByText('It runs on the shared Infomaniak API key.')).toBeTruthy()
})

it('says why each model that the list leaves out cannot run the agent', async () => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, isPrivate: true, channels: [] })
  renderEditor(member, agent.id)
  fireEvent.click(await screen.findByRole('button', { name: /^Model:/ }))
  const reasons = await screen.findAllByText(/add the Anthropic API key|No OpenAI credential/, { selector: '.agents-note span' })
  expect(reasons.map((reason) => reason.textContent)).toEqual([
    'OpenAI models on Codex: No OpenAI credential can pay for this model.',
    'Anthropic models on OpenCode: add the Anthropic API key in Settings → Providers.',
    'OpenAI models on OpenCode: add the Anthropic API key in Settings → Providers.',
  ])
})

it('lists every model with its reason when none can run the agent', async () => {
  vi.mocked(api.agentBilling).mockRejectedValue(new Error('Connect a subscription in Settings → Providers.'))
  renderEditor()
  fireEvent.click(await screen.findByRole('button', { name: /^Model:/ }))
  const menu = await screen.findByRole('dialog', { name: 'Model choices' })
  await waitFor(() => expect(within(menu).getAllByText('Connect a subscription in Settings → Providers.')).toHaveLength(4))
})

it('lets an admin remove the owner only for Everyone', async () => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, channels: [] })
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue({ ...agent, ownerId: null })
  renderEditor(admin, agent.id)
  const owner = await screen.findByLabelText('Owner')
  const privateAccess = screen.getByRole('radio', { name: /^Only the owner/ })
  fireEvent.click(privateAccess)
  expect(screen.queryByRole('option', { name: 'No owner' })).toBeNull()
  fireEvent.click(screen.getByRole('radio', { name: /^Everyone/ }))
  fireEvent.change(owner, { target: { value: '' } })
  expect(screen.getByRole('option', { name: 'No owner' })).toHaveProperty('selected', true)
  expect(privateAccess).toHaveProperty('disabled', true)
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({ ownerId: null })))
})

it('leaves the agent when an admin makes it private for its new owner', async () => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, channels: [] })
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue({ ...agent, isPrivate: true, channels: [], ownerId: other.id })
  const { location } = renderEditor(admin, agent.id)
  fireEvent.click(await screen.findByRole('radio', { name: /^Only the owner/ }))
  expect(await screen.findByText("Only member@example.com will use it, so it will run on member@example.com's Claude plan.")).toBeTruthy()
  fireEvent.change(screen.getByLabelText('Owner'), { target: { value: other.id } })
  await waitFor(() => expect(api.agentBilling).toHaveBeenCalledWith(expect.objectContaining({ ownerId: other.id, isPrivate: true })))
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({ ownerId: other.id })))
  // An admin does not see another person's private agent.
  await waitFor(() => expect(location.history.at(-1)).toBe('/agents'))
})

it('lists only chosen skills and adds, searches, removes, and cancels in the dialog', async () => {
  renderEditor(member, agent.id, '?tab=skills')
  const section = await screen.findByRole('region', { name: /Skills/ })
  expect(within(section).getByText('review')).toBeTruthy()
  expect(within(section).queryByText('testing')).toBeNull()
  fireEvent.click(within(section).getByRole('button', { name: 'Add skills' }))
  const dialog = screen.getByRole('dialog', { name: 'Add skills' })
  expect(within(dialog).getAllByRole('region').map((group) => group.getAttribute('aria-label'))).toEqual(['Chosen', 'Team skills'])
  expect(within(dialog).queryByText('deploy')).toBeNull()
  fireEvent.change(within(dialog).getByRole('searchbox'), { target: { value: 'testing' } })
  fireEvent.click(within(dialog).getByRole('checkbox', { name: /testing/ }))
  fireEvent.click(within(dialog).getByRole('button', { name: 'Done' }))
  expect(within(section).getByText('testing')).toBeTruthy()
  fireEvent.click(within(section).getByRole('button', { name: 'Remove review' }))
  fireEvent.click(within(section).getByRole('button', { name: 'Add skills' }))
  fireEvent.click(screen.getByRole('checkbox', { name: /testing/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(within(section).getByText('testing')).toBeTruthy()
  expect(within(section).queryByText('review')).toBeNull()
})

it('keeps checkbox focus when a skill moves into or out of Chosen', async () => {
  renderEditor(member, agent.id, '?tab=skills')
  fireEvent.click(await screen.findByRole('button', { name: 'Add skills' }))
  const testing = screen.getByRole('checkbox', { name: /testing/ })
  testing.focus()
  fireEvent.click(testing)
  expect(document.activeElement).toBe(screen.getByRole('checkbox', { name: /testing/ }))
  fireEvent.click(document.activeElement!)
  expect(document.activeElement).toBe(screen.getByRole('checkbox', { name: /testing/ }))
})

it.each([
  [{ fileName: 'reviewer.md', channels: [] }, 'This agent comes from a file on the server, so it is for Everyone.'],
  [{}, 'An agent with a channel is for Everyone. An admin removes its channels on the Channels tab.'],
])('keeps an agent from a file or with a channel available to Everyone', async (fields, reason) => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, ...fields })
  renderEditor(member, agent.id)
  const onlyYou = await screen.findByRole('radio', { name: /^Only you/ })
  expect(onlyYou).toHaveProperty('disabled', true)
  expect(screen.getByRole('radio', { name: /^Everyone/ })).toHaveProperty('checked', true)
  const help = screen.getByText(reason)
  expect(onlyYou.getAttribute('aria-describedby')).toBe(help.id)
})

it('keeps edits on all three tabs for one save and keeps the other search parameters', async () => {
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue(agent)
  const { location } = renderEditor(admin, agent.id, '?from=studio')
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Proofreader' } })
  fireEvent.click(screen.getByRole('link', { name: 'Skills and services' }))
  fireEvent.click(screen.getByRole('button', { name: 'Remove review' }))
  expect(screen.getByText('No skills yet. Add some.')).toBeTruthy()
  fireEvent.click(screen.getByRole('link', { name: 'Channels' }))
  expect(location.history.at(-1)).toBe('/agents/agent-1/edit?from=studio&tab=channels')
  expect(screen.getByText('· 1 of 1')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Edit Slack' }))
  const dialog = screen.getByRole('dialog', { name: 'Edit the Slack channel' })
  expect(within(dialog).queryByLabelText('Channel')).toBeNull()
  expect(within(dialog).queryByText('Apps a guest can use')).toBeNull()
  fireEvent.change(within(dialog).getByLabelText(/Instructions for this channel/), { target: { value: 'Use threads.' } })
  fireEvent.click(within(dialog).getByRole('button', { name: 'Done' }))
  expect(screen.getByText('Unsaved changes: name, skills, channels')).toBeTruthy()
  fireEvent.click(screen.getByRole('link', { name: 'Agent' }))
  expect(screen.getByLabelText('Name')).toHaveProperty('value', 'Proofreader')
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledTimes(1))
  expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({
    name: 'Proofreader', skills: [],
    channels: [{ source: 'slack', roomId: 'C1', connectionId: null, instructions: 'Use threads.', guestApps: [] }],
  }))
})

it('cancels a channel edit and lets the admin remove the channel', async () => {
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue({ ...agent, channels: [] })
  renderEditor(admin, agent.id, '?tab=channels')
  fireEvent.click(await screen.findByRole('button', { name: 'Edit Slack' }))
  fireEvent.change(screen.getByLabelText(/Instructions for this channel/), { target: { value: 'Use threads.' } })
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel' }))
  expect(screen.getByText('No instructions for this channel.')).toBeTruthy()
  expect(screen.getByText('No unsaved changes')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Edit Slack' }))
  fireEvent.click(screen.getByRole('button', { name: 'Remove channel' }))
  expect(screen.getByText('People reach this agent in Druks only.')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({ channels: [] })))
})

it('shows members the channels without admin controls', async () => {
  renderEditor(member, agent.id, '?tab=channels')
  expect(await screen.findByText('#security')).toBeTruthy()
  expect(screen.getByText('· 1')).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Add channel' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Edit Slack' })).toBeNull()
  expect(api.agentRooms).not.toHaveBeenCalled()
  expect(api.guestApps).not.toHaveBeenCalled()
  expect(api.getAppSettings).not.toHaveBeenCalled()
})

it('lets an admin select the first number for a phone channel', async () => {
  const phone = { source: 'call' as const, roomId: null, connectionId: null, instructions: 'Ask for a date.', guestApps: ['bookings'] }
  vi.mocked(api.agent).mockResolvedValue({ ...agent, channels: [{ ...phone, id: 'phone', name: null }] })
  vi.mocked(api.unlinkedNumbers).mockResolvedValue([{ sid: 'PN1', number: '+15550100' }])
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue(agent)
  renderEditor(admin, agent.id, '?tab=channels')
  expect(await screen.findByText('Needs a number')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Select a number for Phone' }))
  const dialog = within(screen.getByRole('dialog'))
  expect(dialog.getByRole('button', { name: 'Done' })).toHaveProperty('disabled', true)
  await dialog.findByRole('option', { name: '+15550100' })
  expect(dialog.getAllByRole('option')).toHaveLength(2)
  fireEvent.change(dialog.getByLabelText('Number'), { target: { value: 'PN1' } })
  fireEvent.click(dialog.getByRole('button', { name: 'Done' }))
  expect(screen.getByText('+15550100')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({
    channels: [{ ...phone, sid: 'PN1' }],
  })))
})

it('keeps the channel when its owner saves another field before it has a number', async () => {
  const whatsapp = { source: 'whatsapp' as const, roomId: null, connectionId: null, instructions: 'Ask for a date.', guestApps: ['bookings'] }
  vi.mocked(api.agent).mockResolvedValue({ ...agent, channels: [{ ...whatsapp, id: 'number', name: null }] })
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue(agent)
  renderEditor(member, agent.id, '?tab=channels')
  expect(await screen.findByText('Needs a number')).toBeTruthy()
  expect(within(screen.getByText('WhatsApp').closest('li')!).queryByRole('button')).toBeNull()
  fireEvent.click(screen.getByRole('link', { name: 'Agent' }))
  expect(screen.getByRole('radio', { name: /^Only you/ })).toHaveProperty('disabled', true)
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Reception' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, { name: 'Reception' }))
})

it('explains how to get a free Slack channel and lets an admin remove the channel', async () => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, channels: [{ ...agent.channels[0]!, roomId: null, name: null }] })
  vi.mocked(api.agentRooms).mockResolvedValue([{ id: 'C2', name: 'releases', agentId: 'agent-2', agentName: 'Writer' }])
  renderEditor(admin, agent.id, '?tab=channels')
  expect(await screen.findByText('Needs a Slack channel')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Select a Slack channel' }))
  const dialog = within(screen.getByRole('dialog'))
  expect(await dialog.findByText(/Invite the bot to a Slack channel/)).toBeTruthy()
  fireEvent.click(dialog.getByRole('button', { name: 'Remove channel' }))
  expect(screen.getByText('People reach this agent in Druks only.')).toBeTruthy()
})

it('lets the admin retry a failed number read in the channel dialog', async () => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, channels: [
    { source: 'call', id: 'phone', roomId: null, connectionId: null, instructions: '', guestApps: [], name: null },
  ] })
  vi.mocked(api.unlinkedNumbers).mockRejectedValueOnce(new Error('Read failed'))
    .mockResolvedValue([{ sid: 'PN1', number: '+15550100' }])
  renderEditor(admin, agent.id, '?tab=channels')
  fireEvent.click(await screen.findByRole('button', { name: 'Select a number for Phone' }))
  const dialog = within(screen.getByRole('dialog'))
  fireEvent.click(await dialog.findByRole('button', { name: 'Try again' }))
  expect(await dialog.findByRole('option', { name: '+15550100' })).toBeTruthy()
})

it('warns the owner before a private save and updates the badge', async () => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, channels: [] })
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue({ ...agent, isPrivate: true, channels: [] })
  renderEditor(member, agent.id)
  await screen.findByLabelText('Name')
  expect(screen.getByText('Everyone', { selector: '.druks-badge' })).toBeTruthy()
  expect(screen.getByLabelText('Owner')).toHaveProperty('textContent', member.username)
  fireEvent.click(screen.getByRole('radio', { name: /^Only you/ }))
  expect(await screen.findByText(/1 coworker who uses it loses it, in Druks and in Slack/)).toBeTruthy()
  expect(screen.getByText(/ana@example.com's daily schedule with it stops/)).toBeTruthy()
  expect(screen.getByText('(daily_review, Every day at 08:00)')).toBeTruthy()
  expect(screen.queryByText(/own_review/)).toBeNull()
  fireEvent.click(screen.getByRole('link', { name: 'Channels' }))
  expect(screen.getByText('Only you', { selector: '.druks-badge' })).toBeTruthy()
  expect(screen.getByText(/Only you can use this agent, so it has no channels/)).toBeTruthy()
  expect(screen.getByText('Unsaved change: who can use it')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, { isPrivate: true }))
})

it('lets an admin give an agent a public number that no other agent answers', async () => {
  vi.spyOn(api, 'getAppSettings').mockResolvedValue({
    allowedEfforts: [], channels: ['whatsapp'],
    apps: [{ name: 'helpdesk', description: '', icon: '', builtin: false, bot: 'helpdesk', botAccess: 'public', instructions: [], workflows: [], settings: [] }],
  })
  const number = { admin: null, isOpen: true, testPhones: [], isPhonePaired: false, identityStatus: 'resolved' as const, revokedAt: null, revokedReason: '' }
  vi.spyOn(api, 'wahaSessions').mockResolvedValue([
    { ...number, id: 'N1', number: '+41000000001', name: 'Support' },
    { ...number, id: 'N2', number: '+41000000002', name: null },
  ])
  vi.mocked(api.agents).mockResolvedValue([{ ...agent, id: 'agent-2', name: 'Writer', channels: [
    { id: 'number', source: 'whatsapp', roomId: null, connectionId: 'N1', name: '+41000000001', instructions: '', guestApps: [] },
  ] }])
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue(agent)
  renderEditor(admin, agent.id, '?tab=channels')
  fireEvent.click(await screen.findByRole('button', { name: 'Add channel' }))
  const dialog = screen.getByRole('dialog', { name: 'Add a channel' })
  expect(within(dialog).getByLabelText('Channel')).toHaveProperty('value', 'whatsapp')
  expect(await within(dialog).findByText('No app has a record for guests.')).toBeTruthy()
  expect(within(dialog).getByRole('option', { name: '+41000000001 · Support · Writer answers there' })).toHaveProperty('disabled', true)
  fireEvent.change(within(dialog).getByLabelText('Number'), { target: { value: 'N2' } })
  fireEvent.click(within(dialog).getByRole('button', { name: 'Add channel' }))
  expect(screen.getByText('· 2 of 2')).toBeTruthy()
  expect(screen.getByText('Answers anyone who writes to this number. A guest can use no app. The Bot of this number keeps its own tools.')).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Add channel' })).toBeNull()
  expect(screen.queryByText(/^No channel is free/)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({ channels: [
    { source: 'slack', roomId: 'C1', connectionId: null, instructions: '', guestApps: [] },
    { source: 'whatsapp', roomId: null, connectionId: 'N2', instructions: '' },
  ] })))
})

it('lets an admin choose the apps guests can use on a phone number', async () => {
  vi.mocked(api.unlinkedNumbers).mockResolvedValue([{ sid: 'PN1', number: '+15550100' }])
  vi.mocked(api.guestApps).mockResolvedValue([
    { name: 'book_room', title: 'Book Room' },
    { name: 'loans', title: 'Loans' },
  ])
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue(agent)
  renderEditor(admin, agent.id, '?tab=channels')
  fireEvent.click(await screen.findByRole('button', { name: 'Add channel' }))
  const dialog = within(screen.getByRole('dialog', { name: 'Add a channel' }))
  fireEvent.change(dialog.getByLabelText('Number'), { target: { value: 'PN1' } })
  expect(dialog.getByText("On this number, Reviewer works as the number's own account: no sign-ins, and a guest sees only their own rows.")).toBeTruthy()
  const apps = within(dialog.getByRole('group', { name: 'Apps a guest can use' }))
  expect(apps.getByText('A guest reaches no app.')).toBeTruthy()
  fireEvent.click(await apps.findByRole('checkbox', { name: /Book Room/ }))
  expect(apps.getByText('1 of 2')).toBeTruthy()
  expect(apps.getByText('A guest reaches 1 app, and no other.')).toBeTruthy()
  fireEvent.click(apps.getByRole('checkbox', { name: /Loans/ }))
  expect(apps.getByText('A guest reaches 2 apps, and no other.')).toBeTruthy()
  fireEvent.click(dialog.getByRole('button', { name: 'Add channel' }))
  expect(screen.getByText('Answers anyone who calls this number. A guest can use Book Room and Loans.')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Edit Phone' }))
  const edit = within(screen.getByRole('dialog', { name: 'Edit the phone number' }))
  fireEvent.click(edit.getByRole('checkbox', { name: /Loans/ }))
  fireEvent.click(edit.getByRole('button', { name: 'Done' }))
  expect(screen.getByText('Answers anyone who calls this number. A guest can use Book Room.')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({ channels: expect.arrayContaining([
    expect.objectContaining({ sid: 'PN1', guestApps: ['book_room'] }),
  ]) })))
})

it('lets an admin add a phone number and instructions and shows a refused save', async () => {
  vi.mocked(api.unlinkedNumbers).mockResolvedValue([{ sid: 'PN1', number: '+15550100' }])
  const refusal = 'This number is already linked. Remove it first.'
  const update = vi.spyOn(api, 'updateAgent').mockRejectedValue(new Error(refusal))
  renderEditor(admin, agent.id, '?tab=channels')
  fireEvent.click(await screen.findByRole('button', { name: 'Add channel' }))
  const dialog = within(screen.getByRole('dialog', { name: 'Add a channel' }))
  expect(dialog.getByRole('option', { name: 'Phone' })).toHaveProperty('selected', true)
  expect(dialog.getByText('Anyone who calls this number talks to Reviewer.')).toBeTruthy()
  expect(dialog.getByText("A voice model speaks on a call. It reads the agent's instructions and these.")).toBeTruthy()
  fireEvent.change(dialog.getByLabelText('Number'), { target: { value: 'PN1' } })
  fireEvent.change(dialog.getByLabelText(/Instructions for this channel/), { target: { value: 'Ask for the date.' } })
  fireEvent.click(dialog.getByRole('button', { name: 'Add channel' }))

  const phone = within(screen.getByText('Phone').closest('li')!)
  expect(phone.getByText('+15550100')).toBeTruthy()
  expect(phone.getByText('Answers anyone who calls this number. A guest can use no app.')).toBeTruthy()
  expect(phone.getByText('“Ask for the date.”')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  expect(await screen.findByRole('alert')).toHaveProperty('textContent', refusal)
  expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({ channels: expect.arrayContaining([
    { source: 'call', roomId: null, connectionId: null, sid: 'PN1', instructions: 'Ask for the date.' },
  ]) }))
})

it('keeps the linked number when an admin switches back to it before saving', async () => {
  const phone = { id: 'phone', source: 'call' as const, roomId: null, connectionId: 'N1', name: '+15550100', instructions: '', guestApps: ['book_room'] }
  vi.mocked(api.agent).mockResolvedValue({ ...agent, channels: [phone] })
  vi.mocked(api.unlinkedNumbers).mockResolvedValue([{ sid: 'PN2', number: '+15550101' }])
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue(agent)
  renderEditor(admin, agent.id, '?tab=channels')
  fireEvent.click(await screen.findByRole('button', { name: 'Edit Phone' }))
  const dialog = within(screen.getByRole('dialog', { name: 'Edit the phone number' }))
  expect(dialog.getByRole('option', { name: phone.name })).toHaveProperty('selected', true)
  const free = await dialog.findByRole('option', { name: '+15550101' })
  fireEvent.change(dialog.getByLabelText('Number'), { target: { value: free.getAttribute('value') } })
  fireEvent.change(dialog.getByLabelText('Number'), { target: { value: 'N1' } })
  fireEvent.change(dialog.getByLabelText(/Instructions for this channel/), { target: { value: 'Be brief.' } })
  fireEvent.click(dialog.getByRole('button', { name: 'Done' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({ channels: [
    { source: 'call', roomId: null, connectionId: 'N1', instructions: 'Be brief.', guestApps: ['book_room'] },
  ] })))
})

it('keeps unsaved fields through a remount and clears the draft on discard', async () => {
  const first = renderEditor()
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Unsaved helper' } })
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  fireEvent.change(screen.getByRole('textbox', { name: 'Instructions in Markdown' }), { target: { value: '# Keep this\n- Every word' } })
  expect(screen.getByText(/Draft saved at/)).toBeTruthy()
  first.unmount()
  const second = renderEditor()
  expect((await screen.findByLabelText('Name') as HTMLInputElement).value).toBe('Unsaved helper')
  expect(await screen.findByRole('heading', { name: 'Keep this' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  expect(screen.getByRole('textbox', { name: 'Instructions in Markdown' })).toHaveProperty('value', '# Keep this\n- Every word')
  fireEvent.click(screen.getByRole('button', { name: 'Discard draft' }))
  await waitFor(() => expect(localStorage.length).toBe(0))
  second.unmount()
  renderEditor()
  expect((await screen.findByLabelText('Name') as HTMLInputElement).value).toBe('')
})

it('keeps a failed save and refuses to save before the warning loads', async () => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, channels: [] })
  vi.spyOn(api, 'updateAgent').mockRejectedValue(new Error('The name is taken.'))
  renderEditor(member, agent.id)
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Taken name' } })
  await waitFor(() => expect((screen.getByRole('button', { name: 'Save changes' }) as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  expect(await screen.findByRole('alert')).toHaveProperty('textContent', 'The name is taken.')
  vi.mocked(api.agentUsage).mockRejectedValue(new Error('Read failed'))
  fireEvent.click(screen.getByRole('radio', { name: /^Only you/ }))
  await screen.findByText('Could not load the access warning.')
  expect((screen.getByRole('button', { name: 'Save changes' }) as HTMLButtonElement).disabled).toBe(true)
  expect(localStorage.getItem('druks:agent-draft:member:agent-1')).toContain('Taken name')
})

it.each(['private', 'rename'])('saves a %s change when the billing read fails', async (change) => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, channels: [] })
  vi.mocked(api.agentBilling).mockRejectedValue(new Error('Connect your Claude subscription.'))
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue(agent)
  renderEditor(member, agent.id)
  await screen.findAllByText('Connect your Claude subscription.')
  if (change === 'private') {
    fireEvent.click(screen.getByRole('radio', { name: /^Only you/ }))
    await screen.findByText(/1 coworker who uses it loses it/)
  } else {
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'New name' } })
  }
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, change === 'private' ? { isPrivate: true } : { name: 'New name' }))
})

it('keeps only the changed fields of a draft when the saved agent changes', async () => {
  const first = renderEditor(member, agent.id)
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Draft name' } })
  first.unmount()
  vi.mocked(api.agent).mockResolvedValue({ ...agent, description: 'Reviews every change', parentId: 'parent' })
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue(agent)
  renderEditor(member, agent.id)
  expect(await screen.findByLabelText('Name')).toHaveProperty('value', 'Draft name')
  expect(screen.getByLabelText('Description')).toHaveProperty('value', 'Reviews every change')
  expect(screen.getByText('Unsaved change: name')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, { name: 'Draft name' }))
})

it('removes a draft when edits or skill choices return to the saved values', async () => {
  renderEditor(member, agent.id, '?tab=skills')
  fireEvent.click(await screen.findByRole('button', { name: 'Add skills' }))
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(localStorage.length).toBe(0)
  fireEvent.click(screen.getByRole('button', { name: 'Add skills' }))
  fireEvent.click(screen.getByRole('checkbox', { name: /testing/ }))
  expect(localStorage.length).toBe(1)
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(localStorage.length).toBe(0)
  fireEvent.click(screen.getByRole('link', { name: 'Agent' }))
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Changed' } })
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: agent.name } })
  expect(localStorage.length).toBe(0)
})

it('offers provider setup for lowercase backend reasons', async () => {
  vi.mocked(api.agentBilling).mockRejectedValue(new Error('add the Anthropic API key in Settings → Providers.'))
  const { location } = renderEditor()
  fireEvent.click(await screen.findByRole('button', { name: /^Model:/ }))
  fireEvent.click(await screen.findByRole('button', { name: 'Add a provider key' }))
  expect(location.history).toContain('/settings/providers')
})

it('keeps the exact source through view switches and an unrelated save', async () => {
  const instructions = '\nTitle\n=====\n\n[Guide][guide]\n\n[guide]: https://example.com\n\n*   Keep **every** word.\n\n'
  vi.mocked(api.agent).mockResolvedValue({ ...agent, instructions })
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue({ ...agent, instructions })
  renderEditor(member, agent.id)
  expect(await screen.findByRole('heading', { name: 'Title' })).toBeTruthy()
  const editor = (screen.getByRole('textbox', { name: 'Instructions' }) as TiptapEditorHTMLElement).editor!
  act(() => { editor.commands.focus('end', { scrollIntoView: false }) })
  act(() => { editor.commands.blur() })
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  expect(screen.getByRole('textbox', { name: 'Instructions in Markdown' })).toHaveProperty('value', instructions)
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  expect(localStorage.length).toBe(0)
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Renamed' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, { name: 'Renamed' }))
})

it('shows source edits as formatted text and restores the saved instructions on discard', async () => {
  renderEditor(member, agent.id)
  fireEvent.click(await screen.findByRole('button', { name: 'Markdown' }))
  const instructions = '# New heading\n\n- New item\n'
  fireEvent.change(screen.getByRole('textbox', { name: 'Instructions in Markdown' }), { target: { value: instructions } })
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  expect(screen.getByRole('heading', { name: 'New heading', level: 1 })).toBeTruthy()
  expect(within(screen.getByRole('textbox', { name: 'Instructions' })).getByRole('listitem').textContent).toBe('New item')
  fireEvent.click(screen.getByRole('button', { name: 'Discard' }))
  expect(screen.getByRole('textbox', { name: 'Instructions' }).textContent).toBe(agent.instructions)
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  expect(screen.getByRole('textbox', { name: 'Instructions in Markdown' })).toHaveProperty('value', agent.instructions)
  expect(localStorage.length).toBe(0)
})

it.each(['create', 'save', 'discard', 'delete'])('finishes %s when browser storage is blocked', async (action) => {
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('Storage blocked') })
  vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => { throw new Error('Storage blocked') })
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  const create = vi.spyOn(api, 'createAgent').mockResolvedValue({ ...agent, id: 'created' })
  vi.spyOn(api, 'updateAgent').mockResolvedValue(agent)
  vi.spyOn(api, 'deleteAgent').mockResolvedValue(undefined)
  const { location } = renderEditor(member, action === 'create' ? undefined : agent.id)
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Changed' } })
  fireEvent.click(screen.getByRole('button', { name: { create: 'Create agent', save: 'Save changes', discard: 'Discard', delete: 'Delete agent' }[action] }))
  if (action === 'delete') {
    await screen.findByText(/Its 3 conversations are deleted/)
    fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Delete agent' }))
  }
  if (action === 'discard') {
    expect(screen.getByLabelText('Name')).toHaveProperty('value', agent.name)
  } else {
    await waitFor(() => expect(location.history).toContain(action === 'create' ? '/agents/created?created=1' : action === 'save' ? `/agents/${agent.id}` : '/agents'))
    if (action === 'create') expect(create).toHaveBeenCalledTimes(1)
  }
  expect(screen.queryAllByRole('alert').every((alert) => alert.textContent === 'The browser could not keep this preview. It will not reopen after you leave.')).toBe(true)
})

it('keeps the id of a New agent preview from its first reply, without a read before it', async () => {
  const preview: Conversation = { id: 'preview-1', title: null, isPinned: false, kind: 'preview', source: 'web', userId: null, userName: '', createdAt: '2026-12-01T10:00:00Z', lastMessageAt: '2026-12-01T10:00:00Z', messageCount: 0, activeMessageId: null, agentId: 'draft-1', agentName: null, deletedAt: null, costUsd: 0, messages: [] }
  vi.stubGlobal('WebSocket', class { close() {} })
  vi.spyOn(chatApi, 'get').mockResolvedValue(preview)
  vi.spyOn(chatApi, 'listActiveRuns').mockResolvedValue([])
  vi.spyOn(chatApi, 'listStatuses').mockResolvedValue([])
  const send = vi.spyOn(chatApi, 'preview').mockResolvedValue(preview)
  renderEditor()
  await waitFor(() => expect(screen.getByLabelText('Message')).toHaveProperty('disabled', false))
  expect(chatApi.getPreview).not.toHaveBeenCalled()
  vi.mocked(chatApi.getPreview).mockResolvedValue(preview)
  fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'Hello' } })
  fireEvent.click(screen.getByRole('button', { name: 'Send' }))
  await waitFor(() => expect(localStorage.getItem('druks:agent-draft:member:new:preview')).toBe('draft-1'))
  expect(send).toHaveBeenCalledWith(null, expect.objectContaining({ model: 'anthropic/opus' }), 'Hello')
})

it('reads a stored New agent preview and deletes it on Discard', async () => {
  localStorage.setItem('druks:agent-draft:member:copy:agent-1:preview', 'draft-1')
  const copy = renderEditor(member, undefined, '?duplicate=agent-1')
  await waitFor(() => expect(chatApi.getPreview).toHaveBeenCalledWith('draft-1'))
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'My copy' } })
  fireEvent.click(screen.getByRole('button', { name: 'Discard draft' }))
  await waitFor(() => expect(copy.location.history.at(-1)).toBe('/agents'))
  expect(chatApi.deletePreview).toHaveBeenCalledWith('draft-1')
  expect(localStorage.getItem('druks:agent-draft:member:copy:agent-1:preview')).toBeNull()
})

it('keeps a saved agent preview on Discard', async () => {
  renderEditor(member, agent.id)
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Changed' } })
  fireEvent.click(screen.getByRole('button', { name: 'Discard' }))
  await waitFor(() => expect(screen.getByLabelText('Name')).toHaveProperty('value', agent.name))
  expect(chatApi.getPreview).toHaveBeenCalledWith(agent.id)
  expect(chatApi.deletePreview).not.toHaveBeenCalled()
})
