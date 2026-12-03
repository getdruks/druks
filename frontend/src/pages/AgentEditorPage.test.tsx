import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { TiptapEditorHTMLElement } from '@tiptap/core'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Router } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { api } from '../api/client'
import type { Account, AgentListEntry } from '../api/types'
import { chatApi } from '../chat/api'
import { agentExamples } from '../lib/agents'
import { AgentEditorPage } from './AgentEditorPage'

const admin: Account = { id: 'admin', username: 'admin@example.com', isDefault: true, role: 'admin' }
const member: Account = { id: 'member', username: 'member@example.com', isDefault: false, role: 'member' }
const other: Account = { id: 'other', username: 'ana@example.com', isDefault: false, role: 'member' }
const agent: AgentListEntry = { id: 'agent-1', name: 'Reviewer', description: 'Reviews code', instructions: 'Be brief.', skills: ['review'], harness: 'claude', model: 'anthropic/opus', isPrivate: false, ownerId: member.id, channelId: 'C1', picture: null, owner: member, modelLabel: 'Claude Opus', activity: { runs: 0, costUsd: 0, people: 0, lastAskAt: null }, billing: null, channelName: null }
const picture = { id: 'picture', name: 'face.png', contentType: 'image/png', size: 3, url: '/api/files/picture' }

function renderEditor(account = member, id?: string, search = '') {
  const location = memoryLocation({ path: id ? `/agents/${id}/edit` : `/agents/new${search}`, record: true })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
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
  vi.spyOn(api, 'skillCollections').mockResolvedValue([{ id: 'skills', name: 'Team skills', source: 'https://example.com/skills', updatedAt: '', skills: [
    { name: 'review', description: 'Review code', enabled: true, updatedAt: '' },
    { name: 'testing', description: 'Test code', enabled: true, updatedAt: '' },
    { name: 'deploy', description: 'Deploy code', enabled: false, updatedAt: '' },
  ] }])
  vi.spyOn(api, 'harnesses').mockResolvedValue([
    { name: 'claude', provider: 'anthropic', billingOptions: ['api_key', 'subscription'], hasChat: true },
    { name: 'codex', provider: 'openai', billingOptions: ['api_key', 'subscription'], hasChat: true },
    { name: 'opencode', provider: null, billingOptions: ['api_key'], hasChat: true },
    { name: 'pi', provider: null, billingOptions: ['api_key'], hasChat: false },
  ])
  vi.spyOn(api, 'providers').mockResolvedValue([
    { id: 'anthropic', label: 'Anthropic', billingOptions: ['api_key', 'subscription'], signIn: '' },
    { id: 'openai', label: 'OpenAI', billingOptions: ['api_key', 'subscription'], signIn: '' },
  ])
  vi.spyOn(api, 'providerCatalogs').mockResolvedValue([
    { provider: 'anthropic', label: 'Anthropic', models: [{ id: 'anthropic/opus', label: 'Claude Opus' }], fetchedAt: '' },
    { provider: 'openai', label: 'OpenAI', models: [{ id: 'openai/gpt', label: 'GPT' }], fetchedAt: '' },
  ])
  vi.spyOn(api, 'agentBilling').mockImplementation(async (input) => {
    if (input.isPrivate && input.harness === 'opencode') throw new Error('OpenCode runs on an API key only. Choose Everyone or another harness.')
    if (input.model === 'openai/gpt') throw new Error('No OpenAI credential can pay for this model.')
    return { method: input.isPrivate ? 'subscription' : 'api_key', providerLabel: 'Anthropic', account: input.isPrivate ? member : null }
  })
  vi.spyOn(api, 'agentChannels').mockResolvedValue([
    { id: 'C1', name: 'security', agentId: agent.id, agentName: agent.name },
    { id: 'C2', name: 'releases', agentId: 'agent-2', agentName: 'Writer' },
    { id: 'C3', name: 'sales', agentId: null, agentName: null },
  ])
  vi.spyOn(api, 'agentUsage').mockResolvedValue({
    runs: { running: 0, waiting: 0, waitingForYou: 0 },
    conversations: [{ account: member }, { account: other }],
    schedules: [{ id: 'own', tool: 'own_review', cron: '0 9 * * *', account: member }, { id: 'theirs', tool: 'daily_review', cron: '0 8 * * *', account: other }],
    channelId: 'C1', channelName: 'security',
  })
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('fills the form from a description, keeps a browser draft, and saves only on Create', async () => {
  const proposal = {
    name: 'Researcher', description: '<img src=x onerror=alert(1)>', instructions: '<script>alert(1)</script>',
    skills: ['testing'], harness: 'claude', model: 'anthropic/opus', isPrivate: false,
    ownerId: other.id, channelId: 'C2', picture,
  }
  const draft = vi.spyOn(api, 'agentFromPrompt').mockResolvedValue(proposal)
  const create = vi.spyOn(api, 'createAgent').mockResolvedValue(agent)
  const first = renderEditor(admin)
  fireEvent.change(await screen.findByRole('textbox', { name: 'Describe the job' }), { target: { value: 'Research companies' } })
  fireEvent.click(screen.getByRole('button', { name: 'Fill in the form' }))
  await screen.findByText('Drafted from your description')
  expect(draft).toHaveBeenCalledWith('Research companies', { harness: 'claude', model: 'anthropic/opus', isPrivate: true })
  expect(screen.getByLabelText('Name')).toHaveProperty('value', proposal.name)
  expect(screen.getByLabelText('Description')).toHaveProperty('value', proposal.description)
  expect(screen.getByRole('radio', { name: /^Everyone/ })).toHaveProperty('checked', true)
  expect(screen.getByText('testing', { selector: 'code' })).toBeTruthy()
  expect(document.querySelector('script, img')).toBeNull()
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
    skills: proposal.skills, harness: proposal.harness, model: proposal.model, isPrivate: false,
    picture: null, channelId: null,
  }))
  expect(localStorage.length).toBe(0)
  expect(chatApi.deletePreview).toHaveBeenCalledWith(vi.mocked(chatApi.getPreview).mock.calls[0]![0])
  expect(vi.mocked(chatApi.deletePreview).mock.invocationCallOrder[0]).toBeGreaterThan(create.mock.invocationCallOrder[0]!)
})

