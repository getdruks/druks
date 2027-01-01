import type { Block, Fact, Field, InputOptions } from '../api/types'
import { pageNumber, zonedInput, zonedToUtc } from '../lib/format'
import { childBlocks } from './pages'

/** The entries of a form that take a value: each but the facts. */
export function listInputs(fields: (Field | Fact)[]): Field[] {
  return fields.filter((entry): entry is Field => 'field' in entry)
}

/** Whether the person types the value, so that it is complete only when the focus leaves. */
export function isTyped(field: Field): boolean {
  return ['text', 'text_area', 'number', 'secret'].includes(field.field)
}

export function startingValue(field: Field): [string, unknown] {
  if (field.field === 'multi_upload') return [field.name, field.value ?? []]
  if (field.field === 'upload') return [field.name, field.value ?? null]
  if (field.field === 'secret') return [field.name, '']
  // A field of one row holds that row, or null, as the operation takes it.
  if (field.field === 'rows') return [field.name, field.isMany ? field.value : (field.value[0] ?? null)]
  if (field.field === 'text_area' && field.isList) {
    const lines = field.value.split('\n').map((line) => line.trim())
    return [field.name, lines.filter(Boolean)]
  }
  if (field.field === 'select' || field.field === 'radio') {
    if (field.options.some((option) => option.value === field.value)) {
      return [field.name, field.value]
    }
    // The operation wants an option of a required select, not its empty declared value.
    if (field.isRequired) {
      const first = field.options[0]
      if (first) return [field.name, first.value]
    }
  }
  return [field.name, field.value]
}

export function listForms(blocks: Block[]): Extract<Block, { block: 'form' }>[] {
  return blocks.flatMap((block) => {
    if (block.block === 'form') return [block]
    const children = block.block === 'cards' ? block.cards : childBlocks(block)
    return children ? listForms(children) : []
  })
}

export function formsNeedFreshValues(blocks: Block[]): boolean {
  return listForms(blocks).some((block) => {
    if (block.layout === 'inplace') return true
    return listInputs(block.fields).some((field) => {
      const [, value] = startingValue(field)
      // A form sends zero and false even when the person makes no change.
      if (Array.isArray(value)) return value.length > 0
      return value != null && value !== ''
    })
  })
}

export function emptyValue(value: unknown): boolean {
  return Array.isArray(value) ? !value.some(item => !emptyValue(item)) :
    value == null || typeof value === 'string' && !value.trim()
}

export function listControl(field: Field, input: InputOptions) {
  if (field.field !== 'text_area' || !field.isList) return
  if (input.type === 'number' || input.type === 'time') return input.type
  const lines = field.value.split('\n').filter(Boolean)
  if ((!input.type || input.type === 'text' || input.type === 'slug') &&
    ((input.maxLength ?? Infinity) <= 40 || lines.length && lines.length <= 20 && lines.every(item => item.length <= 32))) return 'text'
  return
}

export function disconnected(field: Field, input: InputOptions) {
  return Boolean(input.service && 'options' in field && !field.options.length)
}

export function writtenDate(value: string, timezone: string) {
  return new Intl.DateTimeFormat('en-GB', {
    day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: timezone,
  }).format(new Date(value))
}

function readDate(value: string, timezone: string) {
  const match = /^(\d{1,2})[ /.-]([a-z]+|\d{1,2})[ /.-](\d{4}),? +(\d{1,2}):(\d{2})$/i.exec(value.trim())
  if (!match) return null
  const [, day, month, year, hour, minute] = match
  const number = Number(month) || 1 + ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'].indexOf(month!.slice(0, 3).toLowerCase())
  const wall = year + '-' + String(number).padStart(2, '0') + '-' + day!.padStart(2, '0') + 'T' + hour!.padStart(2, '0') + ':' + minute
  if (Number.isNaN(Date.parse(wall + 'Z'))) return null
  const utc = zonedToUtc(wall, timezone)
  return zonedInput(utc, timezone) === wall ? utc : null
}

type Values = Record<string, unknown>

