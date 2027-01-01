import { useQueryClient } from '@tanstack/react-query'
import { ChevronDown, Plus, X } from 'lucide-react'
import { useContext, useEffect, useId, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import { createPortal } from 'react-dom'
import { useLocation } from 'wouter'

import { ApiError, api } from '../api/client'
import { type ActionMessage, ActionMessageContext } from '../lib/shell'
import { useRawLocation } from '../lib/useRawLocation'
import type {
  Action, Block, Field, FileSummary, Menu as PageMenu, Operation, PageSnapshot, WorkflowStart,
} from '../api/types'
import { Menu } from '../components/Menu'
import { MessageBar } from '../components/MessageBar'
import { LinkControl } from './LinkControl'
import { Fields } from './Fields'
import { isTyped, listInputs, startingValue } from './fieldValues'
import {
  hrefForLink,
  isOutbound,
  isServerHref,
  mergeRegion,
  pageFilterSearch,
  pageQueryKey,
  PagesContext,
  RegionContext,
} from './pages'
import './Form.css'

// What a submitted form or action sends: the action's own arguments first, then
// the values the operator gave.
type Payload = Record<string, unknown>

function actionButtonClass(tone: Action['tone']) {
  const classes = ['druks-button']
  if (tone === 'primary') classes.push('druks-button--primary')
  if (tone === 'danger') classes.push('druks-button--danger', 'druks-button--quiet')
  return classes.join(' ')
}

type FormBlock = Omit<Extract<Block, { block: 'form' }>, 'block'>

/** An in-place edit starts with the values of the page. An add form opens with inputs. */
export function Form(form: FormBlock) {
  const { editHref } = useContext(PagesContext)
  if (form.layout === 'inplace' && editHref) {
    return (
      <div className="dui-form dui-form-inplace">
        {form.description && <p className="dui-form-desc dim">{form.description}</p>}
        <Fields fields={form.fields} title={form.title} layout="inplace" isReadOnly />
      </div>
    )
  }
  return <FormInputs {...form} />
}

function FormInputs({ title, description, fields, action, extraActions, submit, layout }: FormBlock) {
  const { formActionsElement, extraActionsElement, cancelHref, operations } = useContext(PagesContext)
  const isInPlace = layout === 'inplace'
  const id = useId()
  const formId = isInPlace ? id : undefined
  const inputs = listInputs(fields)
  const fieldState = useFieldState(inputs)
  const isLive = submit === 'change'
  const run = useAction(inputs, {
    isLive,
    onSuccess: isLive ? undefined : fieldState.clear,
    returnHref: isInPlace ? cancelHref : undefined,
  })
  const hasUnsentEdit = useRef(false)
  const changedNames = useRef(new Set<string>())
  const heading = (
    <>
      {title && !isInPlace && <h2 className="dui-block-title">{title}</h2>}
      {description && <p className="dui-form-desc dim">{description}</p>}
    </>
  )
  const immediate = new Set(inputs.filter((field) => !isTyped(field)).map((field) => field.name))

  function commit(values: Payload) {
    hasUnsentEdit.current = false
    void run.call(action, getValuesToSend(action, values))
  }

  function commitUnsentEdit() {
    if (hasUnsentEdit.current) commit(fieldState.values)
  }

  function getValuesToSend(target: Action, values: Payload) {
    // A PATCH writes only the fields that it gets.
    const isPatch = operations.some((one) => one.id === target.operation && one.method === 'PATCH')
    if (!isPatch) return values
    // A field that the person did not change keeps what a workflow or another person
    // wrote to it after the form opened.
    return Object.fromEntries(
      Object.entries(values).filter(([name, value]) => {
        // A live form that sent a value also sends the one that the person goes back to.
        if (isLive) return changedNames.current.has(name)
        return JSON.stringify(value) !== JSON.stringify(fieldState.startingValues[name])
      }),
    )
  }

  const submitTone = isInPlace && cancelHref && action.tone === 'default' ? 'primary' : action.tone
  // The header of the page shows the buttons of an in-place form: the other actions
  // before Cancel, and the action of the form after it.
  const submitElement = isInPlace && formActionsElement
  const extrasElement = isInPlace && extraActionsElement
  const extraButtons = extraActions.map((extra) => (
    <button
      key={`${extra.operation}:${extra.label}`}
      type="button"
      className={actionButtonClass(extra.tone)}
      disabled={run.blocked}
      aria-busy={run.pending}
      onClick={() => void run.call(extra, getValuesToSend(extra, fieldState.values))}
    >
      {extra.label}
    </button>
  ))
  const buttons = !isLive && (
    <div className="dui-form-submit">
      {run.asked ? (
        <Confirm action={run.asked.action} run={run} />
      ) : (
        <>
          <button
            type="submit"
            form={formId}
            className={actionButtonClass(submitTone)}
            disabled={run.blocked}
            aria-busy={run.pending}
          >
            {action.label}
          </button>
          {!extrasElement && extraButtons}
        </>
      )}
    </div>
  )

  const classes = ['dui-form', `dui-form-${layout}`]
  if (isLive) classes.push('dui-form-live')
  return (
    <form
      id={formId}
      className={classes.join(' ')}
      onSubmit={(event) => {
        event.preventDefault()
        if (!isLive) void run.call(action, getValuesToSend(action, fieldState.values))
      }}
    >
      {heading}
      <Fields
        values={fieldState.values}
        errors={run.fieldErrors}
        resets={fieldState.resets}
        fields={fields}
        title={isInPlace ? title : undefined}
        onChange={(name, value) => {
          fieldState.change(name, value)
          hasUnsentEdit.current = true
          changedNames.current.add(name)
          if (isLive && immediate.has(name)) commit({ ...fieldState.values, [name]: value })
        }}
        onBlur={isLive ? commitUnsentEdit : undefined}
        layout={isInPlace && action.link ? 'add' : layout}
      />
      {extrasElement && !isLive && !run.asked && extraButtons.length > 0 &&
        createPortal(<div className="dui-form-submit">{extraButtons}</div>, extrasElement)}
      {submitElement ? createPortal(buttons, submitElement) : buttons}
    </form>
  )
}

function handedOffUrl(result: unknown): string | null {
  if (!result || typeof result !== 'object' || Object.keys(result).join() !== 'url') return null
  const url = Reflect.get(result, 'url')
  return typeof url === 'string' && /^https?:\/\//.test(url) ? url : null
}

/** A control that calls one of the app's operations on its own. */
export function ActionButton({
  action,
  values = {},
  disabled = false,
}: {
  action: Action
  values?: Record<string, unknown>
  disabled?: boolean
}) {
  const { operations, snapshot } = useContext(PagesContext)
  const reason = snapshot?.disabledStarts?.[action.operation]
  if (reason !== undefined) return (
    <div className="dui-disabled">
      <button className="druks-button" disabled>{action.label}</button>
      {reason.startsWith('Needs ') && <p className="dim">“{action.label}” needs {reason.slice(6)}</p>}
    </div>
  )
  const isKnown = operations.some((one) => one.id === action.operation)
  if (!isKnown) {
    return (
      <span className="dui-action dui-action-broken" title={`no operation named ${action.operation}`}>
        {action.label}
      </span>
    )
  }
  if (action.fields.length) return <FieldAction action={action} />
  return <ImmediateAction action={action} values={values} disabled={disabled} />
}

function ImmediateAction({
  action,
  values,
  disabled,
}: {
  action: Action
  values: Record<string, unknown>
  disabled: boolean
}) {
  const run = useAction()

  if (run.asked) return <Confirm action={run.asked.action} run={run} />
  return (
    <button
      type="button"
      className={actionButtonClass(action.tone)}
      disabled={run.blocked || disabled}
      aria-busy={run.pending}
      onClick={() => void run.call(action, values)}
    >
      {action.label}
    </button>
  )
}

export function ActionMenu({ menu }: { menu: PageMenu }) {
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null)
  const [selectedAction, setSelectedAction] = useState<Action | null>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const { operations, snapshot } = useContext(PagesContext)
  const run = useAction()
  // The question takes the place of the button, so the focus goes back to the button after
  // it. A disabled button takes no focus, so the focus waits for the action to end.
  const hasAsked = useRef(false)
  useEffect(() => {
    if (run.asked) {
      hasAsked.current = true
    } else if (hasAsked.current && !run.blocked) {
      hasAsked.current = false
      trigger.current?.focus()
    }
  }, [run.asked, run.blocked])

  function close() {
    setAnchor(null)
    trigger.current?.focus()
  }

  function onMenuKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === 'Tab') close()
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      const items = Array.from(event.currentTarget.querySelectorAll<HTMLElement>('[role="menuitem"]'))
      const index = items.indexOf(event.target as HTMLElement)
      const step = event.key === 'ArrowDown' ? 1 : -1
      items[(index + step + items.length) % items.length]!.focus()
    }
  }

  if (run.asked) return <Confirm action={run.asked.action} run={run} />
  return (
    <>
      <button
        type="button"
        ref={trigger}
        className={actionButtonClass((snapshot?.tabCounts || snapshot?.overview) &&
          !menu.controls.some((item) => item.tone === 'primary') ? 'default' : 'primary')}
        aria-haspopup="menu"
        aria-expanded={Boolean(anchor)}
        disabled={run.blocked}
        aria-busy={run.pending}
        onClick={(event) => setAnchor(anchor ? null : event.currentTarget)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' || event.key === 'ArrowDown') {
            event.preventDefault()
            setAnchor(event.currentTarget)
          }
        }}
      >
        {menu.label}
        <ChevronDown size={15} aria-hidden="true" />
      </button>
      {anchor && (
        <Menu anchor={anchor} align="end" className="dui-menu" onClose={close}>
          <div role="menu" aria-label={menu.label} onKeyDown={onMenuKeyDown}>
            {menu.controls.map((item, index) => {
              if (item.block === 'link') {
                return <LinkControl key={index} link={item} className="" onSelect={close} />
              }
              if (operations.some((one) => one.id === item.operation)) {
                const reason = snapshot?.disabledStarts?.[item.operation]
                return (
                  <button
                    key={index}
                    type="button"
                    role="menuitem"
                    data-tone={item.tone}
                    aria-disabled={reason !== undefined || undefined}
                    tabIndex={-1}
                    onClick={() => {
                      if (reason !== undefined) return
                      close()
                      if (item.fields.length) setSelectedAction(item)
                      else void run.call(item, {})
                    }}
                  >
                    {item.label}
                    {reason && <small>{reason}</small>}
                  </button>
                )
              }
              return (
                <span
                  key={index}
                  role="menuitem"
                  aria-disabled="true"
                  tabIndex={-1}
                  className="dui-action-broken"
                  title={`no operation named ${item.operation}`}
                >
                  {item.label}
                </span>
              )
            })}
          </div>
        </Menu>
      )}
      {selectedAction && <ActionDialog action={selectedAction} onDismiss={() => {
        setSelectedAction(null)
        trigger.current?.focus()
      }} />}
    </>
  )
}