it('keeps the preview and browser draft when Create fails', async () => {
  vi.spyOn(api, 'createAgent').mockRejectedValue(new Error('An agent with this name already exists.'))
  const editor = renderEditor(member, undefined, '?duplicate=agent-1')
  await screen.findByDisplayValue('Copy of Reviewer')
  const key = localStorage.getItem('druks:agent-draft:member:copy:agent-1:preview')
  fireEvent.click(screen.getByRole('button', { name: 'Create agent' }))
  await screen.findByText('An agent with this name already exists.')
  expect(chatApi.deletePreview).not.toHaveBeenCalled()
  expect(localStorage.getItem('druks:agent-draft:member:copy:agent-1:preview')).toBe(key)
  expect(screen.getByLabelText('Name')).toHaveProperty('value', 'Copy of Reviewer')
  expect(editor.location.history.at(-1)).toBe('/agents/new?duplicate=agent-1')
})

it.each(['pending', 'failed'])('finishes Create while preview cleanup is %s', async (cleanupState) => {
  let finishCleanup!: () => void
  if (cleanupState === 'pending') {
    vi.mocked(chatApi.deletePreview).mockReturnValue(new Promise<void>((resolve) => { finishCleanup = resolve }))
  } else {
    vi.mocked(chatApi.deletePreview).mockRejectedValue(new Error('The cleanup failed.'))
  }
  let finishCreate!: (saved: AgentListEntry) => void
  vi.spyOn(api, 'createAgent').mockReturnValue(new Promise((resolve) => { finishCreate = resolve }))
  const editor = renderEditor(member, undefined, '?duplicate=agent-1')
  await screen.findByDisplayValue('Copy of Reviewer')
  const key = localStorage.getItem('druks:agent-draft:member:copy:agent-1:preview')
  fireEvent.click(screen.getByRole('button', { name: 'Create agent' }))
  expect(chatApi.deletePreview).not.toHaveBeenCalled()
  await act(async () => { finishCreate(agent) })
  await waitFor(() => expect(editor.location.history.at(-1)).toBe(`/agents/${agent.id}?created=1`))
  expect(chatApi.deletePreview).toHaveBeenCalledWith(key)
  expect(localStorage.getItem('druks:agent-draft:member:copy:agent-1:preview')).toBeNull()
  expect(screen.queryByText('The cleanup failed.')).toBeNull()
  if (cleanupState === 'pending') await act(async () => { finishCleanup() })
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
  vi.mocked(api.agent).mockResolvedValue({ ...agent, skills: [] })
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue(agent)
  renderEditor(member, agent.id)
  fireEvent.click(await screen.findByRole('button', { name: 'Improve with AI' }))
  const changes = await screen.findByRole('region', { name: 'Review the changes' })
  expect(screen.getByText('No skills yet. Add some.')).toBeTruthy()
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
  const { client } = renderEditor(member, agent.id)
  fireEvent.click(await screen.findByRole('button', { name: 'Add skills' }))
  if (outcome === 'fails') vi.mocked(api.agent).mockRejectedValue(new Error('Server error'))
  else vi.mocked(api.agent).mockResolvedValue({ ...agent, activity: { ...agent.activity, runs: 3 } })
  await act(async () => { await client.invalidateQueries({ queryKey: ['agents', agent.id] }) })
  await act(async () => { await new Promise((resolve) => setTimeout(resolve)) })
  expect(screen.getByRole('dialog', { name: 'Add skills' })).toBeTruthy()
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

it('opens a copy with the Duplicate fields from the chosen usable agent', async () => {
  vi.spyOn(api, 'agents').mockResolvedValue([{ ...agent, ownerId: other.id, owner: other }])
  vi.spyOn(api, 'agentFromPrompt').mockResolvedValue({ ...agent, name: 'Drafted copy' })
  const create = vi.spyOn(api, 'createAgent')
  const { location } = renderEditor()
  fireEvent.click(await screen.findByRole('button', { name: 'Copy an existing agent' }))
  await screen.findByRole('option', { name: agent.name })
  fireEvent.change(screen.getByRole('combobox', { name: 'Copy an existing agent' }), { target: { value: agent.id } })
  await waitFor(() => expect(screen.getByLabelText('Name')).toHaveProperty('value', `Copy of ${agent.name}`))
  expect(location.history).toContain(`/agents/new?duplicate=${agent.id}`)
  expect(screen.getByRole('radio', { name: /^Only you/ })).toHaveProperty('checked', true)
  expect(screen.getByLabelText('Description')).toHaveProperty('value', agent.description)
  expect(screen.getByRole('textbox', { name: 'Instructions' }).textContent).toBe(agent.instructions)
  expect(create).not.toHaveBeenCalled()
  fireEvent.change(screen.getByRole('textbox', { name: 'Describe the job' }), { target: { value: 'Improve this copy' } })
  fireEvent.click(screen.getByRole('button', { name: 'Fill in the form' }))
  await screen.findByText('Drafted from your description')
  expect(screen.getByLabelText('Name')).toHaveProperty('value', 'Drafted copy')
  expect(localStorage.getItem('druks:agent-draft:member:copy:agent-1')).toContain('Drafted copy')
  expect(location.history.at(-1)).toBe(`/agents/new?duplicate=${agent.id}`)
})

it('creates with a picture, an admin channel and a harness/model pair, then opens the agent page', async () => {
  vi.spyOn(api, 'upload').mockResolvedValue(picture)
  const create = vi.spyOn(api, 'createAgent').mockResolvedValue({ ...agent, id: 'created' })
  const { location } = renderEditor(admin)
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Helper' } })
  fireEvent.change(screen.getByLabelText('Picture'), { target: { files: [new File(['png'], 'face.png', { type: 'image/png' })] } })
  await screen.findByRole('button', { name: 'Remove picture' })
  fireEvent.click(screen.getByRole('radio', { name: /^Everyone/ }))
  await screen.findByRole('option', { name: '#sales' })
  fireEvent.change(screen.getByLabelText(/Slack channel/), { target: { value: 'C3' } })
  fireEvent.click(screen.getByRole('button', { name: /^Model:/ }))
  const opencode = await screen.findByRole('group', { name: 'OpenCode' })
  await waitFor(() => expect((within(opencode).getByRole('button', { name: /Claude Opus/ }) as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(within(opencode).getByRole('button', { name: /Claude Opus/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Create agent' }))
  await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({ name: 'Helper', harness: 'opencode', model: 'anthropic/opus', picture: picture.id, channelId: 'C3', isPrivate: false })))
  await waitFor(() => expect(location.history).toContain('/agents/created?created=1'))
  expect(localStorage.length).toBe(0)
})

it('shows harness groups and the reasons that choices cannot run', async () => {
  renderEditor()
  fireEvent.click(await screen.findByRole('button', { name: /^Model:/ }))
  expect(await screen.findByRole('group', { name: 'Claude Code' })).toBeTruthy()
  const codex = screen.getByRole('group', { name: 'Codex' })
  const opencode = screen.getByRole('group', { name: 'OpenCode' })
  expect(await within(codex).findByText('No OpenAI credential can pay for this model.')).toBeTruthy()
  expect((within(codex).getByRole('button') as HTMLButtonElement).disabled).toBe(true)
  expect((await within(opencode).findAllByText(/OpenCode runs on an API key only/)).length).toBe(2)
  expect(screen.queryByRole('group', { name: 'pi' })).toBeNull()
})

it('uses the billing of the owner when an admin edits and changes the owner', async () => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, isPrivate: true, channelId: null })
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue(agent)
  renderEditor(admin, agent.id)
  expect(await screen.findByText("Only member@example.com can use it, so it runs on member@example.com's Claude plan.")).toBeTruthy()
  expect(screen.getByRole('radio', { name: /^Only the owner/ })).toHaveProperty('checked', true)
  fireEvent.change(screen.getByLabelText('Owner'), { target: { value: other.id } })
  await waitFor(() => expect(api.agentBilling).toHaveBeenCalledWith(expect.objectContaining({ ownerId: other.id, isPrivate: true })))
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({ ownerId: other.id })))
})

it('lists only chosen skills and adds, searches, removes, and cancels in the dialog', async () => {
  renderEditor(member, agent.id)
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
  renderEditor(member, agent.id)
  fireEvent.click(await screen.findByRole('button', { name: 'Add skills' }))
  const testing = screen.getByRole('checkbox', { name: /testing/ })
  testing.focus()
  fireEvent.click(testing)
  expect(document.activeElement).toBe(screen.getByRole('checkbox', { name: /testing/ }))
  fireEvent.click(document.activeElement!)
  expect(document.activeElement).toBe(screen.getByRole('checkbox', { name: /testing/ }))
})

it('marks taken channels and warns the member before a private save clears the channel', async () => {
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue({ ...agent, isPrivate: true, channelId: null })
  const rendered = renderEditor(admin, agent.id)
  expect((await screen.findByRole('option', { name: '#releases · Writer answers there' }) as HTMLOptionElement).disabled).toBe(true)
  rendered.unmount()
  renderEditor(member, agent.id)
  await screen.findByLabelText('Name')
  expect(screen.queryByRole('combobox', { name: /Slack channel/ })).toBeNull()
  expect(await screen.findByText('#security')).toBeTruthy()
  expect(screen.getByLabelText('Owner')).toHaveProperty('textContent', member.username)
  fireEvent.click(screen.getByRole('radio', { name: /^Only you/ }))
  expect(await screen.findByText(/1 coworker who uses it loses it, in Druks and in Slack/)).toBeTruthy()
  expect(screen.getByText(/ana@example.com's daily schedule with it stops/)).toBeTruthy()
  expect(screen.getByText('(daily_review, Every day at 08:00)')).toBeTruthy()
  expect(screen.queryByText(/own_review/)).toBeNull()
  expect(screen.getByText(/In #security, @Druks answers as plain Druks again/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({ isPrivate: true, channelId: null })))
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
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining(
    change === 'private' ? { isPrivate: true, channelId: null } : { name: 'New name' },
  )))
})

it('drops an old draft when the saved agent changes', async () => {
  const first = renderEditor(member, agent.id)
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Old draft' } })
  first.unmount()
  vi.mocked(api.agent).mockResolvedValue({ ...agent, model: 'anthropic/sonnet', isPrivate: true, channelId: null })
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue(agent)
  renderEditor(member, agent.id)
  expect(await screen.findByLabelText('Name')).toHaveProperty('value', agent.name)
  expect(localStorage.length).toBe(0)
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'New draft' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({ model: 'anthropic/sonnet', isPrivate: true })))
})

it('keeps a New agent draft when the catalog selects a new initial model', async () => {
  const first = renderEditor()
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Unsaved helper' } })
  first.unmount()
  vi.mocked(api.providerCatalogs).mockResolvedValue([
    { provider: 'anthropic', label: 'Anthropic', fetchedAt: '', models: [
      { id: 'anthropic/sonnet', label: 'Claude Sonnet' },
      { id: 'anthropic/opus', label: 'Claude Opus' },
    ] },
  ])

  renderEditor()

  expect(await screen.findByLabelText('Name')).toHaveProperty('value', 'Unsaved helper')
  expect(screen.getByRole('button', { name: 'Model: Claude Opus · Claude Code' })).toBeTruthy()
})

it('removes a draft when edits or skill choices return to the saved values', async () => {
  renderEditor(member, agent.id)
  fireEvent.click(await screen.findByRole('button', { name: 'Add skills' }))
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(localStorage.length).toBe(0)
  fireEvent.click(screen.getByRole('button', { name: 'Add skills' }))
  fireEvent.click(screen.getByRole('checkbox', { name: /testing/ }))
  expect(localStorage.length).toBe(1)
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(localStorage.length).toBe(0)
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Changed' } })
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: agent.name } })
  expect(localStorage.length).toBe(0)
})

