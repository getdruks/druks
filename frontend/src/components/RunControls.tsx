import { useContext, useEffect, useId, useState } from 'react'

import { api } from '../api/client'
import type { ArtifactContent, Block, GateAnswer, InputRequest } from '../api/types'
import { Blocks } from '../druksui/Blocks'
import { HasExactTimesContext, PagesContext } from '../druksui/pages'
import { AccountDrawing, PreviewTabs } from '../druksui/PreviewTabs'
import { PREVIEWS, useOpenPreview } from '../druksui/previews'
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

/** Goes on with a run that stopped, on the current version of its file. */
export function ContinueRun({
  runId,
  onContinued,
}: {
  runId: string
  onContinued: (runId: string) => void
}) {
  const [isPending, setIsPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function goOn() {
    setIsPending(true)
    setError(null)
    try {
      onContinued((await api.continueRun(runId)).run)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'could not continue')
    } finally {
      setIsPending(false)
    }
  }

  return (
    <>
      <button type="button" className="ins-run-link druks-button druks-button--quiet druks-button--compact" disabled={isPending} onClick={goOn}>
        {isPending ? 'continuing…' : 'continue on the current file'}
      </button>
      {error && <span className="review-error" role="alert">{error}</span>}
    </>
  )
}

export function InAppReview({
  runId,
  ask,
  gate,
  send,
  disabled = false,
}: {
  runId: string
  ask: InputRequest
  // The gate that the run waits on. An ask step's gate, ask, shows one question at a time,
  // with Stop on each one, and takes the note of Request changes in a box of its own.
  gate?: string
  disabled?: boolean
  // How the answer reaches the platform. A page's GateControls answers through
  // the gate route with the run's parkedAt; without one, this resumes the run.
  send?: (answer: Omit<GateAnswer, 'parkedAt'>) => Promise<unknown>
}) {
  const formId = useId()
  const pages = useContext(PagesContext)
  const [answers, setAnswers] = useState<Record<string, string>>({})
  const [drafts, setDrafts] = useState(() => new Map<string, string>())
  const [note, setNote] = useState('')
  const [shownIndex, setShownIndex] = useState(0)
  const [isRequestingChanges, setIsRequestingChanges] = useState(false)
  const [isPending, setIsPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // The shell draws only the accounts of a service that it has a drawing of.
  const previews = (ask.preview?.accounts ?? []).filter(({ service }) => PREVIEWS[service])
  const { current: openPreview, open } = useOpenPreview(previews)
  // A drawing shows the text that the person types. A request for changes shows the
  // texts as the row holds them.
  const drawnValues = { ...ask.preview?.values, ...(isRequestingChanges ? {} : Object.fromEntries(drafts)) }
  // The open drawing shows these fields, and each other drawing shows the rest of the drawn ones.
  const openNames = Object.values(openPreview?.fields ?? {})
  const drawnNames = previews.flatMap(({ fields }) => Object.values(fields))
  const context = openPreview ? ask.preview?.context : ask.context
  let critique = ''
  let blocks: Block[] = []
  if (typeof context === 'string') critique = context.trim()
  else if (context) blocks = context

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

  const questions = ask.questions ?? []
  const editableTexts = ask.editable_texts ?? []
  const hasEmptyDraft = [...drafts.values()].some((text) => !text.trim())
  const isAskStep = gate === 'ask'
  const isLastShown = !isAskStep || shownIndex >= questions.length - 1
  // A card never has three buttons, and the answer of an approval is Approve. So the
  // control that stops is quiet text beside Request changes and on an approval.
  const canRequestChanges = isAskStep && ask.controls?.some((control) => control.id === 'request_changes')
  const isStopQuiet = Boolean(ask.approves || canRequestChanges)

  async function choose(control: string) {
    setIsPending(true)
    setError(null)
    const answer: Omit<GateAnswer, 'parkedAt'> = { control, answers: written, note: note.trim() }
    if (control === 'continue') {
      for (const { name, value } of editableTexts) {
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
      } else {
        await api.resumeRun(runId, answer)
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'could not submit')
      setIsPending(false)
    }
  }

  function textBox({ name, max_length }: typeof editableTexts[number]) {
    return (
      <textarea
        className="review-note"
        key={name}
        rows={openNames.includes(name) ? 10 : 4}
        maxLength={max_length}
        aria-labelledby={`${formId}-text-${name}`}
        value={drafts.get(name)}
        disabled={disabled || isPending}
        onChange={(event) => setDrafts(new Map(drafts).set(name, event.target.value))}
      />
    )
  }

  const content = blocks.length > 0 && (
    <PagesContext.Provider value={{ ...pages, isOnPage: false }}>
      <HasExactTimesContext.Provider value={Boolean(ask.approves)}>
        <Blocks blocks={blocks} />
      </HasExactTimesContext.Provider>
    </PagesContext.Provider>
  )
  const details = (
    <>
      {!openPreview && content ? <div className="review-artifact">{content}</div> : content}
      {editableTexts.map((field) => {
        const { name, label, type, value } = field
        const isDrawn = openNames.includes(name)
        if (isDrawn ? isRequestingChanges : drawnNames.includes(name)) return null
        const isEditing = !isRequestingChanges && drafts.has(name)
        const labelId = `${formId}-text-${name}`
        const text = type === 'markdown' ? <Markdown source={value} /> : <p>{value}</p>
        return (
          <div className="review-text" key={name} data-drawn={isDrawn || undefined}>
            <div className="review-text-label">
              <span id={labelId}>{label}</span>
              {!isRequestingChanges && (
                <button
                  type="button"
                  className="druks-action-link"
                  aria-describedby={labelId}
                  disabled={disabled || isPending}
                  onClick={() => {
                    const nextDrafts = new Map(drafts)
                    if (isEditing) nextDrafts.delete(name)
                    else nextDrafts.set(name, value)
                    setDrafts(nextDrafts)
                  }}
                >
                  {isEditing ? 'Cancel' : isDrawn ? 'Edit the text' : 'Edit'}
                </button>
              )}
            </div>
            {!isDrawn && (isEditing ? textBox(field) : text)}
          </div>
        )
      })}
    </>
  )

  const reviewedContent = (
    <>
      {ask.artifact_id &&
        !artifact &&
        (hasArtifactFailed ? (
          <div className="review-error" role="alert">
            Could not load the review artifact.{' '}
            <button className="druks-button" onClick={() => setAttempt((current) => current + 1)}>
              Retry
            </button>
          </div>
        ) : (
          <p role="status">Loading review artifact…</p>
        ))}
      {critique && (
        <div className="review-artifact">
          <div className="review-artifact-title">Critique</div>
          <Markdown source={critique} />
        </div>
      )}
      {openPreview ? (
        <PreviewTabs previews={previews} current={openPreview} onOpen={open} className="review-preview">
          <AccountDrawing preview={openPreview} values={drawnValues} />
          <div className="review-preview-details">{details}</div>
          {!isRequestingChanges &&
            editableTexts.filter(({ name }) => openNames.includes(name) && drafts.has(name)).map(textBox)}
        </PreviewTabs>
      ) : details}
      {artifact && (
        <div className="review-artifact">
          <div className="review-artifact-title">{artifact.title}</div>
          <Markdown source={artifact.content} />
        </div>
      )}
    </>
  )

  if (isRequestingChanges) {
    return (
      <div className="ins-needs review-changes">
        <label className="review-prompt" htmlFor={`${formId}-note`}>
          What must change?
        </label>
        <textarea
          id={`${formId}-note`}
          className="review-note"
          value={note}
          onChange={(event) => setNote(event.target.value)}
        />
        <div className="review-controls">
          <button
            className="druks-button druks-button--primary"
            disabled={disabled || isPending || !note.trim()}
            onClick={() => choose('request_changes')}
          >
            Send request
          </button>
          <button
            className="druks-button"
            disabled={isPending}
            onClick={() => {
              setNote('')
              setError(null)
              setIsRequestingChanges(false)
            }}
          >
            Cancel
          </button>
        </div>
        {error && <div className="review-error">{error}</div>}
        {reviewedContent}
      </div>
    )
  }

  return (
    <div className="ins-needs">
      {ask.label && <div className="review-prompt">{ask.label}</div>}
      {reviewedContent}
      {(isAskStep ? questions.slice(shownIndex, shownIndex + 1) : questions).map((question) => {
        const picked = answers[question.id] ?? ''
        return (
          <fieldset key={question.id} className="review-question">
            <legend>{question.prompt}</legend>
            {question.options.length === 0 && (
              <textarea
                className="review-note"
                aria-label={question.prompt}
                value={picked}
                onChange={(event) => setAnswers((current) => ({ ...current, [question.id]: event.target.value }))}
              />
            )}
            {question.options.map((option) => (
              <label key={option.id} className="review-option">
                <input
                  type="radio"
                  name={`${formId}-${question.id}`}
                  checked={picked === option.id}
                  onChange={() => setAnswers((current) => ({ ...current, [question.id]: option.id }))}
                />
                {option.label}
                {option.recommended && <span className="review-recommended">recommended</span>}
              </label>
            ))}
          </fieldset>
        )
      })}
      {!isAskStep && ask.reply_fields?.includes('note') && (
        <>
          <label className="review-note-label" htmlFor={`${formId}-note`}>
            Your note
          </label>
          <textarea
            id={`${formId}-note`}
            className="review-note"
            placeholder="optional note — what should change?"
            value={note}
            onChange={(event) => setNote(event.target.value)}
          />
          <div className="review-helper">A note is sent to the agent as feedback.</div>
        </>
      )}
      <div className="review-controls">
        {isAskStep && shownIndex > 0 && (
          <button className="druks-button" disabled={isPending} onClick={() => setShownIndex(shownIndex - 1)}>
            Back
          </button>
        )}
        {!isLastShown && (
          <button className="druks-button druks-button--primary" onClick={() => setShownIndex(shownIndex + 1)}>
            Next
          </button>
        )}
        {ask.controls?.filter((control) => isLastShown || control.id === 'stop').map((control) => {
          const opensNoteBox = isAskStep && control.id === 'request_changes'
          const needsGuidance =
            !opensNoteBox && control.note_required && !note.trim() && Object.keys(written).length === 0
          let variant = ''
          if (control.id === 'approve' || (control.id === 'continue' && ask.approves)) variant = 'druks-button--primary'
          else if (control.id === 'cancel') variant = 'druks-button--danger'
          else if (control.id === 'stop' && isStopQuiet) variant = 'druks-button--quiet'
          return (
            <button
              key={control.id}
              className={`review-btn review-btn-${control.id} druks-button ${variant}`}
              disabled={disabled || isPending || needsGuidance || (control.id === 'continue' && hasEmptyDraft)}
              title={needsGuidance ? 'add an answer or a note first' : undefined}
              onClick={() => {
                if (opensNoteBox) setIsRequestingChanges(true)
                else void choose(control.id)
              }}
            >
              {control.label}
            </button>
          )
        })}
      </div>
      {error && <div className="review-error">{error}</div>}
    </div>
  )
}