function FieldAction({ action }: { action: Action }) {
  const [isOpen, setIsOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  return (
    <>
      <button
        ref={trigger}
        type="button"
        className={`${actionButtonClass(action.tone)} dui-dialog-trigger`}
        onClick={() => setIsOpen(true)}
      >
        {action.operation.startsWith('add_') && <Plus aria-hidden="true" />}
        {action.label}
      </button>
      {isOpen && <ActionDialog action={action} onDismiss={() => {
        setIsOpen(false)
        trigger.current?.focus()
      }} />}
    </>
  )
}

function ActionDialog({ action, onDismiss }: { action: Action; onDismiss: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  const fieldState = useFieldState(action.fields)
  const [refusal, setRefusal] = useState<ActionMessage | null>(null)
  const run = useAction(action.fields, { onRefusal: setRefusal, onSuccess: dismiss })
  // The window has one main button, whatever the look of the button that opened it.
  const tone = action.tone === 'default' ? 'primary' : action.tone

  useEffect(() => {
    const node = dialog.current!
    if (!node.open) node.showModal()
    const firstField = node.querySelector<HTMLElement>(
      'input:not(:disabled), textarea:not(:disabled), select:not(:disabled)',
    )
    const firstControl = firstField ?? node.querySelector<HTMLElement>('button:not(:disabled)')
    firstControl?.focus()
  }, [])

  function dismiss() {
    dialog.current?.close()
  }

  return (
    <dialog
      ref={dialog}
      className="dui-dialog"
      data-small={action.fields.length <= 3 || undefined}
      data-long={action.fields.length >= 7 || undefined}
      aria-labelledby={titleId}
      onCancel={(event) => {
        if (run.pending) event.preventDefault()
      }}
      onClose={onDismiss}
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          const bounds = event.currentTarget.getBoundingClientRect()
          const isOutside =
            event.clientX < bounds.left ||
            event.clientX > bounds.right ||
            event.clientY < bounds.top ||
            event.clientY > bounds.bottom
          if (isOutside && !run.pending) dismiss()
        }
      }}
    >
      {refusal && <MessageBar message={refusal} onClose={() => setRefusal(null)} />}
      <div className="dui-dialog-head">
        <h2 id={titleId} className="dui-dialog-title">
          {action.label}
        </h2>
        <button
          type="button"
          className="dui-dialog-close druks-button druks-button--quiet druks-button--icon-only"
          aria-label={`Close ${action.label}`}
          disabled={run.pending}
          onClick={dismiss}
        >
          <X size={16} aria-hidden="true" />
        </button>
      </div>
      <form
        className="dui-form"
        onSubmit={(event) => {
          event.preventDefault()
          void run.call(action, fieldState.values)
        }}
      >
        <div className="dui-dialog-body">
          <Fields
            fields={action.fields}
            values={fieldState.values}
            errors={run.fieldErrors}
            resets={fieldState.resets}
            onChange={fieldState.change}
          />
        </div>
        <div className="dui-form-submit">
          <button type="button" className="druks-button druks-button--quiet" disabled={run.pending} onClick={dismiss}>
            Cancel
          </button>
          <button
            type="submit"
            className={actionButtonClass(tone)}
            disabled={run.blocked}
            aria-busy={run.pending}
          >
            {action.label}
          </button>
        </div>
      </form>
    </dialog>
  )
}