it('checks each harness and provider once, only while the picker is open', async () => {
  vi.mocked(api.providerCatalogs).mockResolvedValue([
    { provider: 'anthropic', label: 'Anthropic', fetchedAt: '', models: Array.from({ length: 100 }, (_, index) => ({ id: `anthropic/model-${index}`, label: `Claude ${index}` })) },
    { provider: 'openai', label: 'OpenAI', fetchedAt: '', models: [{ id: 'openai/gpt', label: 'GPT' }] },
  ])
  renderEditor(admin, agent.id)
  await screen.findByText('Everyone can use it, so it runs on the shared Anthropic API key.')
  expect(api.agentBilling).toHaveBeenCalledTimes(1)
  vi.mocked(api.agentBilling).mockClear()
  fireEvent.click(screen.getByRole('button', { name: /^Model:/ }))
  const claude = await screen.findByRole('group', { name: 'Claude Code' })
  await waitFor(() => expect(within(claude).getByRole('button', { name: /^Claude 99/ })).toHaveProperty('disabled', false))
  expect(api.agentBilling).toHaveBeenCalledTimes(4)
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(screen.queryByRole('dialog', { name: 'Model choices' })).toBeNull()
  vi.mocked(api.agentBilling).mockClear()
  fireEvent.click(screen.getByRole('radio', { name: /^Only the owner/ }))
  expect(screen.getByText('What changes when only the owner can use it')).toBeTruthy()
  await screen.findByText("Only member@example.com will use it, so it will run on member@example.com's Claude plan.")
  expect(api.agentBilling).toHaveBeenCalledTimes(1)
  vi.mocked(api.agentBilling).mockClear()
  fireEvent.change(screen.getByLabelText('Owner'), { target: { value: other.id } })
  await waitFor(() => expect(api.agentBilling).toHaveBeenCalledWith(expect.objectContaining({ ownerId: other.id })))
  expect(api.agentBilling).toHaveBeenCalledTimes(1)
})

