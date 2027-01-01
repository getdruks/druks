import { useContext, useEffect, useId, useRef, useState, type ReactNode } from 'react'

import { LoaderCircle, X } from 'lucide-react'

import { api } from '../api/client'
import type { ArtifactContent, AskControl, Block, FileSummary, GateAnswer, InputRequest } from '../api/types'
import { Blocks } from '../druksui/Blocks'
import { HasExactTimesContext, PagesContext } from '../druksui/pages'
import { FactEntry, FactRow, PlainText } from '../druksui/DataBlocks'
import { MarkdownEditor } from '../druksui/MarkdownEditor'
import { fileSize } from '../druksui/RunBlocks'
import { PostFigure } from '../druksui/PreviewTabs'
import { PREVIEWS } from '../druksui/previews'
import { Markdown } from './Markdown'
import './RunControls.css'

export function CancelRun({ runId }: { runId: string }) {
  const [isConfirming, setIsConfirming] = useState(false)
  const [reason, setReason] = useState('')
  const [isPending, setIsPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function cancel() {
    setIsPending(true)
    setError(null)
    try {
      await api.cancelRun(runId, reason.trim() || 'cancelled by operator')
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'could not cancel')
      setIsPending(false)
    }
  }

  if (!isConfirming) {
    return (
      <button type="button" className="ins-run-link ins-cancel druks-button druks-button--danger druks-button--quiet druks-button--compact" onClick={() => setIsConfirming(true)}>
        cancel run
      </button>
    )
  }
  return (
    <span className="ins-cancel-confirm">
      <input
        aria-label="Reason for cancellation"
        type="text"
        className="ins-cancel-reason mono"
        placeholder="reason (optional)"
        maxLength={500}
        value={reason}
        onChange={(event) => setReason(event.target.value)}
      />
      <button type="button" className="ins-run-link ins-cancel druks-button druks-button--danger druks-button--quiet druks-button--compact" disabled={isPending} onClick={cancel}>
        confirm cancel
      </button>
      <button
        type="button"
        className="ins-run-link druks-button druks-button--quiet druks-button--compact"
        disabled={isPending}
        onClick={() => setIsConfirming(false)}
      >
        back
      </button>
      {error && <span className="review-error">{error}</span>}
    </span>
  )
}

export function RetryRun({
  runId,
  onRetried,
}: {
  runId: string
  onRetried?: (runId: string) => void
}) {
  const [isPending, setIsPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function retry() {
    setIsPending(true)
    setError(null)
    try {
      const retried = await api.retryRun(runId)
      onRetried?.(retried.run)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'could not retry')
      setIsPending(false)
    }
  }

  return (
    <>
      <button type="button" className="ins-run-link druks-button druks-button--quiet druks-button--compact" disabled={isPending} onClick={retry}>
        {isPending ? 'retrying…' : 'retry run'}
      </button>
      {error && <span className="review-error">{error}</span>}
    </>
  )
}

