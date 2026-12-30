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
    'mail.arrived': { label: 'Mail arrives in Mail', service: 'Mail', inputs: [{ name: 'address', type: 'text', optional: true, many: false }], signIn: null, schedule: '*/5 * * * *', watcher: null },
    'google_drive.file_created': { label: 'A new file is added to Google Drive', service: 'Google Drive', inputs: [], signIn: { slug: 'google_drive', access: ['read', 'files'] }, schedule: '*/5 * * * *', watcher: null },
    'outlook_mail.email_received': { label: 'A new email arrives in Outlook', service: 'Outlook Mail', inputs: [], signIn: null, schedule: '*/5 * * * *', watcher: null },
    'outlook_mail.junk_received': { label: 'A new email arrives in Junk Email', service: 'Outlook Mail', inputs: [], signIn: null, schedule: '*/5 * * * *', watcher: null },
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
name: gmail-new-emails
watches: gmail
access: [gmail.read]
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: gmail.email_received
  label: A new email arrives in Gmail
  fields: [message_id, thread_id, sender, subject, snippet]
`
const CALL = `${WATCHES}call: gmail.list_new_messages\n`
const GMAIL_WATCHER = { kind: 'Watcher' as const, name: 'gmail-new-emails', changedAt: '2026-12-10T00:00:00Z', text: CALL }
// A copy whose poll comes from a package on the server.
const POLL = 'from acme_orders.watchers import poll\n'
const RUN = `${WATCHES}run: ${POLL}`
const WATCHER = { kind: 'Watcher' as const, name: 'gmail-new-emails' }
const REPLACES = 'It replaces the watcher Gmail new emails of the service, because it has the same name or event.'
const NEXT_TO = 'It runs next to the other watchers, when a workflow or a record takes its event.'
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

  it('says that a save goes live at once with an app server, and names the other changed files', async () => {
    vi.spyOn(api, 'readWorkflowFile').mockResolvedValue({ ...SAVED, text: SAMPLE })
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue({ ...VALID, otherChangedFiles: [{ file: 'mail.yaml', kind: 'Workflow' }, { file: 'jotter.yaml', kind: 'App' }] })
    renderEditor(<WorkflowEditPage />, '/workflows/edit?file=scan.yaml')

    expect(await screen.findByText(
      'Ready to save. Druks runs the change at once and cancels the live runs of this workflow. '
      + 'Druks also uses these changed files at once: mail.yaml and jotter.yaml. A changed App file can change its tables.',
    )).toBeTruthy()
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

  it('shows a call step as a call of its service', async () => {
    const steps = [{ name: 'publish', call: 'postiz.create_post' }]
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue({ ...VALID, manifest: { ...VALID.manifest, steps } })
    renderEditor(<WorkflowEditorPage />, '/workflows/new?tab=yaml')

    const publish = (await screen.findByText('postiz.create_post')).closest('li')!
    expect(within(publish).getByText('Service')).toBeTruthy()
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

  it('keeps the keys under an event for another event, and names them when the start is no event any more', async () => {
    const text = `${SAMPLE}runs:\n  onEvent:\n    outlook_mail.email_received:\n      when: "{{ event.subject }}"\n      includeBots: true\n`
    vi.spyOn(api, 'readWorkflowFile').mockResolvedValue({ ...SAVED, text })
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    renderEditor(<WorkflowEditPage />, '/workflows/edit?file=scan.yaml')

    fireEvent.click(await screen.findByText('When a new email arrives in Outlook'))
    fireEvent.click(screen.getByRole('radio', { name: 'A new email arrives in Junk Email' }))
    expect(screen.getByText('The start has changed.')).toBeTruthy()
    expect(screen.getByText('The file also has when, includeBots. A change here keeps them.')).toBeTruthy()
    fireEvent.change(screen.getByLabelText('How it starts'), { target: { value: 'onSchedule' } })
    expect(screen.getByText('The start has changed. The file no longer has when, includeBots.')).toBeTruthy()
  })

  it('shows the access of a service step, and changes the access of a script behind Change', async () => {
    const text = `${SAMPLE.replace('run: echo', 'call: google_drive.get_file, access: [google_drive.read]')}runs:\n  onEvent:\n    google_drive.file_created: {}\n`
    vi.spyOn(api, 'readWorkflowFile').mockResolvedValue({ ...SAVED, text })
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    renderEditor(<WorkflowEditPage />, '/workflows/edit?file=scan.yaml')

    expect((await screen.findByRole('group', { name: 'Google Drive access' })).textContent).toBe('Google Drive accessRead')
    fireEvent.click(screen.getByRole('button', { name: /^Print/ }))
    expect(screen.getByRole('group', { name: 'Google Drive access' }).textContent).toBe('Google Drive accessNoneChange')
    fireEvent.click(screen.getByRole('button', { name: 'Change' }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'Files' }))
    fireEvent.click(screen.getByRole('link', { name: 'YAML' }))
    expect(screen.getByLabelText<HTMLTextAreaElement>('Workflow').value).toContain('{name: print, run: date, access: [google_drive.files]}')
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

  it('shows the watcher of a service for reading only, with a way to copy it', async () => {
    const read = vi.spyOn(api, 'readWatcher').mockResolvedValue(GMAIL_WATCHER)
    const check = vi.spyOn(api, 'checkWorkflowFile')
    renderEditor(<WorkflowEditPage />, '/workflows/edit?watcher=gmail-new-emails')
    // While the file loads, the page already names the watcher and reads no events.
    expect(screen.getByRole('heading', { name: 'Gmail new emails' })).toBeTruthy()

    const copy = await screen.findByRole('link', { name: 'Copy' })
    expect(api.listWorkflowEvents).not.toHaveBeenCalled()
    expect(copy.getAttribute('href')).toBe('/workflows/new?copy=gmail-new-emails')
    expect(read).toHaveBeenCalledWith('gmail-new-emails')
    expect(screen.getByText(/A new email arrives in Gmail/)).toBeTruthy()
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
    expect(check).not.toHaveBeenCalled()
  })

  it('saves no copy that an author gives a run, and says to install it on the server', async () => {
    vi.spyOn(api, 'readWatcher').mockResolvedValue(GMAIL_WATCHER)
    vi.spyOn(api, 'checkWorkflowFile').mockImplementation(async (text) => ({
      problems: [], manifest: text === RUN ? { ...WATCHER, run: POLL } : WATCHER, stepFiles: [], replacedWatchers: ['gmail-new-emails'],
    }))
    const create = vi.spyOn(api, 'createWorkflowFile')
    const update = vi.spyOn(api, 'updateWorkflowFile')
    renderEditor(<WorkflowEditorPage />, '/workflows/new?copy=gmail-new-emails')

    fireEvent.change(await screen.findByLabelText<HTMLTextAreaElement>('Watcher'), { target: { value: RUN } })
    expect(await screen.findByText(`Druks cannot save a watcher with 'run' here. Write the watcher with 'call', or install it on the server. ${REPLACES}`)).toBeTruthy()
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Save' }).disabled).toBe(true)
    expect(create).not.toHaveBeenCalled()
    expect(update).not.toHaveBeenCalled()
  })

  it('says what a copy replaces only from the check of its current text', async () => {
    vi.spyOn(api, 'readWatcher').mockResolvedValue(GMAIL_WATCHER)
    const answers: ((check: WorkflowCheck) => void)[] = []
    const check = vi.spyOn(api, 'checkWorkflowFile').mockImplementation(() => new Promise((resolve) => answers.push(resolve)))
    renderEditor(<WorkflowEditorPage />, '/workflows/new?copy=gmail-new-emails')
    const editor = await screen.findByLabelText<HTMLTextAreaElement>('Watcher')
    const save = screen.getByRole<HTMLButtonElement>('button', { name: 'Save' })
    const ready = 'Ready to save. Druks uses the file after its next start.'

    await waitFor(() => expect(check).toHaveBeenCalledTimes(1))
    expect(screen.getByText('Checking the file…')).toBeTruthy()
    expect(save.disabled).toBe(true)
    act(() => answers[0]!({ problems: [], manifest: WATCHER, stepFiles: [], replacedWatchers: ['gmail-new-emails'] }))
    expect(await screen.findByText(`${ready} ${REPLACES}`)).toBeTruthy()
    expect(save.disabled).toBe(false)

    const renamed = CALL.replace('name: gmail-new-emails', 'name: acme-billing-mail').replace('gmail.email_received', 'acme.billing_mail')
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

  it('saves a copy that calls the client as a new file, and returns to Watchers with fresh lists', async () => {
    const read = vi.spyOn(api, 'readWatcher').mockResolvedValue(GMAIL_WATCHER)
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue({ problems: [], manifest: WATCHER, stepFiles: [], replacedWatchers: ['gmail-new-emails'] })
    const create = vi.spyOn(api, 'createWorkflowFile').mockResolvedValue({ file: 'gmail-new-emails.yaml' })
    const { location, queryClient } = renderEditor(<WorkflowEditorPage />, '/workflows/new?copy=gmail-new-emails')
    const refresh = vi.spyOn(queryClient, 'invalidateQueries')

    await screen.findByLabelText('Watcher')
    expect(screen.getByRole('link', { name: 'Watchers' }).getAttribute('href')).toBe('/watchers')
    await clickSave()

    await waitFor(() => expect(location.history.at(-1)).toBe('/watchers'))
    expect(create).toHaveBeenCalledWith(CALL)
    expect(refresh.mock.calls.map(([filters]) => filters?.queryKey)).toEqual([['page', ''], ['workflowEvents']])
    // The saved copy replaces the watcher of the service, whose file the server then no longer gives.
    expect(read).toHaveBeenCalledTimes(1)
  })
})
