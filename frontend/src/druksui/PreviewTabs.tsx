import { useId, type ReactNode } from 'react'

import type { AccountPreview, Fact, Field, FormPreview } from '../api/types'
import { PREVIEWS } from './previews'

/** Accounts that publish the same post on one network share its drawing. */
export function PostFigure({ accounts, values, markdown, children }: {
  accounts: AccountPreview[]; values: Record<string, unknown>; markdown: boolean; children?: ReactNode
}) {
  const post = accounts[0]!
  const text = post.fields.text
  const shown = markdown && text ? {
    ...values,
    [text]: String(values[text] ?? '').replace(/^#{1,6} /gm, '').replace(/^[-*] /gm, '• ')
      .replace(/(\*\*|__|`|\*)(.+?)\1/g, '$2').replace(/\[([^\]]+)\]\(([^)]+)\)/g, '$1 ($2)'),
  } : values
  return <figure>
    {accounts.length > 1 && <figcaption>{PREVIEWS[post.service]!.label}
      {accounts.map(({ account }, i) => <span className="dui-chip" key={i}>{account}</span>)}
    </figcaption>}
    <AccountDrawing grouped={accounts.length > 1} preview={post} values={shown} />
    {children}
  </figure>
}

/** ``preview`` as its service draws it, from ``values``, the values by the name of their field. */
function AccountDrawing({ preview, values, grouped }: { grouped: boolean; preview: AccountPreview; values: Record<string, unknown> }) {
  const { Preview } = PREVIEWS[preview.service]!
  const inputs = Object.entries(preview.fields).map(([input, field]) => [input, values[field]] as const)
  return <Preview grouped={grouped} account={preview.account} values={Object.fromEntries(inputs)} />
}

function hasValue(value: unknown) {
  return typeof value === 'string' ? Boolean(value.trim()) : Boolean(value)
}

/** Each account that the person picked in the add form, drawn from the form as it is now.
 * A drawing shows the first field of each input that has a value. */
export function PreviewCard({ previews, fields, values }: {
  previews: FormPreview[]
  fields: (Field | Fact)[]
  values: Record<string, unknown>
}) {
  const id = useId()
  // The shell draws only the accounts of a service that it has a drawing of.
  const drawn = previews.filter(({ service, field }) => PREVIEWS[service] &&
    fields.some(one => 'options' in one && one.name === field && one.options.length))
  const accounts = drawn.flatMap(({ service, field, inputs }) => {
    const options = fields.flatMap((one) => ('options' in one && one.name === field ? one.options : []))
    const filled = Object.entries(inputs).flatMap(([input, names]) => {
      const name = names.find((one) => hasValue(values[one]))
      return name ? [[input, name] as const] : []
    })
    return [values[field]].flat().filter(hasValue).map((picked): AccountPreview => ({
      service,
      account: options.find(({ value }) => value === picked)?.label ?? 'Account removed',
      fields: Object.fromEntries(filled),
    }))
  })
  if (!drawn.length) return null
  return (
    <section className="dui-form-group" aria-labelledby={id}>
      <h2 className="dui-section-title" id={id}>Preview</h2>
      {!accounts.length && <p className="dim">Pick an account to see its preview.</p>}
      <div className="review-preview">
        {Array.from(new Set(accounts.map(one => one.service)), network => {
          const group = accounts.filter(one => one.service === network)
          return (
          <PostFigure key={network} accounts={group} values={values} markdown={fields.some(one =>
            'field' in one && one.field === 'text_area' && one.isMarkdown && one.name === group[0]!.fields.text)} />
          )
        })}
      </div>
    </section>
  )
}