// eslint-disable-next-line react-refresh/only-export-components -- the chat's question form keeps its fields the same way
export function useFieldState(fields: Field[]) {
  // A refresh can put different fields in the same React position. Reset the
  // edits so the next operation carries the fields that are on screen.
  const shape = fields.map((one) => `${one.field}:${one.name}`).join('|')
  const [known, setKnown] = useState(shape)
  // Only the fields that the person changed, each with the value that they saw at the
  // first change. A later read of the page gives its values to the other fields.
  const [edits, setEdits] = useState<{ startingValues: Payload; values: Payload } | null>(null)
  const [resetCount, setResetCount] = useState(0)
  const pageValues: Payload = Object.fromEntries(fields.map(startingValue))
  const startingValues: Payload = { ...pageValues, ...edits?.startingValues }
  const values: Payload = { ...pageValues, ...edits?.values }
  // An input that holds its own state starts again with a new key: after a clear or a fill,
  // and when the page changes the value of a field that the person did not change.
  const resets = Object.fromEntries(
    fields.map(({ name }) => [name, `${resetCount}:${JSON.stringify(startingValues[name])}`]),
  )
  if (known !== shape) {
    setKnown(shape)
    setEdits(null)
  }

  return {
    startingValues,
    values,
    resets,
    change: (name: string, value: unknown) =>
      setEdits({
        startingValues: { ...edits?.startingValues, [name]: startingValues[name] },
        values: { ...edits?.values, [name]: value },
      }),
    fill: (next: Payload) => {
      setEdits({ startingValues, values: next })
      setResetCount((count) => count + 1)
    },
    clear: () => {
      setEdits(null)
      setResetCount((count) => count + 1)
    },
  }
}

