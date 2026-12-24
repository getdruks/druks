import type { Block, Field } from '../api/types'
import { inside } from './pages'

export function startingValue(field: Field): [string, unknown] {
  if (field.field === 'multi_upload') return [field.name, []]
  // An upload starts empty. No value the server sends could put a file back
  // into a file input, and the browser would refuse it if it tried.
  if (field.field === 'upload') return [field.name, null]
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
    // A door wants a required select's option id, not its empty declared value.
    if (field.isRequired) {
      const first = field.options[0]
      if (first) return [field.name, first.value]
    }
  }
  return [field.name, field.value]
}

export function formsNeedFreshValues(blocks: Block[]): boolean {
  return blocks.some((block) => {
    const children = block.block === 'cards' ? block.cards : inside(block)
    if (children) return formsNeedFreshValues(children)
    if (block.block !== 'form') return false
    if (block.layout === 'inplace') return true
    return block.fields.some((field) => {
      const [, value] = startingValue(field)
      // A form sends zero and false even when the person makes no change.
      if (Array.isArray(value)) return value.length > 0
      return value != null && value !== ''
    })
  })
}
