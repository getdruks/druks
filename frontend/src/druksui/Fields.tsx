import { CircleAlert, File as FileIcon, Lock, Plug, X } from 'lucide-react'
import { useContext, useId, useRef, useState, type ReactNode } from 'react'

import type { Block, Cell, Fact, Field, FileSummary, FormOptions, InputOptions, Link, Option, RowsField } from '../api/types'
import { Select } from '../components/Control'
import { Markdown } from '../components/Markdown'
import { zonedInput, zonedToUtc } from '../lib/format'
import { useTimezone } from '../lib/preferences'
import { usePickedFile } from '../lib/usePickedFile'
import { Datum, ExactTime, FactEntry, FactRow, PlainText } from './DataBlocks'
import { disconnected, emptyValue, isTyped, listControl, startingValue } from './fieldValues'
import { FoldedText } from './FoldedText'
import { LinkControl } from './LinkControl'
import { MarkdownEditor } from './MarkdownEditor'
import { isOutbound, PagesContext } from './pages'
import { PreviewCard } from './PreviewTabs'
import { FileLink, Files, fileSize, Image, Video } from './RunBlocks'

type FieldLayout = Extract<Block, { block: 'form' }>['layout'] | 'add' | 'start'

/** An add form shows one card in field order. A row gives each long text and each
 * upload its own card. The other fields share a card. Facts always show as text. */
export function Fields(props: { fields: (Field | Fact)[]; title?: string } & ({
  layout: 'inplace'
  isReadOnly: true
} | {
  isReadOnly?: false
  values: Record<string, unknown>
  errors: Record<string, string>
  /** The key of each input that holds its own state, by the name of the field. */
  resets: Record<string, string>
  onChange: (name: string, value: unknown) => void
  onBlur?: () => void
  layout?: FieldLayout
})) {
  // A page can hold two forms that both take a "body". The id that a label points
  // at thus belongs to this form, not to the field name alone.
  const form = useId()
  const { fields, layout, title } = props
  const isInPlace = layout === 'inplace'
  const isAdd = props.layout === 'add'
  const { previews, manifest } = useContext(PagesContext)
  const controls: ReactNode[] = []
  const sharedEntries: ReactNode[] = []
  let sharedIndex = -1
  for (const [index, field] of fields.entries()) {
    const isFact = !('field' in field)
    const hasOwnCard = !isFact && isInPlace && (
      ['upload', 'multi_upload'].includes(field.field) || (field.field === 'text_area' && !field.isList)
    )
    const isShared = isInPlace && !hasOwnCard
    if (isShared && sharedIndex < 0) sharedIndex = controls.length
    const entries = isShared ? sharedEntries : controls
    if (isFact) {
      const fact = <FactRow key={index} fact={field} />
      entries.push(props.isReadOnly ? fact : <dl key={index} className="dui-fact-list">{fact}</dl>)
      continue
    }
    if (props.isReadOnly) {
      const value = <FieldValue field={field} />
      if (hasOwnCard) {
        if (hasValue(field)) {
          entries.push(
            <div key={index} className="dui-card">
              <h2 className="dui-card-title">{field.label}</h2>
              {field.field === 'text_area' ? <FoldedText>{value}</FoldedText> : value}
            </div>,
          )
        }
      } else if (field.field !== 'secret') {
        entries.push(
          <FactEntry key={index} label={field.label} text={fieldText(field)}>{value}</FactEntry>,
        )
      }
      continue
    }

    const { values, errors, resets, onChange, onBlur } = props
    const id = `${form}${field.name}`
    const help = field.helpText ? `${id}-help` : ''
    const error = errors[field.name] ? `${id}-error` : ''
    const describedBy = [help, error].filter(Boolean).join(' ') || undefined
    // Radio and multi-select are a group of inputs, not one input. The label then
    // names the group. It does not point at an id that no element has.
    const isGroup = ['radio', 'multi_select', 'rows'].includes(field.field)
    const isMarkdown = !manifest && field.field === 'text_area' && field.isMarkdown
    const isShort = isAdd && [
      'upload', 'select', 'radio', 'multi_select', 'date_time', 'number', 'checkbox',
    ].includes(field.field)
    const initial = startingValue(field)[1]
    const empty = initial == null || initial === '' || (Array.isArray(initial) && !initial.length)
    const name = (
      <>
        {field.label}
        {field.isRequired && (!manifest || (!isInPlace && empty)) &&
          <span className="dui-field-required">{manifest ? ' required' : ' *'}</span>}
      </>
    )
    entries.push(
      <div key={field.name} className={hasOwnCard ? 'dui-card' : 'dui-field'} data-short={isShort || undefined}>
        {hasOwnCard && (
          <h2 className="dui-card-title">
            <label htmlFor={id}>{name}</label>
            {isMarkdown && <span>Markdown</span>}
          </h2>
        )}
        {isGroup && (
          <div className="dui-field-label" id={`${id}-label`}>
            {name}
          </div>
        )}
        {!hasOwnCard && !isGroup && (
          <label className="dui-field-label" htmlFor={id}>
            {name}
            {isAdd && isMarkdown && <span className="dim"> · Markdown</span>}
          </label>
        )}
        <Input
          field={field}
          id={id}
          value={values[field.name]}
          onChange={onChange}
          onBlur={isTyped(field) ? onBlur : undefined}
          describedBy={describedBy}
          isInvalid={Boolean(errors[field.name])}
          resets={resets[field.name]}
          isTitle={layout === 'prose' && index === 0}
          layout={layout}
        />
        {field.helpText && (
          <div className="dui-field-help dim" id={help}>
            {field.helpText}
          </div>
        )}
        {errors[field.name] && (
          <div className="dui-field-error" role="alert" id={error}>
            <CircleAlert size={15} aria-hidden="true" />
            {errors[field.name]}
          </div>
        )}
      </div>,
    )
  }
  if (isAdd) {
    return (
      <>
        <section className="dui-card dui-form-add" aria-labelledby={title ? form : undefined}>
          {title && <h2 className="dui-card-title" id={form}>{title}</h2>}
          {controls}
        </section>
        {previews && <PreviewCard previews={previews} fields={fields} values={props.values} />}
      </>
    )
  }
  if (sharedEntries.length) {
    controls.splice(sharedIndex, 0,
      <div key={form} className="dui-card dui-form-shared">
        {title && <h2 className="dui-card-title">{title}</h2>}
        {props.isReadOnly ? <dl className="dui-fact-list">{sharedEntries}</dl> : sharedEntries}
      </div>,
    )
  }
  return <>{controls}</>
}