// An action that asks first asks in the page, in the page's own type and
// colour. The browser's own dialog is the one thing an author cannot restyle.
function Confirm({ action, run }: {
  action: Action
  run: ReturnType<typeof useAction>
}) {
  return (
    <span className="dui-confirm">
      <span className="dui-confirm-ask">{action.confirm}</span>
      <button
        type="button"
        className={actionButtonClass(action.tone)}
        disabled={run.blocked}
        aria-busy={run.pending}
        onClick={() => void run.confirm()}
      >
        {action.label}
      </button>
      <button type="button" className={actionButtonClass('default')} disabled={run.blocked} onClick={run.back}>
        Back
      </button>
    </span>
  )
}

// Everything an action does once someone presses it: ask first when it says to,
// send the one payload, keep a second press out while it runs, and then stay,
// refresh, or navigate. A form shares one run; `call` takes the action.
// eslint-disable-next-line react-refresh/only-export-components -- drop zones run the same action hook
export function useAction(fields: Field[] = [], {
  isLive = false,
  returnHref,
  onSuccess,
  onRefusal,
}: {
  isLive?: boolean
  returnHref?: string
  onSuccess?: (result: unknown) => void
  onRefusal?: (message: ActionMessage) => void
} = {}) {
  const [pending, setPending] = useState(false)
  const [saved, setSaved] = useState(false)
  // The action that is asking and the payload it holds; null when none asks.
  const [asked, setAsked] = useState<{ action: Action; values: Payload } | null>(null)
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({})
  const { app, pages, operations, path: ownPath, manifest, snapshot } = useContext(PagesContext)
  const { showMessage } = useContext(ActionMessageContext)
  const region = useContext(RegionContext)
  const queryClient = useQueryClient()
  const { path: rawPath, search, base } = useRawLocation()
  const [, navigate] = useLocation()
  const location = rawPath.slice(base.length)

  async function call(next: Action, values: Payload) {
    // `blocked` keeps a button down after a save. A drop zone and a form that saves by
    // itself have no button, and each call of theirs is a new change.
    if (pending) return
    if (next.confirm) {
      setAsked({ action: next, values })
      return
    }
    await perform(next, values)
  }

  async function confirm() {
    if (asked && !pending && !saved) {
      setAsked(null)
      await perform(asked.action, asked.values)
    }
  }

  async function perform(next: Action, values: Payload) {
    const pressedPath = window.location.pathname
    function refuse(text: string) {
      const refusal: ActionMessage = { role: 'alert', text }
      // A modal dialog makes the page behind it inert.
      if (onRefusal) {
        showMessage(null)
        onRefusal(refusal)
      } else {
        showMessage(refusal)
      }
      setPending(false)
    }

    const target = operations.find((one) => one.id === next.operation)
    if (!target) {
      refuse(`this app declares no operation named ${next.operation}`)
      return
    }
    setPending(true)
    setSaved(false)
    setFieldErrors({})
    let result: unknown
    try {
      const { payload, failures } = await store(values)
      if (Object.keys(failures).length) {
        setFieldErrors(failures)
        refuse(FIELD_MESSAGE)
        return
      }
      const { path, body, missing } = address(target, { ...next.arguments, ...payload })
      if (missing.length) {
        refuse(`this action carries no value for ${missing.join(', ')}`)
        return
      }
      result = await api.callOperation(target.method, path, body)
    } catch (error) {
      // A validation error names its source. Errors for fields on this form
      // belong to those fields. The bar shows the rest.
      const { fields: fieldProblems, rest } = problems(error, fields, manifest)
      setFieldErrors(fieldProblems)
      refuse(rest)
      return
    }
    setSaved(true)
    setPending(false)
    try {
      await finish(next, result, pressedPath)
      onSuccess?.(result)
      setSaved(false)
    } catch (error) {
      refuse(`saved, but the page did not refresh: ${message(error)}`)
    }
  }

  // A picked file becomes a stored file before the operation runs, so the
  // operation takes an id and never the bytes. One that will not store says so
  // on its own field.
  async function store(values: Payload) {
    const payload: Payload = { ...values }
    const failures: Record<string, string> = {}
    for (const field of fields) {
      if (field.field !== 'multi_upload' || !Object.hasOwn(values, field.name)) continue
      const files = values[field.name] as (File | FileSummary)[]
      if (field.isRequired && files.length === 0) {
        failures[field.name] = 'Choose at least one file.'
        continue
      }
      try {
        const ids: string[] = []
        for (const file of files) {
          // A file that the field holds has an id already.
          ids.push(file instanceof File ? (await api.upload(app, file)).id : file.id)
        }
        payload[field.name] = ids
      } catch (error) {
        failures[field.name] = message(error)
      }
    }
    for (const [name, value] of Object.entries(values)) {
      if (!(value instanceof File)) continue
      try {
        payload[name] = (await api.upload(app, value)).id
      } catch (error) {
        failures[name] = message(error)
      }
    }
    for (const field of fields) {
      if (field.field !== 'upload') continue
      const value = values[field.name] as FileSummary | File | null
      // The file that the field holds is not sent again, and an empty field sends
      // nothing. A field whose file the person removed sends null.
      if (!(value instanceof File) && value?.id === field.value?.id) delete payload[field.name]
    }
    return { payload, failures }
  }

  // A returned row can have a url column, so only an answer of exactly {url}
  // hands off. ``pressedPath`` is the address where the person pressed the action.
  async function finish(next: Action, result: unknown, pressedPath: string) {
    const outbound = handedOffUrl(result)
    if (outbound) {
      window.location.assign(outbound)
      return
    }
    const operationMessage = result && typeof result === 'object' && 'message' in result && result.message
    const text = typeof operationMessage === 'string' && operationMessage ? operationMessage : `${next.label} done.`
    const success: ActionMessage | null = isLive ? null : { role: 'status', text }
    if (success && snapshot?.overview && !next.fields.length && next.operation.startsWith('start_')) {
      success.run = (result as WorkflowStart).id
    }
    const href = next.link ? hrefForLink(next.link, app, pages) : returnHref
    if (next.link && !href) throw new Error(`this action links to no page named ${next.link.page}`)
    if (href) {
      // The person can be on another page by now, and that page stays open.
      const isActionPageOpen = () => window.location.pathname === pressedPath
      if (isOutbound(href) || isServerHref(href)) {
        if (isActionPageOpen()) window.location.assign(href)
        return
      }
      const target = new URL(href, window.location.origin)
      // AppPage splits /<app><path> into the app and the path for its cache key.
      const [, owner] = target.pathname.split('/')
      if (owner) {
        const path = target.pathname.slice(owner.length + 1)
        const queryKey = pageQueryKey(owner, path, pageFilterSearch(target.search))
        // A reset removes the page from the screen. The page that is open reads in place, and
        // keeps what the person typed in a question or in another form.
        if (queryClient.getQueryCache().find({ queryKey })?.isActive()) {
          await queryClient.invalidateQueries({ queryKey }, { throwOnError: true })
        } else {
          await queryClient.resetQueries({ queryKey })
        }
      }
      if (!isActionPageOpen()) return
      navigate(href)
      showMessage(success, target.pathname + target.search)
      return
    }
    if (next.refresh === 'page') {
      await queryClient.invalidateQueries({ queryKey: ['gate'] })
      // A failed read rejects, so the person reads that the save worked and the page did not refresh.
      await queryClient.invalidateQueries({ queryKey: ['page', app], type: 'active' }, { throwOnError: true })
    }
    if (next.refresh === 'region') await reregion()
    showMessage(success)
  }

  // A region refresh reads the page again and swaps in only the region the
  // action sits in, so everything around it stays as the operator left it.
  async function reregion() {
    const path = ownPath ?? location.slice(`/${app}`.length)
    // A page that a message shows takes no filters from the browser's address.
    const filters = ownPath === undefined ? pageFilterSearch(search) : ''
    const fresh = await (filters ? api.readPage(app, path, filters) : api.readPage(app, path))
    queryClient.setQueryData(pageQueryKey(app, path, filters), (previous?: PageSnapshot) =>
      previous ? mergeRegion(previous, fresh, region) : fresh,
    )
    await queryClient.invalidateQueries({ queryKey: ['gate'] })
  }

  return {
    pending,
    blocked: pending || saved,
    fieldErrors,
    call,
    confirm,
    back: () => setAsked(null),
    asked,
  }
}