/** Convert stored values and a previous start to the same editable representation. */
export function formValues(fields: Field[], inputs: Record<string, InputOptions>, zone: string, saved?: Values): Values {
  const values: Values = {}
  for (const field of fields) {
    const input = inputs[field.name] ?? {}
    const value = saved ? saved[field.name] : startingValue(field)[1]
    if (field.field === 'rows') {
      const rows = (field.isMany ? value ?? [] : value ? [value] : []) as Values[]
      const converted = rows.map(row => formValues(field.fields, input.columns ?? {}, zone, row))
      values[field.name] = field.isMany ? converted : converted[0] ?? null
    } else if (field.field === 'date_time') {
      values[field.name] = value ? writtenDate(String(value), zone) : ''
    } else if (field.field === 'text_area' && field.isList) {
      const lines = Array.isArray(value) ? value : String(value ?? '').split('\n').filter(Boolean)
      values[field.name] = lines.map(item => input.type === 'time' ? writtenDate(String(item), zone) :
        typeof item === 'boolean' ? item ? 'Yes' : 'No' : String(item))
    } else if (saved && field.field === 'multi_select') {
      values[field.name] = field.options.filter(option => Array.isArray(value) && value.includes(option.value)).map(one => one.value)
    } else if (saved && (field.field === 'select' || field.field === 'radio')) {
      values[field.name] = field.options.find(one => one.value === value)?.value ?? ''
    } else if (saved && (field.field === 'upload' || field.field === 'secret' || field.field === 'multi_upload')) {
      values[field.name] = field.field === 'multi_upload' ? [] : null
    } else values[field.name] = value
  }
  return values
}

function checkNumber(value: unknown, { minimum, maximum }: InputOptions | Extract<Field, { field: 'number' }>) {
  const n = Number(value)
  if (!Number.isFinite(n)) return 'Give a number.'
  if (minimum != null && n < minimum || maximum != null && n > maximum) {
    if (minimum != null && maximum != null) return 'Give a number from ' + minimum + ' to ' + maximum + '.'
    return minimum != null ? 'Give ' + minimum + ' or more.' : 'Give ' + maximum + ' or less.'
  }
  return
}

function needed(field: Field) {
  switch (field.field) {
    case 'date_time': return 'Choose a date and time.'
    case 'select': case 'radio': return 'Choose one.'
    case 'multi_select': case 'rows': return 'Choose at least one.'
    case 'upload': case 'multi_upload': return 'Choose a file.'
    default: return 'Fill this in.'
  }
}

/** Build the request without changing the draft. A row error points to the exact cell. */
export function prepareFields(fields: Field[], values: Values, inputs: Record<string, InputOptions>, zone: string) {
  const payload = { ...values }
  const errors: Record<string, string> = {}
  for (const field of fields) {
    const name = field.name
    if (!Object.hasOwn(values, name)) continue
    const input = inputs[name] ?? {}
    const value = values[name]
    if (emptyValue(value)) {
      if (field.isRequired) errors[name] = needed(field)
      if (field.field === 'date_time' || field.field === 'number') payload[name] = null
      if (Array.isArray(value)) payload[name] = []
      continue
    }
    if (field.field === 'rows') {
      if (field.maxRows != null && Array.isArray(value) && value.length > field.maxRows) errors[name] = 'Give at most ' + field.maxRows + '.'
      const rows = (field.isMany ? value : [value]) as Values[]
      const converted = rows.map((row, i) => {
        const cells = prepareFields(field.fields, row, input.columns ?? {}, zone)
        for (const [key, error] of Object.entries(cells.errors)) errors[name + '.' + i + '.' + key] = error
        return cells.payload
      })
      payload[name] = field.isMany ? converted : converted[0]
      continue
    }
    if (input.type === 'repository' && [value].flat().some(item => !/^[a-z0-9_-]+\/[a-z0-9._-]+$/i.test(String(item)))) {
      errors[name] = 'Give it as owner/name, such as acme/site.'
    }
    if (field.field === 'number') {
      const reason = checkNumber(value, field)
      if (reason) errors[name] = reason
      else payload[name] = Number(value)
    }
    if (field.field === 'date_time') {
      payload[name] = readDate(String(value), zone)
      if (!payload[name]) errors[name] = 'Choose a date and time. For example, 7 Jan 2027, 09:00.'
    }
    if (field.field === 'text_area' && field.isList) {
      const items = (value as string[]).map(item => item.trim()).filter(Boolean)
      payload[name] = items.map(item => {
        if (input.type === 'time') {
          const time = readDate(item, zone)
          if (!time) errors[name] = 'Choose a date and time.'
          return time
        }
        if (input.type === 'number') {
          const reason = checkNumber(item, input)
          if (reason) errors[name] = reason
        }
        if (input.type === 'boolean' && !/^(?:yes|no|true|false)$/i.test(item)) errors[name] = 'Give Yes or No on each line.'
        return item
      })
    }
    if (Array.isArray(value) && input.maxItems != null && value.length > input.maxItems)
      errors[name] = 'Give at most ' + input.maxItems + '.'
    if (input.maxLength && [value].flat().some(item => typeof item === 'string' && Array.from(item).length > input.maxLength!))
      errors[name] = 'Use ' + pageNumber(input.maxLength) + ' characters or fewer.'
    if (value instanceof File && value.size > 25 * 1024 * 1024) errors[name] = 'That file is larger than 25 MB. Choose a smaller one.'
  }
  return { payload, errors }
}
