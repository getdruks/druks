import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { Block, InputRequest } from '../api/types'
import { PagesContext } from '../druksui/pages'
import { CancelRun, InAppReview, RetryRun } from './RunControls'

function stubFetch() {
  const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(
    async () => new Response(null, { status: 204 }),
  )
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

// No provider. These are lent to installed apps through @druks/ui, which mount
// them outside the shell's tree — so anything they need has to be their own.
function renderReview(ask: InputRequest) {
  return render(<InAppReview runId="run-123" ask={ask} />)
}

const APPROVAL: InputRequest = {
  presentation: 'in_app',
  approves: 'approval',
  editable_texts: [{ name: 'body', label: 'Reply', type: 'text', max_length: 2000, value: 'Dear Sam' }],
  controls: [
    { id: 'continue', label: 'Approve', note_required: false },
    { id: 'request_changes', label: 'Request changes', note_required: true },
    { id: 'stop', label: 'Reject', note_required: false },
  ],
  reply_fields: ['action', 'answers', 'edits', 'note'],
}

const POST: InputRequest = {
  ...APPROVAL,
  context: [{ block: 'markdown', text: 'The whole question' }],
  editable_texts: [
    { name: 'caption', label: 'Text', type: 'markdown', max_length: 64000, value: '**First**' },
    { name: 'story', label: 'Text for Instagram', type: 'markdown', max_length: 64000, value: 'Second' },
    ...APPROVAL.editable_texts!,
  ],
  preview: {
    accounts: [
      { service: 'facebook_pages', account: 'Studio', fields: { text: 'caption', file: 'clip' } },
      { service: 'instagram', account: 'studio.shop', fields: { text: 'story', file: 'clip' } },
    ],
    values: {
      caption: '**First**',
      story: 'Second',
      clip: { url: '/api/files/1', contentType: 'image/jpeg', name: 'shop.jpg' },
    },
    context: [{
      block: 'facts', title: '',
      facts: [{ label: 'Goes out', value: { value: 'time', when: '2027-01-05T10:00:00+01:00', empty: '' } }],
    }],
  },
}

function renderPost(send?: (answer: object) => Promise<unknown>, ask = POST) {
  return render(<InAppReview runId="post" gate="ask" ask={ask} send={send} />)
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('InAppReview', () => {
  it('renders the artifact title and body without changing app prose', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({
      kind: 'markdown', title: 'Reply with the date',
      content: '## Proposed action\n\nReply with the date\n\n## Draft reply\n\nTuesday works.',
    })))
    renderReview({ presentation: 'in_app', controls: [{ id: 'approve', label: 'Approve', note_required: false }], artifact_id: 'artifact' })
    expect(await screen.findAllByText('Reply with the date')).toHaveLength(2)
    expect(screen.getByText('Tuesday works.')).toBeTruthy()
  })

  it('submits empty request changes when the ask needs no note for it', async () => {
    const fetchMock = stubFetch()
    const ask: InputRequest = {
      presentation: 'in_app',
      controls: [{ id: 'approve', label: 'Approve', note_required: false }, { id: 'request_changes', label: 'Request changes', note_required: false }],
      questions: [],
      context: '  name the rollback boundary  ',
    }
    renderReview(ask)

    const requestChanges = screen.getByText('Request changes') as HTMLButtonElement
    expect(requestChanges.disabled).toBe(false)
    fireEvent.click(requestChanges)

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    const [url, init] = fetchMock.mock.calls[0]!
    expect(url).toBe('/api/runs/run-123/resume')
    expect(JSON.parse(String(init?.body))).toEqual({
      control: 'request_changes',
      answers: {},
      note: '',
    })
  })

  it.each(['answer', 'note'] as const)('takes an %s for a control that needs a note', (guidance) => {
    stubFetch()
    const ask: InputRequest = {
      presentation: 'in_app',
      controls: [{ id: 'request_changes', label: 'Request changes', note_required: true }],
      questions: [
        {
          id: 'q1',
          prompt: 'Use a feature flag?',
          options: [{ id: 'yes', label: 'Use a flag', recommended: true }],
        },
      ],
      reply_fields: ['action', 'answers', 'note'],
    }
    renderReview(ask)

    const requestChanges = screen.getByText('Request changes') as HTMLButtonElement
    expect(requestChanges.disabled).toBe(true)

    if (guidance === 'answer') {
      fireEvent.click(screen.getByRole('radio', { name: /Use a flag/ }))
    } else {
      fireEvent.change(screen.getByRole('textbox', { name: 'Your note' }), {
        target: { value: 'keep the migration reversible' },
      })
    }

    expect(requestChanges.disabled).toBe(false)
  })

  it('keeps a text context as markdown', () => {
    stubFetch()
    renderReview({
      presentation: 'in_app',
      controls: [{ id: 'approve', label: 'Approve', note_required: false }],
      context: 'Name the **rollback** boundary.',
    })

    expect(screen.getByText('rollback').tagName).toBe('STRONG')
  })

  it('draws a block context, and its links reach the pages the caller supplies', () => {
    stubFetch()
    const context: Block[] = [
      {
        block: 'facts',
        title: 'The note',
        facts: [
          { label: 'Body', value: { value: 'text', text: 'Fan noise on rack 3.', description: '', link: null, image: null } },
          {
            label: 'Work',
            value: {
              value: 'subject_status',
              subject: { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' },
              working: 'summarizing',
              default: '',
              status: {
                state: 'parked',
                run: 'run-123',
                kind: 'field_notes.summarize',
                label: 'Summarize',
                canRetry: false,
                agent: null,
                gate: 'review',
                failure: null,
                reason: null,
                triggeredAt: null,
                accountUsername: null,
                phase: null,
                phaseEndsAt: null,
              },
            },
          },
        ],
      },
      {
        block: 'table',
        title: 'Notes',
        columns: [{ label: 'Note', align: 'start' }],
        rows: [
          {
            cells: [
              {
                value: 'text',
                text: 'Note 7',
                description: '',
                link: { block: 'link', label: '', page: 'note', arguments: { note_id: '7' }, url: '', subject: null },
                image: null,
              },
            ],
            group: '',
            detail: '',
            key: '',
          },
        ],
        empty: null,
        select: '',
        actions: [],
      },
      { block: 'calendar', month: '2026-12-01', items: [] },
    ]
    render(
      <PagesContext.Provider
        value={{
          isOnPage: true,
          app: 'field_notes',
          pages: [
            { name: 'note', label: 'note', path: '/field_notes/notes/{note_id}', parent: '', order: 0, subjectType: 'note' },
          ],
          operations: [],
        }}
      >
        <InAppReview
          runId="run-123"
          ask={{ presentation: 'in_app', controls: [{ id: 'approve', label: 'Approve', note_required: false }], context }}
        />
      </PagesContext.Provider>,
    )

    expect(screen.getByText('Fan noise on rack 3.')).toBeTruthy()
    expect(screen.getByText('Needs you')).toBeTruthy()
    expect(screen.getByRole('table', { name: 'Notes' })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Note 7' }).getAttribute('href')).toBe('/field_notes/notes/7')
    expect(screen.getByRole('table', { name: 'December 2026' })).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'Next month' })).toBeNull()
    expect(screen.queryByText('Critique')).toBeNull()
  })

  it('draws a question with no options as a text box, and sends only the answers with text', async () => {
    const fetchMock = stubFetch()
    renderReview({
      presentation: 'in_app',
      label: 'Clarify',
      controls: [{ id: 'continue', label: 'Continue', note_required: false }, { id: 'stop', label: 'Stop', note_required: false }],
      questions: [
        { id: '0', prompt: 'Which plan?', options: [] },
        { id: '1', prompt: 'Which tier?', options: [{ id: 'team', label: 'Team', recommended: false }] },
        { id: '2', prompt: 'Why?', options: [] },
      ],
      reply_fields: ['action', 'answers'],
    })

    expect(screen.getAllByRole('radio')).toHaveLength(1)
    fireEvent.change(screen.getByRole('textbox', { name: 'Which plan?' }), { target: { value: ' Free ' } })
    fireEvent.change(screen.getByRole('textbox', { name: 'Why?' }), { target: { value: '  ' } })
    fireEvent.click(screen.getByText('Continue'))

    await waitFor(() => expect(fetchMock).toHaveBeenCalled())
    const [, init] = fetchMock.mock.calls[0]!
    expect(JSON.parse(String(init?.body))).toEqual({ control: 'continue', answers: { '0': 'Free' }, note: '' })
    expect(screen.getByText('Stop')).toBeTruthy()
  })

  it('shows each question with its answer and sends them together', async () => {
    const fetchMock = stubFetch()
    render(
      <InAppReview
        runId="run-123"
        gate="ask"
        ask={{
          presentation: 'in_app',
          label: 'Clarify',
          controls: [{ id: 'continue', label: 'Continue', note_required: false }, { id: 'stop', label: 'Stop', note_required: false }],
          questions: [
            { id: '0', prompt: 'Which plan?', options: [] },
            { id: '1', prompt: 'Why?', options: [] },
          ],
          reply_fields: ['action', 'answers'],
        }}
      />,
    )

    expect(screen.getByRole('textbox', { name: 'Which plan?' })).toBeTruthy()
    fireEvent.change(screen.getByRole('textbox', { name: 'Which plan?' }), { target: { value: 'Free' } })
    fireEvent.change(screen.getByRole('textbox', { name: 'Why?' }), { target: { value: 'Cheaper' } })
    fireEvent.click(screen.getByText('Send answers'))

    await waitFor(() => expect(fetchMock).toHaveBeenCalled())
    const [, init] = fetchMock.mock.calls[0]!
    expect(JSON.parse(String(init?.body))).toEqual({
      control: 'continue',
      answers: { '0': 'Free', '1': 'Cheaper' },
      note: '',
    })
  })

  it('confirms a stop before sending it', async () => {
    const fetchMock = stubFetch()
    render(
      <InAppReview
        runId="run-123"
        gate="ask"
        ask={{
          presentation: 'in_app',
          controls: [{ id: 'continue', label: 'Continue', note_required: false }, { id: 'stop', label: 'Stop', note_required: false }],
          reply_fields: ['action', 'answers'],
        }}
      />,
    )

    expect(screen.getByText('Confirm').className).toContain('druks-button--primary')
    fireEvent.click(screen.getByText('Stop the work'))
    expect(fetchMock).not.toHaveBeenCalled()
    fireEvent.click(within(screen.getByRole('dialog')).getByText('Stop the work'))
    await waitFor(() => expect(fetchMock).toHaveBeenCalledOnce())
    expect(JSON.parse(String(fetchMock.mock.calls[0]![1]?.body))).toEqual({ control: 'stop', answers: {}, note: '' })
  })

  it('shows the answer of an approval as the primary button and Reject as a danger button', async () => {
    const send = vi.fn(async () => {})
    render(
      <InAppReview
        runId="run-123"
        gate="ask"
        send={send}
        ask={{
          presentation: 'in_app',
          approves: 'approval',
          controls: [{ id: 'continue', label: 'Approve', note_required: false }, { id: 'stop', label: 'Reject', note_required: false }],
          reply_fields: ['action', 'answers'],
        }}
      />,
    )

    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual(['Approve', 'Reject'])
    expect(screen.getByText('Approve').className).toContain('druks-button--primary')
    expect(screen.getByText('Reject').className).toContain('druks-button--danger')
    fireEvent.click(screen.getByText('Reject'))

    await waitFor(() => expect(send).toHaveBeenCalledWith({ control: 'stop', answers: {}, note: '' }))
  })

  it('shows the label and text before Edit opens the box with that text', () => {
    render(<InAppReview runId="memo" gate="ask" ask={APPROVAL} />)
    expect(screen.getByText('Reply')).toBeTruthy()
    expect(screen.getByText('Dear Sam')).toBeTruthy()
    expect(screen.queryByRole('textbox')).toBeNull()
    const edit = screen.getByRole('button', { name: 'Edit reply' })
    expect(edit.className).toContain('druks-action-link')
    fireEvent.click(edit)

    expect((screen.getByRole('textbox', { name: 'Reply' }) as HTMLTextAreaElement).value).toBe('Dear Sam')
  })

  it('draws both networks at once with separate editors', () => {
    renderPost()

    const preview = screen.getByRole('article', { name: 'Preview of the Facebook post' })
    expect(preview.textContent).toContain('First')
    expect(within(preview).getByRole('img', { name: 'shop.jpg' })).toBeTruthy()
    expect(screen.getByText('Tue 5 Jan, 09:00')).toBeTruthy()
    expect(screen.queryByText('The whole question')).toBeNull()
    expect(screen.getByText('Dear Sam')).toBeTruthy()
    expect(screen.queryByText('Text for Instagram')).toBeNull()

    expect(preview.textContent).not.toContain('**')
    expect(screen.getByRole('article', { name: 'Preview of the Instagram post' }).textContent).toContain('Second')
    expect(screen.getAllByText('Edit text')).toHaveLength(1)
    expect(screen.getByText('Edit text for Instagram')).toBeTruthy()
  })

  it('draws the text that the person types, and sends that text', async () => {
    const send = vi.fn(async () => {})
    renderPost(send)

    fireEvent.click(screen.getByText('Edit text'))
    fireEvent.click(screen.getByText('Markdown'))
    fireEvent.change(screen.getByRole('textbox', { name: 'Text in Markdown' }), { target: { value: 'New words' } })
    expect(screen.getByRole('article', { name: 'Preview of the Facebook post' }).textContent).toContain('New words')
    fireEvent.click(screen.getByText('Approve'))
    await waitFor(() => expect(send).toHaveBeenCalledWith({
      control: 'continue', answers: {}, edits: { caption: 'New words' }, note: '',
    }))
  })

  it('shows the accounts as the row holds them under a request for changes', () => {
    renderPost()
    fireEvent.click(screen.getByText('Edit text'))
    fireEvent.click(screen.getByText('Markdown'))
    fireEvent.change(screen.getByRole('textbox', { name: 'Text in Markdown' }), { target: { value: 'New words' } })
    expect(screen.getByRole('article', { name: 'Preview of the Facebook post' }).textContent).toContain('New words')

    fireEvent.click(screen.getByText('Request changes'))
    expect(screen.getByRole('textbox', { name: 'What must change?' })).toBeTruthy()
    expect(screen.getByRole('article', { name: 'Preview of the Facebook post' }).textContent).toContain('First')
    expect(screen.queryByText('Edit text')).toBeNull()
  })

  it('lists accounts together and keeps a separate text editable', () => {
    const accounts = ['caption', 'story'].map((text) => (
      { service: 'facebook_pages', account: 'Studio', fields: { text } }
    ))
    renderPost(undefined, { ...POST, preview: { ...POST.preview!, accounts } })

    expect(screen.getByRole('article', { name: 'Preview of the Facebook post' }).textContent).toContain('First')
    expect(screen.getAllByText('Studio')).toHaveLength(3)
    expect(screen.getByText('Second')).toBeTruthy()
  })

  it('shows the whole question when the shell has no drawing of the service', () => {
    const accounts = [{ service: 'whatsapp', account: 'Studio', fields: { text: 'caption' } }]
    renderPost(undefined, { ...POST, preview: { ...POST.preview!, accounts } })

    expect(screen.getByText('The whole question')).toBeTruthy()
    expect(screen.queryByRole('tab')).toBeNull()
    expect(screen.queryByText('Tue 5 Jan, 09:00')).toBeNull()
  })

  it('discards the edit on Undo changes and approves the original text', async () => {
    const send = vi.fn(async () => {})
    render(<InAppReview runId="memo" gate="ask" ask={APPROVAL} send={send} />)
    fireEvent.click(screen.getByText('Edit reply'))
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Discard' } })
    fireEvent.click(screen.getByText('Undo changes'))

    expect(screen.queryByRole('textbox')).toBeNull()
    expect(screen.getByText('Dear Sam')).toBeTruthy()
    fireEvent.click(screen.getByText('Approve'))
    await waitFor(() => expect(send).toHaveBeenCalledWith({ control: 'continue', answers: {}, note: '' }))
  })

  it('sends only changed texts on Approve and keeps the question answer separate', async () => {
    const fetchMock = stubFetch()
    const ask: InputRequest = {
      ...APPROVAL,
      editable_texts: [
        { name: 'subject', label: 'Subject', type: 'text', max_length: 2000, value: 'Plans' },
        { name: 'body', label: 'Reply', type: 'markdown', max_length: 64000, value: 'Dear **Sam**' },
      ],
      questions: [{ id: '0', prompt: 'When?', options: [] }],
    }
    render(<InAppReview runId="memo" gate="ask" ask={ask} />)
    expect(screen.getByText('Sam').tagName).toBe('STRONG')
    for (const edit of screen.getAllByText(/^Edit /)) fireEvent.click(edit)
    fireEvent.click(screen.getByText('Markdown'))
    fireEvent.change(screen.getByRole('textbox', { name: 'Reply in Markdown' }), { target: { value: 'Hello Sam\n' } })
    fireEvent.change(screen.getByRole('textbox', { name: 'When?' }), { target: { value: 'Friday' } })
    fireEvent.click(screen.getByText('Approve'))

    await waitFor(() => expect(fetchMock).toHaveBeenCalledOnce())
    const [, init] = fetchMock.mock.calls[0]!
    expect(JSON.parse(String(init?.body))).toEqual({
      control: 'continue', answers: { '0': 'Friday' }, edits: { body: 'Hello Sam\n' }, note: '',
    })
  })

  it('blocks only Approve while a text box is blank', () => {
    render(<InAppReview runId="memo" gate="ask" ask={APPROVAL} />)
    fireEvent.click(screen.getByText('Edit reply'))
    const reply = screen.getByRole('textbox')
    fireEvent.change(reply, { target: { value: '  ' } })

    const approve = screen.getByText('Approve') as HTMLButtonElement
    expect(approve.disabled).toBe(true)
    expect((screen.getByText('Reject') as HTMLButtonElement).disabled).toBe(false)
    expect((screen.getByText('Request changes') as HTMLButtonElement).disabled).toBe(false)
    fireEvent.change(reply, { target: { value: 'Hello' } })
    expect(approve.disabled).toBe(false)
  })

  it('opens a box for the note of Request changes, gives the question back on Cancel and sends the trimmed note', async () => {
    const send = vi.fn(async () => {})
    render(
      <InAppReview
        runId="run-123"
        gate="ask"
        send={send}
        ask={{
          presentation: 'in_app',
          label: 'Check the date',
          context: [{ block: 'text', text: 'Dear Sam' }],
          controls: [
            { id: 'continue', label: 'Continue', note_required: false },
            { id: 'request_changes', label: 'Request changes', note_required: true },
            { id: 'stop', label: 'Stop', note_required: false },
          ],
          questions: [{ id: '0', prompt: 'Which day?', options: [] }],
          reply_fields: ['action', 'answers', 'note'],
        }}
      />,
    )

    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual([
      'Send answer', 'Request changes', 'Stop without answering',
    ])
    expect(screen.getByText('Stop without answering').className).toContain('druks-button--danger')
    expect(screen.queryByLabelText('Your note')).toBeNull()
    fireEvent.change(screen.getByRole('textbox', { name: 'Which day?' }), { target: { value: 'Monday' } })
    fireEvent.click(screen.getByText('Request changes'))

    expect(screen.getByText('Check the date')).toBeTruthy()
    expect(screen.queryByText('Which day?')).toBeNull()
    expect(screen.getByText('Dear Sam')).toBeTruthy()
    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual(['Send request', 'Back to the question'])
    const sendRequest = screen.getByText('Send request') as HTMLButtonElement
    expect(sendRequest.disabled).toBe(true)
    fireEvent.change(screen.getByRole('textbox', { name: 'What must change?' }), { target: { value: '  ' } })
    expect(sendRequest.disabled).toBe(true)
    fireEvent.click(screen.getByText('Back to the question'))

    expect(screen.getByText('Check the date')).toBeTruthy()
    expect((screen.getByRole('textbox', { name: 'Which day?' }) as HTMLTextAreaElement).value).toBe('Monday')
    fireEvent.click(screen.getByText('Request changes'))
    fireEvent.change(screen.getByRole('textbox', { name: 'What must change?' }), { target: { value: ' Another week. ' } })
    fireEvent.click(screen.getByText('Send request'))

    await waitFor(() => expect(send).toHaveBeenCalledOnce())
    expect(send).toHaveBeenCalledWith({ control: 'request_changes', answers: { '0': 'Monday' }, note: 'Another week.' })
  })

  it('shows the app-declared label with the label of each control', () => {
    stubFetch()
    renderReview({
      presentation: 'in_app',
      label: 'Keep this quote?',
      controls: [{ id: 'continue', label: 'Keep', note_required: false }, { id: 'stop', label: 'Skip', note_required: false }],
    })

    expect(screen.getByText('Keep this quote?')).toBeTruthy()
    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual(['Keep', 'Skip'])
    expect(screen.queryByLabelText('Your note')).toBeNull()
  })

  it('explains what a note does', () => {
    stubFetch()
    renderReview({
      presentation: 'in_app',
      controls: [{ id: 'approve', label: 'Approve', note_required: false }],
      questions: [],
      reply_fields: ['action', 'answers', 'note'],
    })

    expect(screen.getByText('A note is sent to the agent as feedback.')).toBeTruthy()
  })
})