// The operation's path parameters come out of the payload; everything left is
// the JSON body. A path the payload cannot fill is named rather than sent.
function address(
  target: Operation,
  payload: Payload,
): { path: string; body: Payload; missing: string[] } {
  const body = { ...payload }
  const missing: string[] = []
  const path = target.path.replace(
    /\{([a-zA-Z_][a-zA-Z0-9_]*)(:path)?\}/g,
    (_whole, name: string) => {
      const value = body[name]
      delete body[name]
      if (value === undefined || value === null || value === '') {
        missing.push(name)
        return ''
      }
      return encodeURIComponent(String(value))
    },
  )
  return { path, body, missing }
}

// Pydantic embeds the submitted input in many of its messages, so the server's
// own words about a secret can print the token back on screen.
const SECRET_MESSAGE = 'This value is not valid.'
const SECRET_FORM_MESSAGE = 'Some of what you entered is not valid.'
const FIELD_MESSAGE = 'Correct the field that is marked.'

interface ValidationIssue {
  loc?: unknown[]
  msg?: string
  type?: string
  ctx?: { max_length?: number }
}

function correction(field: Field, issue: ValidationIssue, missing: boolean) {
  if (missing) {
    switch (field.field) {
      case 'date_time': return 'Choose a date and time.'
      case 'select': case 'radio': return 'Choose one.'
      case 'multi_select': return 'Choose at least one.'
      case 'upload': case 'multi_upload': return 'Choose a file.'
      default: return 'Fill this in.'
    }
  }
  if (issue.type === 'string_too_long' && issue.ctx?.max_length != null) {
    return `Use ${issue.ctx.max_length} characters or fewer.`
  }
  if (field.field === 'number') {
    const { minimum, maximum } = field
    if (issue.type === 'greater_than_equal' || issue.type === 'less_than_equal') {
      if (minimum != null && maximum != null) return `Give a number from ${minimum} to ${maximum}.`
      if (minimum != null) return `Give ${minimum} or more.`
      if (maximum != null) return `Give ${maximum} or less.`
    }
    return 'Give a number.'
  }
  if (field.field === 'date_time') return 'Choose a date and time.'
  return issue.msg && !issue.type ? issue.msg : 'This value is not valid.'
}