it('offers provider setup for lowercase backend reasons', async () => {
  vi.mocked(api.agentBilling).mockRejectedValue(new Error('add the Anthropic API key in Settings → Providers.'))
  const { location } = renderEditor()
  fireEvent.click(await screen.findByRole('button', { name: /^Model:/ }))
  fireEvent.click(await screen.findByRole('button', { name: 'Add a provider key' }))
  expect(location.history).toContain('/settings/providers')
})

it('starts New with a model and the screen copy', async () => {
  renderEditor()
  expect(await screen.findByRole('button', { name: 'Model: Claude Opus · Claude Code' })).toBeTruthy()
  expect(await screen.findByText('Only you can use it, so it runs on your Claude plan.')).toBeTruthy()
  expect(screen.getByRole('textbox', { name: 'Instructions' }).querySelector('[data-placeholder]')?.getAttribute('data-placeholder')).toBe('Say who the agent is, how it works, and what it must never do.')
  expect(screen.getByText('Type # for a heading or - for a list. Druks keeps it as Markdown.')).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Cancel' })).toBeTruthy()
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
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({ instructions })))
})

it('saves formatted edits as markdown and reopens them unchanged', async () => {
  const create = vi.spyOn(api, 'createAgent').mockImplementation(async (input) => ({ ...agent, ...input, picture: null }))
  const first = renderEditor()
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Helper' } })
  const editor = screen.getByRole('textbox', { name: 'Instructions' })
  fireEvent.input(editor, { target: { innerHTML: '<h2>Review</h2><p>Be <strong>brief</strong>.</p>' } })
  await screen.findByText('## Review\n\nBe **brief**.'.length + ' characters')
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  const instructions = '## Review\n\nBe **brief**.'
  expect(screen.getByRole('textbox', { name: 'Instructions in Markdown' })).toHaveProperty('value', instructions)
  fireEvent.click(screen.getByRole('button', { name: 'Create agent' }))
  await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({ instructions })))
  first.unmount()
  vi.mocked(api.agent).mockResolvedValue({ ...agent, instructions })
  renderEditor(member, agent.id)
  expect(await screen.findByRole('heading', { name: 'Review' })).toBeTruthy()
  expect(screen.getByText('brief').tagName).toBe('STRONG')
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  expect(screen.getByRole('textbox', { name: 'Instructions in Markdown' })).toHaveProperty('value', instructions)
  expect(localStorage.length).toBe(0)
})