export function InAppReview({
  runId,
  ask,
  gate,
  workflow,
  readOnly,
  send,
  stopBrowser,
  disabled = false,
}: {
  runId: string
  ask: InputRequest
  workflow?: string
  readOnly?: boolean
  stopBrowser?: () => Promise<void>
  gate?: string
  disabled?: boolean
  // How the answer reaches the platform. A page's GateControls answers through
  // the gate route with the run's parkedAt; without one, this resumes the run.
  send?: (answer: Omit<GateAnswer, 'parkedAt'>) => Promise<unknown>
}) {
  const formId = useId()
  const pages = useContext(PagesContext)
  const primary = (pages.snapshot?.questionCount ?? 1) === 1
  const [answers, setAnswers] = useState<Record<string, string>>({})
  const [drafts, setDrafts] = useState(() => new Map<string, string>())
  const [note, setNote] = useState('')
  const [isRequestingChanges, setIsRequestingChanges] = useState(false)
  const [sending, setSending] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [confirm, setConfirm] = useState(false)
  const blocked = disabled || Boolean(sending)
  const previews = (ask.preview?.accounts ?? []).filter(({ service }) => PREVIEWS[service])
  const posts = previews.filter((p, index) => previews.findIndex(other => p.service === other.service) === index)
  const drawn = new Set(posts.flatMap(({ fields }) => Object.values(fields)))
  const values = { ...ask.preview?.values, ...(isRequestingChanges ? {} : Object.fromEntries(drafts)) }
  const context = previews.length ? ask.preview?.context : ask.context
  const blocks = Array.isArray(context) ? context : []
  const isAsk = gate === 'ask'
  const questions = ask.questions ?? []
  const editable = ask.editable_texts ?? []
  const hasEmptyDraft = [...drafts.values()].some((text) => !text.trim())
  const split = previews.length || (isAsk && blocks.some(block => block.block === 'table'))
  const noteId = formId + '-note'

  // Installed apps can mount this component without a QueryClientProvider.
  const [fetched, setFetched] = useState<{ id: string; content: ArtifactContent } | null>(null)
  const artifact = fetched && fetched.id === ask.artifact_id ? fetched.content : null
  const [attempt, setAttempt] = useState(0)
  const [failedRead, setFailedRead] = useState<{ id: string; attempt: number } | null>(null)
  const hasArtifactFailed = failedRead?.id === ask.artifact_id && failedRead?.attempt === attempt
  useEffect(() => {
    const artifactId = ask.artifact_id
    if (!artifactId) return
    let isCurrent = true
    api
      .artifact(artifactId)
      .then((content) => isCurrent && setFetched({ id: artifactId, content }))
      .catch(() => {
        if (isCurrent) setFailedRead({ id: artifactId, attempt })
      })
    return () => {
      isCurrent = false
    }
  }, [ask.artifact_id, attempt])

  // The answer route refuses a blank answer, so a text box left empty sends none.
  const written = Object.fromEntries(
    Object.entries(answers)
      .map(([id, text]) => [id, text.trim()])
      .filter(([, text]) => text),
  )

  async function choose(control: string) {
    setSending(control)
    setError(null)
    const answer: Omit<GateAnswer, 'parkedAt'> = { control, answers: written, note: note.trim() }
    if (isAsk && control === 'stop') answer.answers = {}
    if (control === 'continue') {
      for (const { name, value } of editable) {
        const draft = drafts.get(name)
        if (draft !== undefined && draft !== value) {
          answer.edits ??= {}
          answer.edits[name] = draft
        }
      }
    }
    try {
      if (send) {
        await send(answer)
        setSending('')
      } else {
        await api.resumeRun(runId, answer)
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Druks could not be reached. Try again.')
      setSending('')
    }
  }

  function edit(field: typeof editable[number]) {
    if (isRequestingChanges || readOnly) return null
    const { name, value, label, type, max_length } = field
    const draft = drafts.get(name)
    const id = formId + '-' + name
    const empty = draft !== undefined && !draft.trim()
    const change = (key: string, text: string) => setDrafts(new Map(drafts).set(key, text))
    return <>
      {draft !== undefined && <>
        {type === 'markdown'
          ? <MarkdownEditor id={id} field={{ name, label, rows: 7, placeholder: '', isRequired: true }}
              toolbar value={draft} isInvalid={empty} disabled={blocked} onChange={change} />
          : <textarea className="dui-input" id={id} rows={7} maxLength={max_length}
              aria-label={label} aria-invalid={empty} value={draft} disabled={blocked}
              onChange={(event) => change(name, event.target.value)} />}
        <p className="dui-field-help dim">Your change counts when you approve. Up to {max_length.toLocaleString('en')} characters.</p>
        {empty && <p className="dui-field-error" role="alert">Write the {label.toLowerCase()} before you approve.</p>}
      </>}
      <button type="button" className="druks-action-link" disabled={blocked} onClick={() => {
        if (draft === undefined) change(name, value)
        else {
          const next = new Map(drafts)
          next.delete(name)
          setDrafts(next)
        }
      }}>{draft === undefined ? 'Edit ' + label.charAt(0).toLowerCase() + label.slice(1) : 'Undo changes'}</button>
    </>
  }

  const drawings = posts.length > 0 && <div className="review-preview">
    {posts.map((post, index) => {
      const accounts = previews.filter(other => other.service === post.service)
      const text = editable.find(field => field.name === post.fields.text)
      const source = ask.fields?.find(field => field.name === post.fields.text)
      return <PostFigure key={post.service} accounts={accounts} values={values} markdown={(text?.type ?? source?.form) === 'markdown'}>
        {text && !posts.slice(0, index).some(other => other.fields.text === text.name) && edit(text)}
      </PostFigure>
    })}
  </div>

  const signIn = (ask.sign_in || ask.allows) && blocks.find(block => block.block === 'link')
  const decision = <PagesContext.Provider value={{ ...pages, manifest: isAsk || pages.manifest, isOnPage: false }}>
    <HasExactTimesContext.Provider value={Boolean(ask.approves)}>
      {ask.artifact_id && !artifact && (hasArtifactFailed
        ? <p role="alert">Could not load the review artifact. <button className="druks-button" onClick={() => setAttempt(attempt + 1)}>Retry</button></p>
        : <p role="status">Loading review artifact…</p>)}
      {typeof context === 'string' && context.trim() && <>
        <h3>Critique</h3><Markdown source={context} />
      </>}
      {isAsk && !ask.sign_in && !ask.allows
        ? <DecisionRows ask={ask} blocks={blocks} drawn={drawn}>
            {editable.filter(field => !drawn.has(field.name)).map(field => (
              <div className="dui-fact review-long" key={field.name}>
                <dt className="dui-fact-label dim">{field.label}</dt>
                <dd className="dui-fact-value">
                  {(isRequestingChanges || !drafts.has(field.name)) &&
                    (field.type === 'markdown' ? <Markdown source={field.value} /> : <p>{field.value}</p>)}
                  {edit(field)}
                </dd>
              </div>
            ))}
          </DecisionRows>
        : !signIn && <Blocks blocks={blocks} />}
      {artifact && <><h3>{artifact.title}</h3><Markdown source={artifact.content} /></>}
    </HasExactTimesContext.Provider>
  </PagesContext.Provider>

  function questionInput(question: typeof questions[number]) {
    const picked = answers[question.id] ?? ''
    const change = (text: string) => setAnswers(current => ({ ...current, [question.id]: text }))
    const heading = isAsk && questions.length === 1 && question.prompt === ask.label
    const label = isAsk && !question.prompt.endsWith('?') ? 'Your note on “' + question.prompt + '”' : question.prompt
    if (!question.options.length) {
      const id = formId + '-answer-' + question.id
      return <div key={id}>
        <label className={heading ? 'mcp-sr-only' : 'dui-field-label'} htmlFor={id}>{heading ? 'Your answer' : label}</label>
        <textarea className="dui-input review-answer" rows={1} id={id} disabled={blocked} value={picked}
          onChange={event => change(event.target.value)} />
      </div>
    }
    return <fieldset key={question.id} className="review-question" disabled={blocked}>
      <legend>{question.prompt}</legend>
      {question.options.map(option => <label key={option.id} className="review-option">
        <input type="radio" name={formId + '-' + question.id} checked={picked === option.id} onChange={() => change(option.id)} />
        {option.label}
        {option.recommended && <span className="review-recommended">recommended</span>}
      </label>)}
    </fieldset>
  }

  const groups = ask.fields?.filter(field => field.form === 'questions' && !field.missing) ?? []
  let offset = 0
  const typed = isAsk && groups.length ? groups.map((group, i) => {
    const list = questions.slice(offset, i === groups.length - 1 ? undefined : offset + (group.count ?? 0))
    offset += list.length
    if (!list.length) return null
    return <div className="review-inputs" key={group.name}>
      {list.length > 1 && <h3>{group.label}</h3>}
      {group.help && <p className="dui-field-help dim">{group.help}</p>}
      {list.slice(0, 10).map(questionInput)}
      {list.length > 10 && <details><summary>Show {list.length - 10} more</summary>
        <div className="review-inputs">{list.slice(10).map(questionInput)}</div>
      </details>}
      {list.length > 1 && <p className="dui-field-help dim">You may leave any of them empty.</p>}
    </div>
  }) : questions.map(questionInput)

  function button(control: AskControl, primaryButton: boolean) {
    const { id, note_required } = control
    const end = ['stop', 'cancel', 'reject'].includes(id)
    const opens = isAsk && id === 'request_changes' && !isRequestingChanges
    const needsGuidance = !opens && note_required && !note.trim() && (isAsk || !Object.keys(written).length)
    const [label, consequence] = answerWords(ask, control, isAsk, isRequestingChanges)
    const variant = end ? ' druks-button--danger' : primaryButton && primary ? ' druks-button--primary' : ''
    return <li key={id} data-end={end || undefined}>
      <button type="button" className={'druks-button' + variant} aria-describedby={formId + id}
        disabled={blocked || needsGuidance || (id === 'continue' && hasEmptyDraft)}
        title={needsGuidance ? 'add an answer or a note first' : undefined}
        onClick={() => {
          if (opens) setIsRequestingChanges(true)
          else if (isAsk && id === 'stop' && !ask.approves) setConfirm(true)
          else void choose(id)
        }}>
        {sending === id ? <><LoaderCircle className="dui-spin" aria-hidden />Sending…</> : label}
      </button>
      <span id={formId + id}>{consequence}</span>
    </li>
  }

  const controls = ask.controls ?? []
  const changes = controls.find(control => control.id === 'request_changes')
  const actions = !readOnly && <>
    {!isRequestingChanges && questions.length > 0 && <div className="review-inputs">{typed}</div>}
    {(isRequestingChanges || (!isAsk && ask.reply_fields?.includes('note'))) && <div>
      <label className="dui-field-label" htmlFor={noteId}>{isRequestingChanges ? 'What must change?' : 'Your note'}
        {isRequestingChanges && <span aria-hidden className="dui-field-required"> required</span>}
      </label>
      <textarea className="dui-input" id={noteId} value={note} disabled={blocked} required={isRequestingChanges}
        onChange={event => setNote(event.target.value)} />
      {!isAsk && <p className="dui-field-help dim">A note is sent to the agent as feedback.</p>}
    </div>}
    {error && <p role="alert" className="dui-field-error">{error}</p>}
    {(controls.length > 0 || signIn) && <ul className="review-answers">
      {signIn && <li>
        <a className="druks-button druks-button--primary" href={signIn.url}>
          {ask.sign_in ? 'Open my sign-ins' : 'Sign in'}
        </a>
        <span>{ask.sign_in ? 'Shows your accounts. Allow ' + ask.app_title + ' on one of them.' : 'The work goes on when you have signed in.'}</span>
      </li>}
      {isRequestingChanges && changes ? <>
        {button(changes, true)}
        <li><button type="button" className="druks-button druks-button--quiet" disabled={blocked} onClick={() => {
          setNote('')
          setError(null)
          setIsRequestingChanges(false)
        }}>Back to the question</button></li>
      </> : controls.map((control, index) => button(control, !signIn && index === 0))}
      {stopBrowser && <li data-end>
        <button type="button" className="druks-button druks-button--danger" disabled={blocked}
          onClick={() => setConfirm(true)}>Stop the work</button>
        <span>Nothing more happens.</span>
      </li>}
    </ul>}
    {confirm && <StopDialog label={workflow || ask.label || 'the work'} onClose={() => setConfirm(false)}
      onStop={stopBrowser ?? (() => { setConfirm(false); void choose('stop') })} />}
  </>
  return <>
    {ask.label && workflow === undefined && <h2 className="review-prompt">{ask.label}</h2>}
    {split ? <div className="review-split">
      {drawings || <div className="review-context">{decision}</div>}
      <div className="review-side">{drawings && decision}{actions}</div>
    </div> : <div className="review-context">{decision}{actions}</div>}
  </>
}

function answerWords(ask: InputRequest, control: AskControl, isAsk: boolean, changes: boolean) {
  const { label, id } = control
  if (!isAsk || !['continue', 'stop', 'request_changes'].includes(id)) {
    if (id === 'approve') return [label, 'Records your approval.']
    if (id === 'request_changes') return [label, 'Sends your feedback to the agent.']
    return [label, 'Sends your decision.']
  }
  const row = ask.singular ? ' to this ' + ask.singular : ''
  const count = ask.questions?.length ?? 0
  const next = ask.after ?? 'The work then goes on.'
  if (id === 'request_changes') return changes
    ? ['Send request', 'You are asked again after the change.']
    : [label, 'You then write what must change, and you are asked again.']
  if (id === 'stop') {
    if (ask.approves) return ['Reject', 'Nothing is approved, and nothing more happens' + row + '.']
    return count ? ['Stop without answering', 'Nothing you wrote is sent, and nothing more happens' + row + '.']
      : ['Stop the work', 'Nothing more happens' + row + '.']
  }
  if (ask.allows) return [label, 'The work goes on.']
  if (ask.sign_in) return ['I have allowed it', 'The work goes on.']
  if (ask.approves) return ['Approve', (ask.singular ? 'Marks this ' + ask.singular + ' approved. ' : 'Records your approval. ') + next]
  if (!count) return ['Confirm', next]
  const noun = count === 1 ? 'answer' : 'answers'
  const notes = ask.questions?.some(question => !question.prompt.endsWith('?'))
  return ['Send ' + noun, (notes ? 'Sends your notes' + (ask.singular ? ' on this ' + ask.singular : '') : 'Sends your ' + noun) + '. ' + next]
}

function DecisionRows({ ask, blocks, drawn, children }: {
  ask: InputRequest; blocks: Block[]; drawn: Set<string>; children: ReactNode
}) {
  const fields = ask.fields ?? []
  const missing = fields.filter(field => field.missing).map(field => field.label)
  const remaining = fields.filter(field => !field.missing && !drawn.has(field.name) &&
    !ask.editable_texts?.some(edit => edit.name === field.name))
  const plain: ReactNode[] = []
  const long: ReactNode[] = []
  const tables: ReactNode[] = []
  const media: ReactNode[] = []
  const other: Block[] = []
  const files = new Map<string, FileSummary>()
  for (const name of drawn) {
    const value = ask.preview?.values[name]
    if (value && typeof value === 'object' && 'url' in value) files.set(name, value as FileSummary)
  }
  for (const [index, block] of blocks.entries()) {
    if (block.block === 'facts') {
      for (const fact of block.facts) {
        if (drawn.size && fields.some(field => field.preview && field.label === fact.label)) continue
        plain.push(<FactRow key={index + fact.label} fact={fact} />)
      }
      continue
    }
    const form = block.block === 'table' ? 'rows' : ['image', 'video', 'link'].includes(block.block) ? 'file' : block.block
    const position = remaining.findIndex(field => field.form === form)
    const field = position < 0 ? undefined : remaining.splice(position, 1)[0]
    const label = field?.label ?? ''
    if (block.block === 'text' || block.block === 'markdown') {
      const text = block.text
      if (field?.title || text === ask.label || ask.label === label + ': “' + text + '”') continue
      if (!label) other.push(block)
      else if (block.block === 'text' && text.length <= 120 && !text.includes('\n')) {
        plain.push(<FactEntry key={index} label={label} text={text}><PlainText text={text} /></FactEntry>)
      } else {
        const content = block.block === 'markdown' ? <Markdown source={text} /> : <p>{text}</p>
        const heading = text.split('\n')[0]!.replace(/^#+\s*/u, '')
        const fold = Boolean(ask.questions?.length && !ask.approves)
        long.push(<div key={index} className="dui-fact review-long">
          <dt className="dui-fact-label dim">{label}</dt>
          <dd className="dui-fact-value">
            {fold && <details className="review-phone"><summary>{label}: {heading}</summary>{content}</details>}
            <div className={fold ? 'review-wide' : undefined}>
              {text.length > 600 && !ask.approves ? <div className="review-fold">
                <div className="review-excerpt">{block.block === 'markdown' ? <Markdown source={text.slice(0, 600) + '…'} /> : text.slice(0, 600) + '…'}</div>
                <details><summary>Show all of the {label.toLowerCase()}</summary>{content}</details>
              </div> : content}
            </div>
          </dd>
        </div>)
      }
    } else if (block.block === 'table') {
      const count = block.rows.length
      tables.push(<div className="dui-fact dui-fact-block" key={index}>
        <dt className="dui-fact-label dim">{label || block.title} · {count} {field?.plural || (count === 1 ? 'row' : 'rows')}</dt>
        <dd className="dui-fact-value">
          <Blocks blocks={[{ ...block, rows: block.rows.slice(0, 10) }]} />
          {count > 10 && <details><summary>Show {count - 10} more rows</summary>
            <Blocks blocks={[{ ...block, rows: block.rows.slice(10) }]} />
          </details>}
        </dd>
      </div>)
    } else if (field && form === 'file') {
      if (field.file && block.block === 'link') files.set(field.name, field.file)
      if (!field.file || block.block !== 'link') media.push(<div className="dui-fact dui-fact-block" key={index}>
        <dt className="dui-fact-label dim">{label}</dt>
        <dd className="dui-fact-value"><Blocks blocks={[block]} /></dd>
      </div>)
    } else other.push(block)
  }
  return <>
    <dl className="dui-fact-list">
      {children}{plain}{long}{tables}{media}
      {[...files].map(([name, file]) => <FactEntry key={name}
        label={fields.find(field => field.name === name)?.label || 'File'} text={file.name}>
        {file.name} {file.size != null && <span className="dim">{fileSize(file.size)}</span>}{' '}
        <a className="dui-link" href={file.url} target="_blank" rel="noreferrer">Open</a>
      </FactEntry>)}
    </dl>
    {missing.length > 0 && <p className="dui-missing">Not filled in: {new Intl.ListFormat('en-GB').format(missing)}</p>}
    {other.length > 0 && <Blocks blocks={other} />}
  </>
}

export function StopDialog({ label, reason, onStop, onClose }: {
  label: string; reason?: boolean; onStop: (text: string) => Promise<void> | void; onClose: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { ref.current!.showModal() }, [])
  return <dialog ref={ref} className="dui-dialog" data-small aria-labelledby={id}
    onCancel={event => { if (busy) event.preventDefault() }} onClose={onClose}>
    <div className="dui-dialog-head">
      <h2 className="dui-dialog-title" id={id}>Stop “{label}”?</h2>
      <button className="druks-button druks-button--quiet druks-button--icon-only" aria-label="Close" disabled={busy}
        onClick={onClose}><X aria-hidden /></button>
    </div>
    <div className="dui-dialog-body">
      <p>What is already done is kept. The rest is not done.</p>
      {reason && <label className="dui-field-label">Reason <span className="dui-field-required">optional</span>
        <textarea className="dui-input" maxLength={500} value={text} onChange={event => setText(event.target.value)} />
      </label>}
      {error && <p className="dui-field-error" role="alert">{error}</p>}
    </div>
    <div className="dui-form-submit">
      <button className="druks-button druks-button--quiet" disabled={busy} onClick={onClose}>Keep it going</button>
      <button className="druks-button druks-button--danger" disabled={busy} onClick={async () => {
        setBusy(true)
        try {
          await onStop(text.trim())
        } catch (caught) {
          setBusy(false)
          setError(caught instanceof Error ? caught.message : 'Druks could not be reached. Try again.')
        }
      }}>Stop the work</button>
    </div>
  </dialog>
}