function problems(
  error: unknown,
  shown: Field[],
  manifest = false,
): { fields: Record<string, string>; rest: string } {
  const hasSecret = shown.some((one) => one.field === 'secret')
  // A failure that never reached the server carries no server words, so there
  // is nothing in it to take away.
  if (!(error instanceof ApiError)) return { fields: {}, rest: message(error) }
  if (!Array.isArray(error.detail)) {
    const reason = typeof error.detail === 'string' ? error.detail : message(error)
    return { fields: {}, rest: hasSecret ? SECRET_FORM_MESSAGE : reason }
  }
  const fields: Record<string, string> = {}
  const loose: string[] = []
  let isFormRedacted = false
  let allMissing = true
  const refused = new Set<string>()
  for (const one of error.detail as ValidationIssue[]) {
    const loc = one.loc ?? []
    // The first part is where the request held the value, such as body, and a
    // field can have that name. A value inside the rows of a field names the
    // field, then the row when the field holds many rows, then the column.
    const at = loc.findIndex((part, index) => index > 0 && shown.some((each) => each.name === part))
    const owner = shown.find((each) => each.name === loc[at])
    const inside = owner ? loc.slice(at + 1) : []
    const row = typeof inside[0] === 'number' ? inside.shift() : null
    const column = owner?.field === 'rows' ? owner.fields.find((each) => each.name === inside[0]) : null
    const where = [typeof row === 'number' && `Row ${row + 1}`, column?.label].filter(Boolean).join(', ')
    const missing = one.type === 'missing' || one.type === 'string_too_short' || one.msg === 'Field required'
    const words = manifest && owner ? correction(column ?? owner, one, missing) : one.msg ?? 'is not valid'
    const said = (where && `${where}: `) + words
    if (owner) {
      refused.add(where || owner.label)
      allMissing &&= missing
      fields[owner.name] = owner.field === 'secret' ? SECRET_MESSAGE : said
      continue
    }
    const name = loc.at(-1)
    if (hasSecret) {
      // No field on screen owns this one. Whatever raised it saw the whole
      // body, so keep its words off the screen.
      isFormRedacted = true
      continue
    }
    loose.push(!manifest && typeof name === 'string' ? `${name}: ${said}` : said)
  }
  if (manifest && refused.size && !isFormRedacted && !loose.length) {
    const labels = new Intl.ListFormat('en-GB').format(refused)
    const count = refused.size === 1 ? '1 field needs' : `${refused.size} fields need`
    return { fields, rest: `${count} a ${allMissing ? 'value' : 'change'}: ${labels}` }
  }
  const rest = loose.join('; ')
  const fallback = isFormRedacted ? SECRET_FORM_MESSAGE : FIELD_MESSAGE
  return { fields, rest: rest || fallback }
}

function message(error: unknown): string {
  return error instanceof Error ? error.message : 'the operation failed'
}