it('saves source edits and drafts without changing a table, role tags or a deep heading', async () => {
  const instructions = 'Edit here.\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n<role>\nYou are X.\n</role>\n\n#### Deep heading\n'
  vi.mocked(api.agent).mockResolvedValue({ ...agent, instructions })
  const update = vi.spyOn(api, 'updateAgent').mockResolvedValue({ ...agent, instructions: `X${instructions}` })
  renderEditor(member, agent.id)
  const source = await screen.findByRole('textbox', { name: 'Instructions in Markdown' })
  expect(source).toHaveProperty('value', instructions)
  expect(source.getAttribute('aria-describedby')).toBe('agent-instructions-help agent-instructions-markdown-help')
  expect(document.getElementById('agent-instructions-markdown-help')?.textContent).toBe('This text has parts that the formatted view cannot show. Edit it as Markdown.')
  expect(localStorage.length).toBe(0)
  fireEvent.change(source, { target: { value: `X${instructions}` } })
  expect(localStorage.getItem('druks:agent-draft:member:agent-1')).toContain(JSON.stringify(`X${instructions}`))
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(agent.id, expect.objectContaining({ instructions: `X${instructions}` })))
})

it('clears the draft and save state after typing and deleting one letter', async () => {
  const instructions = '## Instructions\nBe brief.\n\n## Rules\n*   Keep the source.\n'
  vi.mocked(api.agent).mockResolvedValue({ ...agent, instructions })
  renderEditor(member, agent.id)
  const editor = (await screen.findByRole('textbox', { name: 'Instructions' }) as TiptapEditorHTMLElement).editor!
  act(() => { editor.view.dispatch(editor.state.tr.insertText('X', 1)) })
  expect(localStorage.length).toBe(1)
  act(() => { editor.view.dispatch(editor.state.tr.delete(1, 2)) })
  expect(screen.getByText('No unsaved changes')).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Save changes' })).toHaveProperty('disabled', true)
  expect(localStorage.length).toBe(0)
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  expect(screen.getByRole('textbox', { name: 'Instructions in Markdown' })).toHaveProperty('value', instructions)
})