// Whether a long text or an upload has something to show while nobody edits.
function hasValue(field: Field) {
  if (field.field === 'text_area' || field.field === 'upload') return Boolean(field.value)
  return field.field === 'multi_upload' && Boolean(field.value?.length)
}

function fieldText(field: Field, value: unknown = 'value' in field ? field.value : null) {
  if (value == null) return ''
  if (field.field === 'select' || field.field === 'radio') {
    return field.options.find((option) => option.value === value)?.label ?? String(value)
  }
  if (field.field === 'multi_select') {
    const labels = new Map(field.options.map((option) => [option.value, option.label]))
    return (value as string[]).map((saved) => labels.get(saved) ?? saved).join(', ')
  }
  if (field.field === 'text_area' && field.isList) return String(value).split('\n').filter(Boolean).join(', ')
  return String(value)
}

/** The value of a field as text, in the form that fits its kind. */
function FieldValue({ field, value: given }: { field: Field; value?: unknown }) {
  const { manifest } = useContext(PagesContext)
  if (field.field === 'secret') return null
  const value = given === undefined ? field.value : given
  // Zero and false are values.
  if (manifest && (value == null || value === '' || Array.isArray(value) && !value.length)) {
    return <span className="dim">Not set</span>
  }
  if (value == null) return null
  switch (field.field) {
    case 'text': {
      const text = String(value)
      if (manifest) return <PlainText text={text} />
      // A text that is one address of a site opens it, as in a cell of a list.
      if (isOutbound(text) && !/\s/.test(text) && URL.canParse(text)) {
        return <LinkControl link={{ block: 'link', url: text, label: text, arguments: {}, page: '', subject: null }} />
      }
      return text
    }
    case 'text_area': {
      if (field.isList) return fieldText(field, value)
      if (field.isMarkdown) return <Markdown source={String(value)} className="dui-markdown" />
      return <div className="dui-text">{String(value)}</div>
    }
    case 'select':
    case 'radio': {
      const chosen = field.options.find((option) => option.value === value)
      // A row keeps a value after its option is deleted, such as an account that an install
      // no longer has.
      if (!chosen) return String(value)
      return <Datum value={{ value: 'text', text: chosen.label, description: '', link: chosen.link ?? null, image: null }} />
    }
    case 'multi_select':
      return fieldText(field, value)
    case 'checkbox':
      return value ? 'Yes' : 'No'
    case 'number':
      return <Datum value={{ value: 'number', number: Number(value), unit: '', tone: 'neutral' }} />
    case 'date_time':
      return <ExactTime when={String(value)} />
    case 'upload':
      return <HeldFile file={value as FileSummary} />
    case 'multi_upload':
      return <Files title="" files={value as FileSummary[]} />
    case 'rows': {
      const columns = field.fields.filter((column) => column.field !== 'secret')
      if (!columns.length || !field.value.length) return null
      return (
        <table className="dui-rows-table">
          <thead>
            <tr>{columns.map((column) => <th key={column.name} scope="col">{column.label}</th>)}</tr>
          </thead>
          <tbody>
            {field.value.map((row, index) => (
              <tr key={index}>
                {columns.map((column) => (
                  <td key={column.name} data-label={column.label}><FieldValue field={column} value={row[column.name] ?? null} /></td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )
    }
  }
}

// A picture and an MP4 video show in the page. Another file is a link that opens it.
function HeldFile({ file }: { file: FileSummary }) {
  if (file.contentType.startsWith('image/')) {
    return <Image url={file.url} alternativeText={file.name} caption="" />
  }
  if (file.contentType === 'video/mp4') return <Video url={file.url} title={file.name} />
  return (
    <div className="dui-file">
      <span className="dui-file-kind"><FileIcon size={16} aria-hidden="true" /></span>
      <FileLink file={file} />
    </div>
  )
}

function FileMedia({ file, video }: { file: File | FileSummary; video: boolean }) {
  const ref = useRef<HTMLImageElement & HTMLVideoElement>(null)
  usePickedFile(ref, 'src', file)
  const src = file instanceof File ? undefined : file.url
  // The hook takes the address away when a picked file goes, so a stored file starts a new element.
  const key = src ?? 'picked'
  return video ? <video key={key} ref={ref} controls src={src} aria-label={file.name} /> :
    <img key={key} ref={ref} src={src} alt={file.name} />
}

type GridProps = {
  fields: Field[]
  values: Record<string, unknown>
  errors: Record<string, string>
  resets: Record<string, string>
  onChange: (name: string, value: unknown) => void
  options: FormOptions
  openLink?: Link
  row?: boolean
}

export function Connect({ input, primary }: { input: InputOptions; primary?: boolean }) {
  if (!input.connect) return <span className="dim">Ask an admin to connect {input.service}.</span>
  return <a className={primary ? 'druks-button druks-button--primary' : 'druks-action-link'} href={input.connect}>
    <Plug size={16} aria-hidden />{input.install ? 'Open Connections' : 'Connect ' + input.service}
  </a>
}

export function FormFields(props: GridProps) {
  const { fields, options, values } = props
  const { snapshot, previews } = useContext(PagesContext)
  const { inputs, kind } = options
  const preview = (field: Field) => previews?.some(one => one.field === field.name)
  const text = (field: Field) => field.field === 'rows' || field.field === 'text_area' &&
    (!field.isList || ['text', 'slug'].includes(inputs[field.name]?.type ?? 'text')) ||
    field.field === 'text' && inputs[field.name]?.type !== 'repository'
  const folds = new Map<string, Field[]>()
  if (kind !== 'edit' && fields.length > 10 && !previews?.length) {
    for (const field of fields) {
      if (field.isRequired || !emptyValue(startingValue(field)[1]) || ('options' in field && !field.options.length)) continue
      const type = inputs[field.name]?.type
      const group = type === 'agent' ? 'Agents' : type === 'account' ? 'Accounts' :
        field.field === 'upload' ? 'Files' : text(field) || type === 'repository' || field.field === 'text_area' && type === 'number' ? 'Text and lists' : ''
      if (group) folds.set(group, [...folds.get(group) ?? [], field])
    }
  }
  const folded = [...folds.values()].filter(group => group.length > 1).flat()
  const weight = (group: Field[]) => group.reduce((sum, field) => sum + (field.field === 'rows' ||
    field.field === 'text_area' && field.isMarkdown || (inputs[field.name]?.maxLength ?? 0) > 200 ? 3 : 1), 0)
  const left = fields.filter(text)
  const right = fields.filter(field => !text(field))
  const a = weight(left)
  const b = weight(right)
  function group(title: string, items: Field[]) {
    return items.length > 0 && <section className="dui-form-group">
      <h2 className="dui-section-title">{title}</h2><FieldGrid {...props} fields={items} />
    </section>
  }
  if (previews?.length || (kind === 'edit' ? !snapshot?.editAside?.length : kind === 'add' && options.page) &&
    !folded.length && fields.length >= 7 && Math.min(a, b) >= .4 * Math.max(a, b)) {
    return <div className="dui-form-columns">
      <div>{group('Text', left)}</div>
      <div>
        {group('Details', right.filter(field => field.field !== 'upload' && !preview(field)))}
        {group('Files', right.filter(field => field.field === 'upload'))}
        {group('Where it goes', right.filter(preview))}
        {previews && <PreviewCard previews={previews} fields={fields} values={values} />}
      </div>
    </div>
  }
  const open = fields.filter(field => !folded.includes(field))
  const needed = open.filter(field => field.isRequired)
  const optional = open.filter(field => !field.isRequired)
  const line = (field: Field) => !field.isRequired && disconnected(field, inputs[field.name] ?? {})
  const grouped = kind !== 'edit' && fields.length >= 5 && needed.length > 0 && fields.length - needed.length >= 2
  const ordered = grouped ? [...needed, ...optional.filter(line), ...optional.filter(field => !line(field))] : open
  return <>
    <FieldGrid {...props} fields={ordered} divider={grouped ? needed.length : undefined} />
    {['Text and lists', 'Files', 'Agents', 'Accounts'].map(name => {
      const items = folds.get(name)
      return items && items.length > 1 && <FieldFold {...props} key={name} title={name} fields={items} />
    })}
  </>
}

function FieldFold({ title, ...props }: GridProps & { title: string }) {
  const { fields, values, errors } = props
  const hasValue = fields.some(field => !emptyValue(values[field.name]))
  const hasError = fields.some(field => Object.keys(errors).some(key => key === field.name || key.startsWith(field.name + '.')))
  const [isOpen, setIsOpen] = useState(hasValue || hasError)
  const [before, setBefore] = useState({ hasValue, hasError })
  // A new value or a new error opens it. Only the person closes it.
  if (before.hasValue !== hasValue || before.hasError !== hasError) {
    setBefore({ hasValue, hasError })
    if (hasValue || hasError) setIsOpen(true)
  }
  return <details className="dui-form-fold" open={isOpen} onToggle={event => setIsOpen(event.currentTarget.open)}>
    <summary><strong>{title}</strong><span className="dim">{fields.map(field => field.label).join(', ')}</span></summary>
    <FieldGrid {...props} />
  </details>
}

function segments(field: Field, input: InputOptions) {
  if (field.field === 'number') {
    const { minimum, maximum } = field
    if (minimum != null && maximum != null && Number.isInteger(minimum) && Number.isInteger(maximum) &&
      maximum - minimum <= 9 && (field.value == null || Number.isInteger(field.value))) {
      return Array.from({ length: maximum - minimum + 1 }, (_, index) => ({
        label: String(minimum + index), value: String(minimum + index),
      }))
    }
  }
  if (field.field === 'select' && input.type === 'choice' && field.options.length >= 2 &&
    field.options.length <= 4 && field.options.map(one => one.label).join('').length <= 24) return field.options
  return
}

function FieldGrid({ fields, values, options, errors, onChange, resets, divider, openLink, row }: GridProps & { divider?: number }) {
  const form = useId()
  const { previews } = useContext(PagesContext)
  const { inputs, kind } = options
  const rendered: ReactNode[] = []
  const plainCheck = (field?: Field) => field?.field === 'checkbox' && !field.helpText && !errors[field.name]
  for (let index = 0; index < fields.length; index++) {
    const field = fields[index]!
    const name = field.name
    const input = inputs[name] ?? {}
    const id = form + name
    const initial = startingValue(field)[1]
    const empty = emptyValue(initial)
    const required = kind !== 'edit' && field.isRequired && empty
    const value = values[name]
    const error = errors[name]
    const choices = segments(field, input)
    const list = listControl(field, input)
    const half = choices ? choices.length <= 6 : field.field === 'text' ?
      input.type === 'repository' || !((input.maxLength ?? 0) > 120 || required && field.helpText ||
        field.value.length > 40 || field.value.includes('\n')) :
      field.field === 'select' && field.options.every(one => one.label.length <= 40) ||
      field.field === 'number' || field.field === 'date_time'
    const missing = disconnected(field, input)
    const line = missing && !field.isRequired && !previews?.some(one => one.field === name)
    const noOptions = 'options' in field && !field.options.length
    const checks = field.field === 'multi_select' || field.field === 'rows'
    const isGroup = choices || list || checks || noOptions
    const label = <>{field.label}{required && <span className="dui-field-required"> required</span>}</>
    let hint = field.helpText
    if (choices && field.field === 'number' || missing) hint = ''
    if (field.field === 'text_area' && field.isList && !list) {
      hint = [hint, 'One on each line.'].filter(Boolean).join(' ')
    }
    const help = hint && <p className="dui-field-help dim" id={id + '-help'}>{hint}</p>
    const describedBy = [hint && id + '-help', error && id + '-error'].filter(Boolean).join(' ') || undefined
    if (index === divider) rendered.push(<h3 key="optional-divider" className="dui-form-divider">Optional</h3>)
    if (field.field === 'checkbox') {
      const group = [field]
      while (plainCheck(field) && plainCheck(fields[index + 1])) group.push(fields[++index] as typeof field)
      rendered.push(<div className="dui-field" key={name}>
        <div className="dui-choices">{group.map(one => (
          <label key={one.name} className="dui-choice">
            <input type="checkbox" checked={Boolean(values[one.name])} aria-describedby={describedBy}
              onChange={event => onChange(one.name, event.target.checked)} />{one.label}
          </label>
        ))}</div>{help}{error && <p className="dui-field-error" id={id + '-error'}>{error}</p>}
      </div>)
      continue
    }
    rendered.push(<div key={name} className={'dui-field' + (line ? ' dui-field-line' : '')}
      data-half={half && !line && !noOptions || undefined} data-required={required || undefined} data-error={!!error || undefined}>
      {isGroup ? <div className="dui-field-label" id={id + '-label'}>{label}</div> :
        <label className="dui-field-label" htmlFor={id}>{label}</label>}
      {checks && help}
      {line ? <><span className="dim">Not connected</span><Connect input={input} /></> :
        missing ? <div className="dui-input dui-unavailable">Not connected <Lock size={16} aria-hidden /></div> :
        noOptions ? <div className="dui-upload-row">
          <span className="dim">{input.empty ?? (input.type === 'agent' ? 'No agents yet.' : 'No options yet.')}</span>
          {input.add && <LinkControl link={input.add} />}
        </div> : choices ? <div className="dui-segments" role="radiogroup" aria-labelledby={id + '-label'}
          aria-describedby={describedBy} aria-required={field.isRequired} aria-invalid={Boolean(error)}>
          {choices.map(option => <label key={option.value}>
            <input type="radio" name={id} checked={String(value ?? '') === option.value}
              onChange={() => onChange(name, field.field === 'number' ? Number(option.value) : option.value)} />
            <span>{option.label}</span>
          </label>)}
          {!field.isRequired && !emptyValue(value) && <button className="druks-action-link" type="button" aria-label={'Clear ' + field.label}
            onClick={() => onChange(name, field.field === 'number' ? null : '')}><X size={15} aria-hidden /></button>}
        </div> : list ? <ValueList key={resets[name]} field={field} type={list} items={value as string[]}
          error={error} max={input.maxItems} describedBy={describedBy} onChange={next => onChange(name, next)} /> :
          <Input field={field} id={id} value={value} onChange={onChange} isTitle={false} describedBy={describedBy}
            isInvalid={Boolean(error)} resets={resets[name]} layout={kind === 'edit' ? 'inplace' : kind === 'add' ? 'add' : 'start'}
            input={input} errors={errors} />}
      {!checks && help}
      {error && <p className="dui-field-error" id={id + '-error'}>
        <CircleAlert size={15} aria-hidden /><span>{error}{openLink && <> <LinkControl link={openLink} /></>}</span>
      </p>}
    </div>)
  }
  return <div className={row ? 'dui-fields dui-row-fields' : 'dui-fields'}>{rendered}</div>
}

function Input({
  field,
  id,
  value,
  onChange,
  onBlur,
  describedBy,
  isInvalid,
  resets,
  isTitle,
  layout,
  input,
  errors,
}: {
  field: Field
  id: string
  value: unknown
  onChange: (name: string, value: unknown) => void
  onBlur?: () => void
  describedBy?: string
  isInvalid: boolean
  resets?: string
  isTitle: boolean
  layout?: FieldLayout
  input?: InputOptions
  errors?: Record<string, string>
}) {
  const picker = useRef<HTMLInputElement>(null)
  const [over, setOver] = useState(false)
  const timeZone = useTimezone()
  const shared = {
    id,
    // The name has the scope of the id. Two radio groups with one name become one
    // group, and a choice in the second form then clears the first. The form keys the
    // payload that it submits by the field's own name, not by this one.
    name: id,
    autoComplete: 'off',
    required: field.isRequired,
    'aria-describedby': describedBy,
    'aria-invalid': isInvalid || undefined,
  }
  // The label and the description belong to the group as a whole. Invalidity
  // belongs to an input, not to the box around several inputs.
  const group = { 'aria-labelledby': `${id}-label`, 'aria-describedby': describedBy }
  switch (field.field) {
    case 'text':
      if (input && input.type !== 'repository') {
        return <textarea {...shared} className="dui-input" rows={(input.maxLength ?? 0) > 200 ? 3 : 1}
          value={String(value ?? '')} onChange={event => onChange(field.name, event.target.value)}
          onKeyDown={event => {
            if (event.key === 'Enter' && !event.nativeEvent.isComposing && event.currentTarget.rows === 1 &&
              !event.shiftKey && !event.currentTarget.value.includes('\n')) {
              event.preventDefault()
              event.currentTarget.form?.requestSubmit()
            }
          }} />
      }
      if (isTitle) {
        // An input cannot wrap. It cuts off a long title. Enter in this text area asks
        // the form to submit and adds no line, as Enter in an input does.
        return (
          <textarea
            {...shared}
            className="dui-input dui-input-title"
            rows={1}
            placeholder={field.placeholder}
            value={String(value ?? '')}
            onChange={(event) => onChange(field.name, event.target.value.replace(/\n+/g, ' '))}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                event.preventDefault()
                event.currentTarget.form!.requestSubmit()
              }
            }}
            onBlur={onBlur}
          />
        )
      }
      return (
        <input
          {...shared}
          className="dui-input"
          type="text"
          placeholder={field.placeholder}
          value={String(value ?? '')}
          onChange={(event) => onChange(field.name, event.target.value)}
          onBlur={onBlur}
        />
      )
    case 'text_area': {
      if (field.isMarkdown && (input || layout !== 'inplace' && layout !== 'add')) {
        return (
          <MarkdownEditor
            toolbar={Boolean(input)}
            key={resets}
            field={field}
            id={id}
            value={String(value ?? '')}
            onChange={onChange}
            onBlur={onBlur}
            describedBy={describedBy}
            isInvalid={isInvalid}
          />
        )
      }
      if (field.isList) {
        return (
          <ListArea
            key={resets}
            field={field}
            shared={shared}
            value={value as string[]}
            onChange={onChange}
            onBlur={onBlur}
          />
        )
      }
      let rows = field.rows
      if (field.isMarkdown) {
        const lines = field.value.split('\n').length
        rows = Math.max(rows, 6, Math.min(15, lines + 4))
      }
      return (
        <textarea
          {...shared}
          className="dui-input"
          rows={rows}
          placeholder={field.placeholder}
          value={String(value ?? '')}
          onChange={(event) => onChange(field.name, event.target.value)}
          onBlur={onBlur}
        />
      )
    }
    case 'date_time':
      if (input) {
        return <input {...shared} className="dui-input" type="datetime-local" value={String(value ?? '')}
          onChange={event => onChange(field.name, event.target.value)} />
      }
      return (
        <input
          {...shared}
          className="dui-input"
          type="datetime-local"
          value={value ? zonedInput(String(value), timeZone) : ''}
          onChange={(event) =>
            onChange(field.name, event.target.value ? zonedToUtc(event.target.value, timeZone) : null)
          }
        />
      )
    case 'number':
      if (input) return <input {...shared} className="dui-input dui-number" inputMode="decimal" value={String(value ?? '')}
        onChange={event => {
          const text = event.target.value
          onChange(field.name, text === '' ? null : String(Number(text)) === text ? Number(text) : text)
        }} />
      return (
        <input
          {...shared}
          className="dui-input"
          type="number"
          min={field.minimum ?? undefined}
          max={field.maximum ?? undefined}
          step={field.step ?? 'any'}
          value={String(value ?? '')}
          onChange={(event) =>
            onChange(field.name, event.target.value === '' ? null : Number(event.target.value))
          }
          onBlur={onBlur}
        />
      )
    case 'select': {
      if (input && field.options.length > 10 && !field.options.some(option => option.group))
        return <SearchSelect field={field} id={id} value={String(value ?? '')} onChange={onChange} describedBy={describedBy} isInvalid={isInvalid} />
      // Options that share a group, one after another, go in one <optgroup>.
      const groups: { group: string; options: Option[] }[] = []
      for (const option of field.options) {
        const group = option.group ?? ''
        const last = groups.at(-1)
        if (last && last.group === group) last.options.push(option)
        else groups.push({ group, options: [option] })
      }
      return (
        <Select
          {...shared}
          value={String(value ?? '')}
          onChange={(event) => onChange(field.name, event.target.value)}
        >
          {input && !field.isRequired && !field.options.some(one => one.value === '') || field.options.every((option) => option.value !== value) ? (
            <option value="">{value && !field.isRequired ? 'None' : 'Choose one'}</option>
          ) : null}
          {groups.map((entry) =>
            entry.group ? (
              <optgroup key={entry.group} label={entry.group}>
                {entry.options.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </optgroup>
            ) : (
              entry.options.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))
            ),
          )}
        </Select>
      )
    }
    case 'multi_select':
      return (
        <MultiSelect
          key={resets}
          field={field}
          id={id}
          chosen={Array.isArray(value) ? (value as string[]) : []}
          chips={field.options.length > 12 && !field.isSearchable}
          onChange={onChange}
          group={group}
        />
      )
    case 'radio':
      return (
        <div className="dui-choices" role="radiogroup" {...group}>
          {field.options.map((option) => (
            <label key={option.value} className="dui-choice">
              <input
                type="radio"
                name={id}
                value={option.value}
                checked={value === option.value}
                onChange={() => onChange(field.name, option.value)}
              />
              {option.label}
            </label>
          ))}
        </div>
      )
    case 'checkbox':
      return (
        <input
          {...shared}
          className="dui-checkbox"
          type="checkbox"
          checked={Boolean(value)}
          onChange={(event) => onChange(field.name, event.target.checked)}
        />
      )
    case 'secret':
      return (
        <input
          {...shared}
          className="dui-input"
          // The same attributes that the settings page gives its bearer token
          // input. The two inputs must stay alike.
          type="password"
          autoComplete="new-password"
          data-1p-ignore=""
          data-lpignore="true"
          value={String(value ?? '')}
          onChange={(event) => onChange(field.name, event.target.value)}
          onBlur={onBlur}
        />
      )
    case 'upload': {
      const file = value as File | FileSummary | null
      const isPicked = file instanceof File
      const type = isPicked ? file.type : file?.contentType
      const media = type?.startsWith('image/') || type === 'video/mp4'
      return (
        <div
          className="dui-upload-row" data-over={over || undefined}
          onDragOver={(event) => { event.preventDefault(); setOver(true) }}
          onDragLeave={() => setOver(false)}
          onDrop={(event) => {
            event.preventDefault()
            setOver(false)
            const droppedFile = event.dataTransfer.files[0]
            if (droppedFile) {
              picker.current!.value = ''
              onChange(field.name, droppedFile)
            }
          }}
        >
          {file ? (
            <>
              {media ? <FileMedia file={file} video={type === 'video/mp4'} /> : <FileIcon size={20} aria-hidden />}
              <div className="dui-upload-details">
                {isPicked ? file.name : <FileLink file={file} />}
                <span className="dim">{fileSize(file.size)}</span>
              </div>
            </>
          ) : <span className="dim">{input?.gone ? 'The file is gone.' : 'No file'}</span>}
          <label className={file ? 'druks-action-link' : 'druks-button druks-button--compact'}>
            <input
              {...shared}
              key={resets}
              ref={picker}
              className="mcp-sr-only"
              type="file"
              accept={field.accept || undefined}
              required={field.isRequired && !file}
              aria-required={field.isRequired}
              onChange={(event) => onChange(field.name, event.target.files?.[0] ?? null)}
            />
            {file ? 'Replace' : 'Choose a file'}
          </label>
          {file && (
            <button
              type="button"
              className="druks-action-link"
              aria-label={`Remove ${file.name}`}
              onClick={() => {
                picker.current!.value = ''
                onChange(field.name, null)
                picker.current!.focus()
              }}
            >
              Remove
            </button>
          )}
        </div>
      )
    }
    case 'multi_upload': {
      const files = value as (File | FileSummary)[]
      return (
        <>
          <input
            {...shared}
            key={resets}
            className="mcp-sr-only"
            type="file"
            multiple
            ref={picker}
            accept={field.accept || undefined}
            required={field.isRequired && files.length === 0}
            aria-required={field.isRequired}
            onChange={(event) => {
              const chosen = Array.from(event.target.files!)
              // A selection replaces the files that the person picked before. The files
              // that the field holds stay.
              const held = files.filter((file) => !(file instanceof File))
              if (chosen.length) onChange(field.name, [...held, ...chosen])
            }}
          />
          <button type="button" className="druks-button druks-button--compact" onClick={() => picker.current?.click()}>Choose files</button>
          {files.length > 0 && (
            <ul className="dui-upload-files" aria-label={`${field.label} selected files`}>
              {files.map((file, index) => (
                <li key={index}>
                  <span>{file.name}</span>
                  <button
                    type="button"
                    className="druks-button druks-button--compact"
                    aria-label={`Remove ${file.name}`}
                    onClick={() => {
                      const remaining = files.filter((_, one) => one !== index)
                      // The native list of files then matches the list on the page.
                      const selection = new DataTransfer()
                      for (const file of remaining) {
                        if (file instanceof File) selection.items.add(file)
                      }
                      picker.current!.files = selection.files
                      onChange(field.name, remaining)
                      picker.current!.focus()
                    }}
                  >
                    Remove
                  </button>
                </li>
              ))}
            </ul>
          )}
        </>
      )
    }
    case 'rows':
      if (input) return <RowInputs field={field} value={value} input={input} errors={errors ?? {}}
        editing={layout === 'inplace'} group={group} onChange={onChange} key={resets} />
      return (
        <Rows field={field} id={id} value={value} onChange={onChange} group={group} resets={resets} />
      )
    default:
      return (
        <div className="dui-unknown mono" role="alert">
          this dashboard cannot render a {(field as { field: string }).field} field
        </div>
      )
  }
}

function SearchSelect({ field, id, value, onChange, describedBy, isInvalid }: {
  field: Extract<Field, { field: 'select' }>; id: string; value: string; describedBy?: string; isInvalid: boolean
  onChange: (name: string, value: unknown) => void
}) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const button = useRef<HTMLButtonElement>(null)
  const chosen = field.options.find(one => one.value === value)?.label || 'Choose one'
  const shown = field.options.filter(option => option.label.toLowerCase().includes(query.trim().toLowerCase()))
  function close() {
    setOpen(false)
    setQuery('')
    button.current?.focus()
  }
  return <div className="dui-choices-search">
    <button className="druks-button" type="button" ref={button} id={id} aria-expanded={open} aria-describedby={describedBy}
      aria-label={field.label + ': ' + chosen} aria-invalid={isInvalid} onClick={() => open ? close() : setOpen(true)}>{chosen}</button>
    {open && <>
      <input type="search" autoFocus aria-label={'Search ' + field.label} className="dui-input" value={query}
        onChange={event => setQuery(event.target.value)} onKeyDown={event => {
          if (event.key === 'Enter') event.preventDefault()
          if (event.key === 'Escape') { event.preventDefault(); close() }
        }} />
      <div className="dui-choices dui-choices-list">
        {value && !field.isRequired && <button className="druks-action-link" type="button"
          onClick={() => { onChange(field.name, ''); close() }}>None</button>}
        {shown.map(option => <button key={option.value} type="button" className="druks-action-link" aria-pressed={option.value === value}
          onClick={() => { onChange(field.name, option.value); close() }}>{option.label}</button>)}
        {!shown.length && <span className="dui-choices-none">No match.</span>}
      </div>
    </>}
  </div>
}

/** The checkboxes of a multi-select. A searchable one hides, in the browser, each
 * option whose label does not hold the search. A hidden option keeps its check,
 * and the form still sends it. */
function MultiSelect({
  field,
  id,
  chosen,
  chips,
  onChange,
  group,
}: {
  chips?: boolean
  field: Extract<Field, { field: 'multi_select' }>
  id: string
  chosen: string[]
  onChange: (name: string, value: unknown) => void
  group: Record<string, string | undefined>
}) {
  const [search, setSearch] = useState('')
  const needle = search.trim().toLowerCase()
  const shown = field.options.filter((option) => option.label.toLowerCase().includes(needle))
  const choices = (
    <div
      className={chips || field.isSearchable ? 'dui-choices dui-choices-list' : 'dui-choices'}
      role="group"
      {...group}
    >
      {shown.map((option) => (
        <label key={option.value} className="dui-choice">
          <input
            type="checkbox"
            name={id}
            value={option.value}
            checked={chosen.includes(option.value)}
            onChange={(event) => {
              // In the order of the options, so that a check taken back leaves the value as it was.
              const isChosen = (value: string) =>
                value === option.value ? event.target.checked : chosen.includes(value)
              onChange(field.name, field.options.map((one) => one.value).filter(isChosen))
            }}
          />
          {option.label}
        </label>
      ))}
      {needle && shown.length === 0 ? <span className="dui-choices-none">No match.</span> : null}
    </div>
  )
  if (!chips && !field.isSearchable) return choices
  const picker = (
    <div className="dui-choices-search">
      <input
        className="dui-input"
        type="search"
        aria-label={`Search ${field.label}`}
        placeholder="Search"
        autoComplete="off"
        value={search}
        // Enter in the search narrows the list. It must not submit the form.
        onKeyDown={(event) => {
          if (event.key === 'Enter') event.preventDefault()
        }}
        onChange={(event) => setSearch(event.target.value)}
      />
      {choices}
    </div>
  )
  if (!chips) return picker
  return <div className="dui-chips-input">
    {chosen.map(value => {
      const label = field.options.find(one => one.value === value)?.label ?? 'Account removed'
      return <span key={value} className="dui-chip">{label}
        <button type="button" aria-label={'Remove ' + label} onClick={() => onChange(field.name, chosen.filter(one => one !== value))}><X size={14} aria-hidden /></button>
      </span>
    })}
    <details><summary className="druks-action-link">Choose from {field.options.length}</summary>{picker}</details>
  </div>
}

/** A text area with one value on each line. It keeps the text that the operator types,
 * blank lines too, and gives the form the lines as a list, trimmed, with no blank one. */
function ListArea({
  field,
  shared,
  value,
  onChange,
  onBlur,
}: {
  field: Extract<Field, { field: 'text_area' }>
  shared: Record<string, unknown>
  value: string[]
  onChange: (name: string, value: unknown) => void
  onBlur?: () => void
}) {
  const [text, setText] = useState(value.join('\n'))
  return (
    <textarea
      {...shared}
      className="dui-input"
      rows={field.rows}
      placeholder={field.placeholder}
      value={text}
      onChange={(event) => {
        setText(event.target.value)
        const lines = event.target.value.split('\n').map((line) => line.trim())
        onChange(field.name, lines.filter(Boolean))
      }}
      onBlur={onBlur}
    />
  )
}

/** A table of rows that the operator fills, one column for each field of ``field``.
 * The form holds the list of rows, or with ``isMany`` false the one row or null, as the
 * operation takes it. An empty cell is null. */
function Rows({
  field,
  id,
  value,
  onChange,
  group,
  resets,
}: {
  field: RowsField
  id: string
  value: unknown
  onChange: (name: string, value: unknown) => void
  group: Record<string, string | undefined>
  resets?: string
}) {
  const rows = (field.isMany ? value : value ? [value] : []) as Record<string, unknown>[]
  const send = (next: Record<string, unknown>[]) =>
    onChange(field.name, field.isMany ? next : (next[0] ?? null))
  const maxRows = field.isMany ? field.maxRows : 1
  const isFull = maxRows !== null && rows.length >= maxRows
  return (
    <div className="dui-rows" role="group" {...group}>
      {rows.length > 0 && (
        <table className="dui-rows-table">
          <thead>
            <tr>
              {field.fields.map((column) => (
                <th key={column.name} scope="col">
                  {column.label}
                  {column.isRequired && <span className="dui-field-required"> *</span>}
                </th>
              ))}
              <th scope="col">
                <span className="mcp-sr-only">Remove</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={index}>
                {field.fields.map((column) => (
                  <td key={column.name} data-label={column.label + (column.isRequired ? ' *' : '')}>
                    <label className="mcp-sr-only" htmlFor={`${id}-${index}-${column.name}`}>
                      {`${column.label}, row ${index + 1}`}
                    </label>
                    <Input
                      field={column}
                      id={`${id}-${index}-${column.name}`}
                      value={row[column.name]}
                      onChange={(name, cell) =>
                        send(
                          rows.map((one, at) =>
                            at === index ? { ...one, [name]: cell === '' ? null : cell } : one,
                          ),
                        )
                      }
                      isInvalid={false}
                      resets={resets}
                      isTitle={false}
                    />
                  </td>
                ))}
                <td>
                  <button
                    type="button"
                    className="druks-button druks-button--compact"
                    aria-label={`Remove row ${index + 1}`}
                    onClick={() => send(rows.filter((_, at) => at !== index))}
                  >
                    Remove
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {!isFull && (
        <button
          type="button"
          className="druks-button druks-button--compact"
          onClick={() => send([...rows, Object.fromEntries(field.fields.map((column) => [column.name, emptyCell(column)]))])}
        >
          Add row
        </button>
      )}
    </div>
  )
}

/** The value of a cell of a new row: no value, or what the field sends for none. */
function emptyCell(column: Cell): unknown {
  if (column.field === 'checkbox') return false
  if (column.field === 'multi_select' || column.field === 'multi_upload') return []
  if (column.field === 'text_area' && column.isList) return []
  return null
}

function ValueList({ field, type, items, error, describedBy, max, onChange }: {
  field: Field; type: string; items: string[]; max?: number; describedBy?: string; error?: string; onChange: (items: string[]) => void
}) {
  const dates = type === 'time'
  const [editing, setEditing] = useState(-1)
  const add = useRef<HTMLButtonElement>(null)
  return <div role="group" aria-label={field.label} aria-describedby={describedBy}>
    <div className={dates ? 'dui-dates' : 'dui-chips-input'}>
      {items.map((item, index) => {
        const input = dates || editing === index
        return <span key={index} className={input ? 'dui-item-input' : 'dui-chip'}>
          {input ? <input className="dui-input" type={dates ? 'datetime-local' : 'text'} autoFocus={index === editing}
            inputMode={type === 'number' ? 'decimal' : undefined}
            value={item} aria-label={field.label + ' ' + (index + 1)} aria-invalid={Boolean(error)}
            onChange={event => {
              const next = [...items]
              next[index] = event.target.value
              onChange(next)
            }} onBlur={() => { if (!dates && item.trim()) setEditing(-1) }}
            onKeyDown={event => {
              if (event.key !== 'Enter') return
              event.preventDefault()
              event.currentTarget.blur()
              add.current?.focus()
            }} /> :
            <button type="button" onClick={() => setEditing(index)}>{item}</button>}
          <button type="button" aria-label={'Remove ' + (item || field.label + ' ' + (index + 1))} onClick={() => {
            setEditing(-1)
            onChange(items.filter((_, at) => at !== index))
            add.current?.focus()
          }}><X size={15} aria-hidden /></button>
        </span>
      })}
      {(max == null || items.length < max) && <button type="button" ref={add} className="druks-action-link" onClick={() => {
        const entered = items.filter(item => item.trim())
        setEditing(entered.length)
        onChange([...entered, ''])
      }}>+ {dates ? items.length ? 'Add another' : 'Add one' : 'Add'}</button>}
    </div>
  </div>
}

function RowInputs({ field, value, input, errors, editing, onChange, group }: {
  field: RowsField; value: unknown; input: InputOptions; errors: Record<string, string>; editing: boolean
  onChange: (name: string, value: unknown) => void; group: Record<string, string | undefined>
}) {
  const rows = (field.isMany ? value : value ? [value] : []) as Record<string, unknown>[]
  const send = (next: typeof rows) => onChange(field.name, field.isMany ? next : (next[0] ?? null))
  const max = field.isMany ? field.maxRows : 1
  const [keys, setKeys] = useState(() => rows.map((_, i) => i))
  return <div className="dui-rows" role="group" {...group}>
    {rows.map((row, i) => {
      const prefix = field.name + '.' + i + '.'
      const problems = Object.fromEntries(Object.entries(errors).filter(([name]) => name.startsWith(prefix))
        .map(([name, error]) => [name.slice(prefix.length), error]))
      const title = (input.rowLabel || 'Entry') + ' ' + (i + 1)
      return <div key={keys[i]} className="dui-row-input">
        <header><h3>{title}</h3>
          <button type="button" className="druks-action-link" aria-label={'Remove ' + title} onClick={() => {
            setKeys(keys.filter((_, at) => at !== i))
            send(rows.filter((_, at) => at !== i))
          }}>Remove</button>
        </header>
        <FieldGrid row fields={field.fields} values={row} options={{ kind: editing ? 'edit' : 'add', inputs: input.columns ?? {} }}
          errors={problems} resets={{}} onChange={(name, cell) => send(rows.map((one, at) =>
            at === i ? { ...one, [name]: cell === '' ? null : cell } : one))} />
      </div>
    })}
    {(max == null || rows.length < max) && <button type="button" className="druks-action-link" onClick={() => {
      setKeys([...keys, (keys.at(-1) ?? -1) + 1])
      send([...rows, Object.fromEntries(field.fields.map(column => [column.name, emptyCell(column)]))])
    }}>+ {rows.length ? 'Add another' : 'Add one'}</button>}
  </div>
}
