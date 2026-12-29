import { useId, useRef, useState, type ReactNode } from 'react'

import type { Cell, Fact, Field, FileSummary, Option, RowsField } from '../api/types'
import { Select } from '../components/Control'
import { Markdown } from '../components/Markdown'
import { secondsUntil, timeAway, zonedInput, zonedToUtc } from '../lib/format'
import { useFormatters, useTimezone } from '../lib/preferences'
import { Datum } from './DataBlocks'
import { isTyped } from './fieldValues'
import { FoldedText } from './FoldedText'
import { LinkControl } from './LinkControl'
import { MarkdownEditor } from './MarkdownEditor'
import { isOutbound } from './pages'
import { FileLink, Files, Image, Video } from './RunBlocks'

/** The fields of a form. An in-place form gives each long text and each upload a card
 * of its own, and the other entries one card that they share, with `title` on it. An
 * entry shows as text while nobody edits, and a fact shows as text in both states. */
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
  layout?: 'stack' | 'prose' | 'row' | 'inplace'
})) {
  // A page can hold two forms that both take a "body". The id that a label points
  // at thus belongs to this form, not to the field name alone.
  const form = useId()
  const { fields, layout, title } = props
  const isInPlace = layout === 'inplace'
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
    if (isFact || props.isReadOnly) {
      const value = isFact ? <Datum value={field.value} /> : <FieldValue field={field} />
      if (hasOwnCard) {
        if (hasValue(field)) {
          entries.push(
            <div key={index} className="dui-card">
              <div className="dui-card-title">{field.label}</div>
              {field.field === 'text_area' ? <FoldedText>{value}</FoldedText> : value}
            </div>,
          )
        }
      } else if (!props.isReadOnly) {
        entries.push(
          <div key={index} className="dui-field">
            <div className="dui-field-label">{field.label}</div>
            <div>{value}</div>
          </div>,
        )
      } else if (isFact || field.field !== 'secret') {
        entries.push(
          <div key={index} className="dui-fact">
            <dt className="dui-fact-label dim">{field.label}</dt>
            <dd className="dui-fact-value">{value}</dd>
          </div>,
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
    const name = (
      <>
        {field.label}
        {field.isRequired && <span className="dui-field-required"> *</span>}
      </>
    )
    entries.push(
      <div key={field.name} className={hasOwnCard ? 'dui-card' : 'dui-field'}>
        {hasOwnCard && (
          <div className="dui-card-title">
            <label htmlFor={id}>{name}</label>
            {field.field === 'text_area' && field.isMarkdown && <span>Markdown</span>}
          </div>
        )}
        {isGroup && (
          <div className="dui-field-label" id={`${id}-label`}>
            {name}
          </div>
        )}
        {!hasOwnCard && !isGroup && (
          <label className="dui-field-label" htmlFor={id}>
            {name}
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
          isInPlace={isInPlace}
        />
        {field.helpText && (
          <div className="dui-field-help dim" id={help}>
            {field.helpText}
          </div>
        )}
        {errors[field.name] && (
          <div className="dui-field-error" role="alert" id={error}>
            {errors[field.name]}
          </div>
        )}
      </div>,
    )
  }
  if (sharedEntries.length) {
    controls.splice(sharedIndex, 0,
      <div key={form} className="dui-card dui-form-shared">
        {title && <div className="dui-card-title">{title}</div>}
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

/** The value of a field as text, in the form that fits its kind. */
function FieldValue({ field, value: given }: { field: Field; value?: unknown }) {
  const { dayAndTime } = useFormatters()
  if (field.field === 'secret') return null
  const value = given === undefined ? field.value : given
  // Zero and false are values.
  if (value == null) return null
  switch (field.field) {
    case 'text': {
      const text = String(value)
      // A text that is one address of a site opens it, as in a cell of a list.
      if (isOutbound(text) && !/\s/.test(text) && URL.canParse(text)) {
        return <LinkControl link={{ block: 'link', url: text, label: text, arguments: {}, page: '', subject: null }} />
      }
      return text
    }
    case 'text_area': {
      if (field.isList) return String(value).split('\n').filter(Boolean).join(', ')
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
    case 'multi_select': {
      const labels = new Map(field.options.map((option) => [option.value, option.label]))
      return (value as string[]).map((saved) => labels.get(saved) ?? saved).join(', ')
    }
    case 'checkbox':
      return value ? 'Yes' : 'No'
    case 'number':
      return <Datum value={{ value: 'number', number: Number(value), unit: '', tone: 'neutral' }} />
    case 'date_time': {
      const when = String(value)
      const isWithinDay = Math.abs(secondsUntil(when)) < 24 * 60 * 60
      const description = isWithinDay ? timeAway(when) : ''
      return <Datum value={{ value: 'text', text: dayAndTime(when), description, link: null, image: null }} />
    }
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
                  <td key={column.name}><FieldValue field={column} value={row[column.name] ?? null} /></td>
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
  return <FileLink file={file} />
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
  isInPlace = false,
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
  isInPlace?: boolean
}) {
  const picker = useRef<HTMLInputElement>(null)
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
      if (field.isMarkdown && !isInPlace) {
        return (
          <MarkdownEditor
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
      return (
        <input
          {...shared}
          className="dui-input"
          type="number"
          min={field.minimum ?? undefined}
          max={field.maximum ?? undefined}
          step={field.step ?? undefined}
          value={String(value ?? '')}
          onChange={(event) =>
            onChange(field.name, event.target.value === '' ? null : Number(event.target.value))
          }
          onBlur={onBlur}
        />
      )
    case 'select': {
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
          {field.options.every((option) => option.value !== value) ? (
            <option value="">—</option>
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
      const held = value instanceof File ? null : (value as FileSummary | null)
      return (
        <>
          {held && (
            <div className="dui-upload-held">
              <FileLink file={held} />
              <button
                type="button"
                className="druks-action-link"
                aria-label={`Remove ${held.name}`}
                onClick={() => onChange(field.name, null)}
              >
                Remove
              </button>
            </div>
          )}
          <input
            {...shared}
            // A reset gives this input a new identity, so the browser drops the file
            // that it holds. A reset of the React state alone does not drop it.
            key={resets}
            className="dui-input dui-upload"
            type="file"
            // onChange sends the picked file itself. The form stores it and submits its
            // id, so this input never carries a value of its own to put back. An input
            // that the person empties shows the file that the field holds again.
            accept={field.accept || undefined}
            onChange={(event) => onChange(field.name, event.target.files?.[0] ?? field.value ?? null)}
          />
        </>
      )
    }
    case 'multi_upload': {
      const files = value as (File | FileSummary)[]
      return (
        <>
          <input
            {...shared}
            key={resets}
            className="dui-input dui-upload"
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

/** The checkboxes of a multi-select. A searchable one hides, in the browser, each
 * option whose label does not hold the search. A hidden option keeps its check,
 * and the form still sends it. */
function MultiSelect({
  field,
  id,
  chosen,
  onChange,
  group,
}: {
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
      className={field.isSearchable ? 'dui-choices dui-choices-list' : 'dui-choices'}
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
  if (!field.isSearchable) return choices
  return (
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
                  <td key={column.name}>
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
