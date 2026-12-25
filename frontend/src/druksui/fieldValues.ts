import type { Block, Fact, Field } from '../api/types'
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