describe('the lent run controls', () => {
  it('render with no provider around them', () => {
    stubFetch()
    render(
      <>
        <CancelRun runId="run-123" />
        <RetryRun runId="run-123" />
        <InAppReview runId="run-123" ask={{ presentation: 'in_app', controls: [{ id: 'approve', label: 'Approve', note_required: false }] }} />
      </>,
    )
    expect(screen.getByText('Stop the work')).toBeTruthy()
    expect(screen.getByText('retry run')).toBeTruthy()
    expect(screen.getByText('Approve')).toBeTruthy()
  })

  it('keeps the run going until the person confirms and sends only the trimmed reason', async () => {
    const fetchMock = stubFetch()
    fetchMock.mockResolvedValueOnce(Response.json({ run: 'run-123', result: 'cancelled' }))
    render(<CancelRun runId="run-123" />)
    const stop = screen.getByRole('button', { name: 'Stop the work' })
    fireEvent.click(stop)
    fireEvent.click(screen.getByText('Keep it going'))
    expect(fetchMock).not.toHaveBeenCalled()
    fireEvent.click(stop)
    const dialog = within(screen.getByRole('dialog', { name: 'Stop the work?' }))
    fireEvent.change(dialog.getByRole('textbox', { name: 'Reason optional' }), { target: { value: '  Already fixed  ' } })
    fireEvent.click(dialog.getByRole('button', { name: 'Stop the work' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(JSON.parse(String(fetchMock.mock.calls[0]![1]?.body))).toEqual({ reason: 'Already fixed' })
  })

  it('reads the ask artifact itself, without react-query', async () => {
    const fetchMock = vi.fn<(url: string) => Promise<Response>>(
      async () =>
        new Response(JSON.stringify({ kind: 'plan', title: 'The plan', content: 'step one' }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        }),
    )
    vi.stubGlobal('fetch', fetchMock)

    render(
      <InAppReview
        runId="run-123"
        ask={{ presentation: 'in_app', controls: [{ id: 'approve', label: 'Approve', note_required: false }], artifact_id: 'art-1' }}
      />,
    )

    expect(await screen.findByText('The plan')).toBeTruthy()
    expect(screen.getByText('step one')).toBeTruthy()
    expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/artifacts/art-1')
  })

  it('keeps the gate answerable when the artifact read fails and offers a retry', async () => {
    const fetchMock = vi.fn(
      async () => new Response('nope', { status: 404, statusText: 'Not Found' }),
    )
    vi.stubGlobal('fetch', fetchMock)
    render(
      <InAppReview
        runId="run-123"
        ask={{ presentation: 'in_app', controls: [{ id: 'approve', label: 'Approve', note_required: false }], artifact_id: 'gone' }}
      />,
    )
    expect((await screen.findByRole('alert')).textContent).toContain(
      'Could not load the review artifact.',
    )
    expect((screen.getByRole('button', { name: 'Approve' }) as HTMLButtonElement).disabled).toBe(
      false,
    )
    fetchMock.mockImplementation(
      async () =>
        new Response(
          JSON.stringify({
            kind: 'plan',
            title: 'Recovered plan',
            content: 'Read before approval',
          }),
          { status: 200 },
        ),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('Recovered plan')).toBeTruthy()
    expect((screen.getByRole('button', { name: 'Approve' }) as HTMLButtonElement).disabled).toBe(
      false,
    )
  })
})
