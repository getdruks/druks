import type { ReactElement } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Router } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { ApiError, api } from '../api/client'
import type { WorkflowCheck } from '../api/types'
import { WorkflowEditPage, WorkflowEditorPage } from './WorkflowEditorPage'

function renderEditor(editor: ReactElement, path = '/workflows/new') {
  vi.spyOn(api, 'readWorkflowMap').mockResolvedValue({})
  if (!vi.isMockFunction(api.agents)) vi.spyOn(api, 'agents').mockResolvedValue([])
  vi.spyOn(api, 'listWorkflowEvents').mockResolvedValue({
    'mail.arrived': { label: 'Mail arrives in Mail', service: 'Mail', inputs: [{ name: 'address', type: 'text', optional: true, many: false }], signIn: null, schedule: '*/5 * * * *', packagedWatcher: null },
    'google_drive.file_created': { label: 'A new file is added to Google Drive', service: 'Google Drive', inputs: [], signIn: { slug: 'google_drive', access: ['read', 'files'] }, schedule: '*/5 * * * *', packagedWatcher: null },
    'outlook_mail.email_received': { label: 'A new email arrives in Outlook', service: 'Outlook Mail', inputs: [], signIn: null, schedule: '*/5 * * * *', packagedWatcher: null },
    'outlook_mail.junk_received': { label: 'A new email arrives in Junk Email', service: 'Outlook Mail', inputs: [], signIn: null, schedule: '*/5 * * * *', packagedWatcher: null },
  })
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const location = memoryLocation({ path, record: true })
  render(
    <QueryClientProvider client={queryClient}>
      <Router hook={location.hook}>{editor}</Router>
    </QueryClientProvider>,
  )
  return { location, queryClient }
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

const SAMPLE = `apiVersion: druks/v1
kind: Workflow
name: osv-scan-deps
steps:
  - {name: count, run: echo}
  - {name: print, run: date}
`
const SAVED = { kind: 'Workflow' as const, name: 'osv-scan-deps', changedAt: '2026-12-10T00:00:00Z' }
const WATCHES = `apiVersion: druks/v1
kind: Watcher
name: gmail-inbox-arrivals
watches: gmail
access: [gmail.read]
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: gmail.email_received
  label: A new email arrives in Gmail
  fields: [message_id, thread_id, sender, subject, snippet]
`
const SHIPPED = {
  kind: 'Watcher' as const,
  name: 'gmail-inbox-arrivals',
  changedAt: '2026-12-10T00:00:00Z',
  text: `${WATCHES}shell: python
run: |
  # Reads the new emails of the inbox.
  print('{"position": null, "events": []}')
`,
}
const CALL = `${WATCHES}call: gmail.list_new_messages\n`
const WATCHER = { kind: 'Watcher' as const, name: 'gmail-inbox-arrivals' }
const REPLACES = 'It replaces the shipped watcher Gmail inbox arrivals, because it has the same name or event.'
const NEXT_TO = 'It runs next to the shipped watchers, when a workflow or a record takes its event.'
const VALID = { problems: [], manifest: { kind: 'Workflow' as const, name: 'osv-scan-deps', steps: [] }, stepFiles: [], replacedWatchers: [] }

async function clickSave() {
  const save = screen.getByRole<HTMLButtonElement>('button', { name: 'Save' })
  // Save waits for the check of the text.
  await waitFor(() => expect(save.disabled).toBe(false))
  fireEvent.click(save)
}

describe('WorkflowEditorPage', () => {
  it('saves the same text that the YAML tab shows after a script edit', async () => {
    vi.spyOn(api, 'readWorkflowFile').mockResolvedValue({ ...SAVED, text: SAMPLE })
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    const update = vi.spyOn(api, 'updateWorkflowFile').mockResolvedValue({ file: 'scan.yaml' })
    renderEditor(<WorkflowEditPage />, '/workflows/edit?file=scan.yaml')

    fireEvent.change(await screen.findByLabelText('Script'), { target: { value: 'pwd' } })
    fireEvent.click(screen.getByRole('link', { name: 'YAML' }))

    const expected = SAMPLE.replace('run: echo', 'run: pwd')
    expect(screen.getByLabelText<HTMLTextAreaElement>('Workflow').value).toBe(expected)
    await clickSave()
    expect(update).toHaveBeenCalledWith('scan.yaml', expected, SAVED.changedAt)
  })

  it('opens the step and marks the field that the check names', async () => {
    vi.spyOn(api, 'readWorkflowFile').mockResolvedValue({ ...SAVED, text: SAMPLE })
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue({
      problems: [{ path: 'steps.1.run', line: 6, message: 'steps.1.run: Fix the command.' }],
      manifest: null, stepFiles: [], replacedWatchers: [],
    })
    renderEditor(<WorkflowEditorPage file="scan.yaml" />)
    const reason = await screen.findByText('Fix the command.')
    fireEvent.click(reason.closest('button')!)
    const script = screen.getByLabelText('Script')
    expect(script.getAttribute('aria-invalid')).toBe('true')
    expect(document.getElementById(script.getAttribute('aria-describedby')!)?.textContent).toBe('Fix the command.')
  })

  it('opens broken YAML in the file editor', async () => {
    vi.spyOn(api, 'readWorkflowFile').mockResolvedValue({ ...SAVED, text: 'kind: Workflow\nsteps: [' })
    renderEditor(<WorkflowEditorPage file="scan.yaml" />)
    expect(await screen.findByLabelText('Workflow')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'YAML' }).getAttribute('aria-current')).toBe('page')
    fireEvent.click(screen.getByRole('link', { name: 'Steps' }))
    expect(screen.getByText('Fix the YAML first.')).toBeTruthy()
  })

  it('opens the next step after removal and restores the file with Undo', async () => {
    vi.spyOn(api, 'readWorkflowFile').mockResolvedValue({ ...SAVED, text: SAMPLE })
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    renderEditor(<WorkflowEditorPage file="scan.yaml" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Remove this step' }))
    expect(screen.getByLabelText<HTMLInputElement>('Name of the step').value).toBe('Print')
    fireEvent.click(screen.getByRole('button', { name: 'Undo' }))
    expect(screen.getByLabelText<HTMLInputElement>('Name of the step').value).toBe('Count')
    fireEvent.click(screen.getByRole('link', { name: 'YAML' }))
    expect(screen.getByLabelText<HTMLTextAreaElement>('Workflow').value).toBe(SAMPLE)
  })

  it('saves a new workflow, and keeps the text when the server refuses it', async () => {
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    const create = vi
      .spyOn(api, 'createWorkflowFile')
      .mockRejectedValueOnce(new ApiError('steps: Field required\nname: The name is taken.', 422, null))
      .mockResolvedValue({ file: 'osv-scan-deps.yaml' })

    const { location } = renderEditor(<WorkflowEditorPage />, '/workflows/new?tab=yaml')
    const editor = screen.getByLabelText<HTMLTextAreaElement>('Workflow')
    expect(editor.value).toContain('kind: Workflow')
    fireEvent.change(editor, { target: { value: SAMPLE } })
    await clickSave()

    expect((await screen.findByRole('alert')).textContent).toBe('steps: Field required\nname: The name is taken.')
    expect(screen.getByLabelText<HTMLTextAreaElement>('Workflow').value).toBe(SAMPLE)
    expect(location.history).toEqual(['/workflows/new?tab=yaml'])

    fireEvent.change(editor, { target: { value: SAMPLE + '\n' } })
    await clickSave()

    await waitFor(() => expect(location.history).toEqual(['/workflows/new?tab=yaml', '/workflows/osv-scan-deps']))
    expect(create).toHaveBeenLastCalledWith(SAMPLE + '\n')
  })

  it('shows each problem of the check at its line, and saves no file with one', async () => {
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue({
      problems: [{ path: 'stops', line: 6, message: "stops: The format has no key 'stops' here." }],
      manifest: null,
      stepFiles: [],
      replacedWatchers: [],
    })

    renderEditor(<WorkflowEditorPage />, '/workflows/new?tab=yaml')

    const problem = await screen.findByRole('alert')
    expect(problem.parentElement!.firstElementChild!.textContent).toBe('6')
    expect(problem.previousElementSibling!.textContent).toBe('steps: []')
    expect(problem.textContent).toBe("stops: The format has no key 'stops' here.")
    expect(screen.getAllByRole('textbox')).toHaveLength(1)
    expect(screen.queryByRole('button', { name: 'Change' })).toBeNull()
    expect(screen.getByText('1 problem, at line 6. Fix it to save the file.')).toBeTruthy()
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Save' }).disabled).toBe(true)
  })

  it('tells a shared step from another workflow', async () => {
    const steps = [{ name: 'send', uses: 'send-one-email' }, { name: 'scan', uses: 'osv-scan-deps' }]
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue({
      ...VALID, manifest: { ...VALID.manifest, steps }, stepFiles: ['send-one-email'],
    })
    renderEditor(<WorkflowEditorPage />, '/workflows/new?tab=yaml')

    const send = (await screen.findByText('Runs Send one email.')).closest('li')!
    expect(within(send).getByText('Shared step')).toBeTruthy()
    const scan = screen.getByText('Runs Osv scan deps.').closest('li')!
    expect(within(scan).getByText('Workflow')).toBeTruthy()
  })

  it('opens the text of a workflow, says what a save does, and saves it under its file', async () => {
    vi.spyOn(api, 'readWorkflowFile').mockResolvedValue({ ...SAVED, text: 'name: osv-scan-deps' })
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    const update = vi.spyOn(api, 'updateWorkflowFile').mockResolvedValue({ file: 'scan.yaml' })

    const { location } = renderEditor(<WorkflowEditorPage file="scan.yaml" />)
    const editor = await screen.findByLabelText<HTMLTextAreaElement>('Workflow')
    expect(editor.value).toBe('name: osv-scan-deps')
    expect(await screen.findByText(/cancels the live runs of this workflow/)).toBeTruthy()
    fireEvent.change(editor, { target: { value: 'name: osv-scan-deps\n' } })
    await clickSave()

    await waitFor(() => expect(update).toHaveBeenCalledWith('scan.yaml', 'name: osv-scan-deps\n', SAVED.changedAt))
    await waitFor(() => expect(location.history.at(-1)).toBe('/workflows/osv-scan-deps'))
  })

  it('names the timezone in which the schedule of the workflow runs', async () => {
    vi.spyOn(api, 'readWorkflowFile').mockResolvedValue({ ...SAVED, text: `${SAMPLE}runs:\n  onSchedule: '45 11 * * *'\n` })
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue({ ...VALID, timezone: 'UTC' })
    renderEditor(<WorkflowEditPage />, '/workflows/edit?file=scan.yaml')

    expect(await screen.findByText('Every day at 11:45 (UTC)')).toBeTruthy()
    fireEvent.click(screen.getByText('Every day at 11:45 (UTC)'))
    expect(await screen.findByText('It runs in UTC, the installation timezone.')).toBeTruthy()
  })

  it('offers an event without the name of its service, and starts the workflow on its whole label', async () => {
    vi.spyOn(api, 'readWorkflowFile').mockResolvedValue({ ...SAVED, text: `${SAMPLE}runs:\n  onEvent:\n    google_drive.file_created: {}\n` })
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    renderEditor(<WorkflowEditPage />, '/workflows/edit?file=scan.yaml')

    fireEvent.click(await screen.findByText('When a new file is added to Google Drive'))
    expect(screen.getByRole<HTMLInputElement>('radio', { name: 'A new file is added' }).checked).toBe(true)
    fireEvent.change(screen.getByLabelText('Service'), { target: { value: 'Mail' } })
    expect(screen.getByRole('radio', { name: 'Mail arrives' })).toBeTruthy()
  })

  it('offers an event under its service without the end that names the service, and keeps it in the summary', async () => {
    vi.spyOn(api, 'readWorkflowFile').mockResolvedValue({ ...SAVED, text: `${SAMPLE}runs:\n  onEvent:\n    outlook_mail.email_received: {}\n` })
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    renderEditor(<WorkflowEditPage />, '/workflows/edit?file=scan.yaml')

    fireEvent.click(await screen.findByText('When a new email arrives in Outlook'))

    expect(screen.getByRole<HTMLInputElement>('radio', { name: 'A new email arrives' }).checked).toBe(true)
    expect(screen.getByRole('radio', { name: 'A new email arrives in Junk Email' })).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Service'), { target: { value: 'Mail' } })
    expect(screen.getByRole('radio', { name: 'Mail arrives' })).toBeTruthy()
  })

  it('removes the second of two steps with one name, and saves over the text that it opened', async () => {
    const text = SAMPLE.replace('name: print', 'name: count')
    vi.spyOn(api, 'readWorkflowFile').mockResolvedValueOnce({ ...SAVED, text })
      .mockResolvedValue({ ...SAVED, text: 'name: theirs', changedAt: '2026-12-11T00:00:00Z' })
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    const update = vi.spyOn(api, 'updateWorkflowFile').mockRejectedValueOnce(new ApiError('Failed to fetch', 0, null))
      .mockResolvedValue({ file: 'scan.yaml' })
    const { queryClient } = renderEditor(<WorkflowEditPage />, '/workflows/edit?file=scan.yaml')

    fireEvent.click((await screen.findAllByRole('button', { name: /^Count/ }))[1]!)
    fireEvent.click(screen.getByRole('button', { name: 'Remove this step' }))
    await act(() => queryClient.refetchQueries({ queryKey: ['page', '', 'workflow-text', 'scan.yaml'] }))
    await clickSave()
    expect((await screen.findByRole('alert')).textContent).toBe('Failed to fetch')
    await clickSave()

    const expected = text.replace('  - {name: count, run: date}\n', '')
    await waitFor(() => expect(update.mock.calls).toEqual([
      ['scan.yaml', expected, SAVED.changedAt], ['scan.yaml', expected, SAVED.changedAt],
    ]))
  })

  it('keeps the text that an admin wrote when a later read of the workflow fails', async () => {
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    const read = vi
      .spyOn(api, 'readWorkflowFile')
      .mockResolvedValueOnce({ ...SAVED, text: 'name: osv-scan-deps' })
      .mockRejectedValue(new ApiError('Failed to fetch', 0, null))

    const { queryClient } = renderEditor(<WorkflowEditorPage file="scan.yaml" />)
    fireEvent.change(await screen.findByLabelText('Workflow'), {
      target: { value: 'name: osv-scan-repos' },
    })
    await act(() => queryClient.refetchQueries({ queryKey: ['page', '', 'workflow-text', 'scan.yaml'] }))

    expect(read).toHaveBeenCalledTimes(2)
    expect(screen.getByLabelText<HTMLTextAreaElement>('Workflow').value).toBe('name: osv-scan-repos')
    expect(screen.getByRole('button', { name: 'Save' })).toBeTruthy()
  })

  it('edits the workflow whose file the address names, with each character of its name', async () => {
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    const read = vi.spyOn(api, 'readWorkflowFile').mockResolvedValue({ ...SAVED, text: 'name: daily-read-mail' })

    renderEditor(<WorkflowEditPage />, '/workflows/edit?file=daily%23read.yaml')

    await screen.findByLabelText('Workflow')
    expect(read).toHaveBeenCalledWith('daily#read.yaml')
  })

  it('starts from the example that the address names, with the first agent for Everyone', async () => {
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    vi.spyOn(api, 'agents').mockResolvedValue([
      { slug: 'diary', isPrivate: true }, { slug: 'proofreader', isPrivate: false },
    ] as Awaited<ReturnType<typeof api.agents>>)

    renderEditor(<WorkflowEditorPage />, '/workflows/new?example=Check%20blog%20post&tab=yaml')

    const editor = await screen.findByLabelText<HTMLTextAreaElement>('Workflow')
    expect(editor.value).toContain('name: check-blog-post')
    expect(editor.value).toContain('agent: proofreader\n')
  })

  it('shows a shipped watcher for reading only, with a way to copy it', async () => {
    const read = vi.spyOn(api, 'readPackagedWatcher').mockResolvedValue(SHIPPED)
    const check = vi.spyOn(api, 'checkWorkflowFile')
    renderEditor(<WorkflowEditPage />, '/workflows/edit?watcher=gmail-inbox-arrivals')
    // While the file loads, the page already names the watcher and reads no events.
    expect(screen.getByRole('heading', { name: 'Gmail inbox arrivals' })).toBeTruthy()

    const copy = await screen.findByRole('link', { name: 'Copy' })
    expect(api.listWorkflowEvents).not.toHaveBeenCalled()
    expect(copy.getAttribute('href')).toBe('/workflows/new?copy=gmail-inbox-arrivals')
    expect(read).toHaveBeenCalledWith('gmail-inbox-arrivals')
    expect(screen.getByText(/A new email arrives in Gmail/)).toBeTruthy()
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
    expect(check).not.toHaveBeenCalled()
  })

  it('copies a shipped watcher as it is, and saves no watcher with a script', async () => {
    vi.spyOn(api, 'readPackagedWatcher').mockResolvedValue(SHIPPED)
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue({
      problems: [], manifest: { ...WATCHER, run: 'print()' }, stepFiles: [], replacedWatchers: ['gmail-inbox-arrivals'],
    })
    const create = vi.spyOn(api, 'createWorkflowFile')
    const update = vi.spyOn(api, 'updateWorkflowFile')
    renderEditor(<WorkflowEditorPage />, '/workflows/new?copy=gmail-inbox-arrivals')

    expect((await screen.findByLabelText<HTMLTextAreaElement>('Watcher')).value).toBe(SHIPPED.text)
    expect(await screen.findByText(`Druks cannot save a watcher with a script here. Write the watcher with 'call', or install it on the server. ${REPLACES}`)).toBeTruthy()
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Save' }).disabled).toBe(true)
    expect(create).not.toHaveBeenCalled()
    expect(update).not.toHaveBeenCalled()
  })

  it('says what a copy replaces only from the check of its current text', async () => {
    vi.spyOn(api, 'readPackagedWatcher').mockResolvedValue({ ...SHIPPED, text: CALL })
    const answers: ((check: WorkflowCheck) => void)[] = []
    const check = vi.spyOn(api, 'checkWorkflowFile').mockImplementation(() => new Promise((resolve) => answers.push(resolve)))
    renderEditor(<WorkflowEditorPage />, '/workflows/new?copy=gmail-inbox-arrivals')
    const editor = await screen.findByLabelText<HTMLTextAreaElement>('Watcher')
    const save = screen.getByRole<HTMLButtonElement>('button', { name: 'Save' })
    const ready = 'Ready to save. Druks uses the file after its next start.'

    await waitFor(() => expect(check).toHaveBeenCalledTimes(1))
    expect(screen.getByText('Checking the file…')).toBeTruthy()
    expect(save.disabled).toBe(true)
    act(() => answers[0]!({ problems: [], manifest: WATCHER, stepFiles: [], replacedWatchers: ['gmail-inbox-arrivals'] }))
    expect(await screen.findByText(`${ready} ${REPLACES}`)).toBeTruthy()
    expect(save.disabled).toBe(false)

    const renamed = CALL.replace('name: gmail-inbox-arrivals', 'name: acme-billing-mail').replace('gmail.email_received', 'acme.billing_mail')
    fireEvent.change(editor, { target: { value: renamed } })
    expect(screen.queryByText(`${ready} ${REPLACES}`)).toBeNull()
    expect(save.disabled).toBe(true)
    await waitFor(() => expect(check).toHaveBeenCalledTimes(2))
    act(() => answers[1]!({ problems: [], manifest: { ...WATCHER, name: 'acme-billing-mail' }, stepFiles: [], replacedWatchers: [] }))
    expect(await screen.findByText(`${ready} ${NEXT_TO}`)).toBeTruthy()
    expect(save.disabled).toBe(false)

    fireEvent.change(editor, { target: { value: renamed.replace('watches:', 'whatches:') } })
    await waitFor(() => expect(check).toHaveBeenCalledTimes(3))
    act(() => answers[2]!({
      problems: [{ path: 'whatches', line: 4, message: "whatches: The format has no key 'whatches' here." }],
      manifest: null, stepFiles: [], replacedWatchers: [],
    }))
    expect(await screen.findByText('1 problem, at line 4. Fix it to save the file.')).toBeTruthy()
    expect(screen.queryByText(`${ready} ${NEXT_TO}`)).toBeNull()
    expect(save.disabled).toBe(true)
  })

  it('saves a copy with no script as a new file, and returns to Workflows with fresh lists', async () => {
    const read = vi.spyOn(api, 'readPackagedWatcher').mockResolvedValue({ ...SHIPPED, text: CALL })
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue({ problems: [], manifest: WATCHER, stepFiles: [], replacedWatchers: ['gmail-inbox-arrivals'] })
    const create = vi.spyOn(api, 'createWorkflowFile').mockResolvedValue({ file: 'gmail-inbox-arrivals.yaml' })
    const { location, queryClient } = renderEditor(<WorkflowEditorPage />, '/workflows/new?copy=gmail-inbox-arrivals')
    const refresh = vi.spyOn(queryClient, 'invalidateQueries')

    await screen.findByLabelText('Watcher')
    await clickSave()

    await waitFor(() => expect(location.history.at(-1)).toBe('/workflows'))
    expect(create).toHaveBeenCalledWith(CALL)
    expect(refresh.mock.calls.map(([filters]) => filters?.queryKey)).toEqual([['page', ''], ['workflowEvents']])
    // The saved copy replaces the shipped watcher, whose file the server then no longer gives.
    expect(read).toHaveBeenCalledTimes(1)
  })
})
