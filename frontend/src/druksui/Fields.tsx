import { useId, useRef, useState } from 'react'

import type { Cell, Field, Option, RowsField } from '../api/types'
import { MarkdownEditor } from './MarkdownEditor'
import { Select } from '../components/Control'
import { zonedInput, zonedToUtc } from '../lib/format'
import { useTimezone } from '../lib/preferences'

/** Every input in a form, with the value that the operator gave it so far, and what
 * the server said about it. */
export function Fields({
  fields,
  values,
  errors,
  resets,
  onChange,
  onBlur,
  layout,
}: {
  fields: Field[]
  values: Record<string, unknown>
  errors: Record<string, string>
  resets: number
  onChange: (name: string, value: unknown) => void
  onBlur?: () => void
  layout?: 'stack' | 'prose' | 'row' | 'inplace'
}) {
  // A page can hold two forms that both take a "body". The id that a label points
  // at thus belongs to this form, not to the field name alone.
  const form = useId()
  const isInPlace = layout === 'inplace'
  const controls = []
  const shortFields = []
  let shortFieldsIndex = 0
  for (const [index, field] of fields.entries()) {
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
    const hasOwnCard = isInPlace && ['text_area', 'upload', 'multi_upload'].includes(field.field)
    const control = (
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
          onBlur={
            ['text', 'text_area', 'number', 'secret'].includes(field.field) ? onBlur : undefined
          }
          describedBy={describedBy}
          isInvalid={Boolean(errors[field.name])}
          resets={resets}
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
      </div>
    )
    if (isInPlace && !hasOwnCard) {
      if (!shortFields.length) shortFieldsIndex = controls.length
      shortFields.push(control)
    } else {
      controls.push(control)
    }
  }
  if (shortFields.length) {
    controls.splice(shortFieldsIndex, 0, <div key={form} className="dui-card">{shortFields}</div>)
  }
  return <>{controls}</>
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
  resets: number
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
          value={value === null || value === undefined ? '' : String(value)}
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
    case 'upload':
      return (
        <input
          {...shared}
          // A reset gives this input a new identity, so the browser drops the file
          // that it holds. A reset of the React state alone does not drop it.
          key={resets}
          className="dui-input dui-upload"
          type="file"
          // onChange sends the picked file itself. The form stores it and submits its
          // id, so this input never carries a value of its own to put back.
          accept={field.accept || undefined}
          onChange={(event) => onChange(field.name, event.target.files?.[0] ?? null)}
        />
      )
    case 'multi_upload': {
      const files = value as File[]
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
              if (chosen.length) onChange(field.name, chosen)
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
                      for (const file of remaining) selection.items.add(file)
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
  const shown = needle
    ? field.options.filter((option) => option.label.toLowerCase().includes(needle))
    : field.options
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
            onChange={(event) =>
              onChange(
                field.name,
                event.target.checked
                  ? [...chosen, option.value]
                  : chosen.filter((one) => one !== option.value),
              )
            }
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
  resets: number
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