it('saves typed instruction text exactly and reopens hard breaks without new blocks', async () => {
  const text = 'Wrap the answer in <answer> tags. Use GITHUB_TOKEN & R&D. Path C:\\tmp. 1 < 2 > 0.'
  const create = vi.spyOn(api, 'createAgent').mockImplementation(async (input) => ({ ...agent, ...input, picture: null }))
  const first = renderEditor()
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Helper' } })
  const editor = (screen.getByRole('textbox', { name: 'Instructions' }) as TiptapEditorHTMLElement).editor!
  act(() => { editor.commands.insertContent({ type: 'text', text }) })
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  expect(screen.getByRole('textbox', { name: 'Instructions in Markdown' })).toHaveProperty('value', text)
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  act(() => {
    editor.commands.splitBlock()
    editor.commands.insertContent('Options:')
    editor.commands.setHardBreak()
    editor.commands.insertContent({ type: 'text', text: '- one' })
    editor.commands.setHardBreak()
    editor.commands.insertContent({ type: 'text', text: '# not a heading' })
  })
  const document = editor.state.doc.toJSON()
  const instructions = `${text}\n\nOptions:  \n\\- one  \n\\# not a heading`
  fireEvent.click(screen.getByRole('button', { name: 'Create agent' }))
  await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({ instructions })))
  first.unmount()
  vi.mocked(api.agent).mockResolvedValue({ ...agent, instructions })
  renderEditor(member, agent.id)
  const reopened = (await screen.findByRole('textbox', { name: 'Instructions' }) as TiptapEditorHTMLElement).editor!
  expect(reopened.state.doc.toJSON()).toEqual(document)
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
    await screen.findByText(/Its 2 conversations are deleted/)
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

it('copies a coworker agent into New agent with private access and no picture or channel', async () => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, picture })
  const create = vi.spyOn(api, 'createAgent').mockResolvedValue({ ...agent, id: 'copy' })
  renderEditor(other, undefined, '?duplicate=agent-1')
  expect(await screen.findByLabelText('Name')).toHaveProperty('value', 'Copy of Reviewer')
  expect(screen.getByLabelText('Description')).toHaveProperty('value', agent.description)
  expect(screen.getByRole('textbox', { name: 'Instructions' }).textContent).toBe(agent.instructions)
  expect(screen.getByRole('radio', { name: /^Only you/ })).toHaveProperty('checked', true)
  expect(screen.queryByRole('button', { name: 'Remove picture' })).toBeNull()
  expect(screen.queryByLabelText('Owner')).toBeNull()
  await waitFor(() => expect(api.agentBilling).toHaveBeenCalledWith({ harness: agent.harness, model: agent.model, isPrivate: true, ownerId: other.id }))
  fireEvent.click(screen.getByRole('button', { name: 'Create agent' }))
  await waitFor(() => expect(create).toHaveBeenCalledExactlyOnceWith({
    name: 'Copy of Reviewer', description: agent.description, instructions: agent.instructions,
    skills: agent.skills, harness: agent.harness, model: agent.model, isPrivate: true, picture: null, channelId: null,
  }))
})

it('explains why a copied model cannot run for Only you', async () => {
  vi.mocked(api.agent).mockResolvedValue({ ...agent, harness: 'opencode' })
  renderEditor(member, undefined, '?duplicate=agent-1')
  expect(await screen.findAllByText('OpenCode runs on an API key only. Choose Everyone or another harness.')).toHaveLength(2)
  expect(screen.getByRole('radio', { name: /^Only you/ })).toHaveProperty('checked', true)
})

it('keeps new and copied drafts apart and restores each in its own form', async () => {
  const fresh = renderEditor()
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'New draft' } })
  const savedNew = localStorage.getItem('druks:agent-draft:member:new')
  fresh.unmount()
  const copy = renderEditor(member, undefined, '?duplicate=agent-1')
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Copy draft' } })
  expect(localStorage.getItem('druks:agent-draft:member:new')).toBe(savedNew)
  copy.unmount()
  const restoredNew = renderEditor()
  expect(await screen.findByLabelText('Name')).toHaveProperty('value', 'New draft')
  restoredNew.unmount()
  renderEditor(member, undefined, '?duplicate=agent-1')
  expect(await screen.findByLabelText('Name')).toHaveProperty('value', 'Copy draft')
})


it('keeps each browser draft preview and deletes it on New Discard', async () => {
  const first = renderEditor()
  await waitFor(() => expect(chatApi.getPreview).toHaveBeenCalled())
  const key = vi.mocked(chatApi.getPreview).mock.calls[0]![0]
  first.unmount()
  const second = renderEditor()
  await waitFor(() => expect(chatApi.getPreview).toHaveBeenCalledTimes(2))
  expect(chatApi.getPreview).toHaveBeenLastCalledWith(key)
  second.unmount()
  const copy = renderEditor(member, undefined, '?duplicate=agent-1')
  await waitFor(() => expect(chatApi.getPreview).toHaveBeenCalledTimes(3))
  const copyKey = vi.mocked(chatApi.getPreview).mock.calls[2]![0]
  expect(copyKey).not.toBe(key)
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'My copy' } })
  fireEvent.click(screen.getByRole('button', { name: 'Discard draft' }))
  await waitFor(() => expect(copy.location.history.at(-1)).toBe('/agents'))
  expect(chatApi.deletePreview).toHaveBeenCalledWith(copyKey)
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
