import { Check, ExternalLink, TriangleAlert } from 'lucide-react'
import { useState } from 'react'

import { serviceSteps, serviceMethod, webhookFields, type ListedService } from '../lib/connections'
import { Dialog, LinkButton, type DialogProps } from './ConnectionControls'
import { Button, Field, Textarea, TextInput } from './Control'

export type ChangeTarget = 'change' | 'webhook' | 'key'
type Values = Record<string, string>
type Save = (values: Values, method: string) => void
type Setup = {
  service: ListedService
  save: Save
  busy: boolean
  error?: string
  consent: (service: ListedService, approval: boolean) => void
  change: (method: string) => void
}

export function Guide({ service }: { service: ListedService }) {
  if (!service.docs || service.managed) return null
  return (
    <a href={service.docs} target="_blank" rel="noreferrer">Open the guide <ExternalLink size={14} aria-hidden="true" /></a>
  )
}

export function Credentials({ service, target, save, setupMethod, startMethod, onMethodChange, ...form }: DialogProps & {
  service: ListedService; target?: ChangeTarget; save: Save; setupMethod?: string; startMethod?: string; onMethodChange?: (method: string) => void
}) {
  const { facts, title, sharedMethods, methods, peopleCount, savedSecrets, hasKeyOrSignIn } = service
  const [changeMethod, setChangeMethod] = useState(startMethod ?? serviceMethod(service))
  const method = setupMethod ?? changeMethod
  const [values, setValues] = useState<Values>({})
  const onlyKey = method === 'api_key' || service.company === 'Key' && !sharedMethods.length
  const choices = hasKeyOrSignIn ? ['api_key', 'sign_in'] : sharedMethods
  const other = choices.find(other => other !== method)
  let otherLabel = 'Use an app instead'
  if (hasKeyOrSignIn) otherLabel = 'Let each person sign in instead'
  if (other === 'api_key') otherLabel = 'Use an API key instead'
  const owned = Object.values(methods).flat()
  const secrets = service.fields.filter(field => field.type === 'secret')
  // The key is a secret of the chosen method.
  const keys = secrets.filter(field => methods[method]?.includes(field.name))
  let fields = service.fields.filter(field =>
    !owned.includes(field.name) || methods[method]?.includes(field.name) || (method !== 'api_key' && methods.sign_in?.includes(field.name)))
  if (target === 'key') fields = keys.length ? keys : secrets
  if (target === 'webhook') fields = webhookFields(service)
  const newClient = values.client_id !== undefined && values.client_id.trim() !== facts.client_id
  const changed = fields.some(field => field.type !== 'secret' && values[field.name] !== undefined && values[field.name]?.trim() !== String(facts[field.name] ?? ''))
  const empty = !Object.values(values).some(value => value.trim())
  const switchesMethod = Boolean(service.connectedMethod && service.connectedMethod !== method)
  // A key in place of the sign-in client changes no field of the form.
  const signsPeopleOut = changed || (switchesMethod && hasKeyOrSignIn && onlyKey)
  let warning: string | undefined
  if (switchesMethod) {
    if (onlyKey) {
      warning = hasKeyOrSignIn ? 'When you save the key, Druks deletes the sign-in client.' : 'When you save the key, the company’s account signs out.'
    } else {
      warning = hasKeyOrSignIn ? 'When you save the sign-in client, Druks deletes the key.' : 'When you approve the app, Druks deletes the key.'
    }
  }
  const disabled = (empty && service.connectedMethod === method) || Boolean(newClient && !values.client_secret?.trim()) || fields.some(field =>
    (field.isRequired || methods[method]?.includes(field.name)) &&
    !(values[field.name] ?? String(facts[field.name] ?? '')).trim() && !savedSecrets.includes(field.name))
  function submit() {
    const plain = Object.entries(values).filter(([name]) => fields.some(field => field.name === name && field.type !== 'secret'))
    // An empty secret keeps the saved one. An empty plain field clears it.
    const payload = Object.fromEntries([...Object.entries(values).filter(([, value]) => value.trim()), ...plain])
    setValues(Object.fromEntries(plain))
    save(payload, method)
  }
  const inputs = <>
    {fields.map(field => {
      const secret = field.type === 'secret'
      const saved = savedSecrets.includes(field.name)
      let help = field.help
      if (saved) help = 'Leave it empty to keep the one that is saved.'
      if (field.name === 'client_secret' && newClient) help = 'A new client ID has its own secret.'
      const props = {
        'aria-label': field.label, name: field.name, autoComplete: 'off', disabled: form.busy,
        value: values[field.name] ?? String(facts[field.name] ?? ''),
        placeholder: saved && !(field.name === 'client_secret' && newClient) ? 'Saved' : undefined,
        onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setValues({ ...values, [field.name]: event.target.value }),
      }
      return <Field key={field.name} label={field.label} help={help}>
        {field.multiline ? <Textarea {...props} rows={6} /> : <TextInput {...props} type={secret ? 'password' : 'text'} />}
      </Field>
    })}
    {other && (!target || target === 'change') && <LinkButton disabled={form.busy} onClick={() => { (onMethodChange ?? setChangeMethod)(other); setValues({}) }}>
      {otherLabel}
    </LinkButton>}
    {warning && <p>{warning}</p>}
    {signsPeopleOut && (peopleCount > 0 || service.grant && !service.grant.revokedAt) && <div className="connection-warning service-caution">
      <TriangleAlert size={18} aria-hidden="true" />
      <span>{peopleCount > 0 && <><strong>This signs out {peopleCount === 1 ? '1 person' : `${peopleCount} people`}.</strong> {hasKeyOrSignIn ? 'Each person must sign in again.' : 'Each one must connect again.'} </>}
        {!peopleCount && <strong>This signs out {title}. </strong>}
        {service.grant && !service.grant.revokedAt && `You then approve it again at ${title}.`}</span>
    </div>}
  </>
  if (target) {
    let heading = `Change the app at ${title}`
    if (onlyKey || target === 'key') heading = 'Change the key'
    if (target === 'webhook') heading = 'Change the webhook secret'
    return <Dialog {...form} title={heading} onSubmit={submit} submit="Save" disabled={disabled}>{inputs}</Dialog>
  }
  return <form className="service-fields" onSubmit={event => { event.preventDefault(); if (!disabled && !form.busy) submit() }}>
    {inputs}
    {form.error && <p role="alert" className="mcp-error">{form.error}</p>}
    <div className="service-links">
      <Button variant="primary" size="compact" type="submit" disabled={disabled || form.busy}>{onlyKey ? 'Connect' : 'Save'}</Button>
      {onlyKey && <Guide service={service} />}
    </div>
  </form>
}

export function ServiceSetup({ service, busy, error, save, consent, change }: Setup) {
  const { title, createUrl, callbackUrl, returnsCredentials, managed } = service
  const [manual, setManual] = useState(false)
  const [copy, setCopy] = useState('Copy')
  const [chosen, setChosen] = useState<string | null>(null)
  const method = chosen ?? (service.connectedMethod === 'api_key' && service.sharedMethods.includes('oauth') ? 'oauth' : serviceMethod(service))
  const steps = serviceSteps(service, method, manual)
  const ready = service.isSetUp && Boolean(service.installUrl || service.canSignIn)
  const paste = <Credentials service={service} setupMethod={method} onMethodChange={setChosen} save={save} busy={busy} error={error} onClose={() => change(method)} />
  if (steps.length === 1 && steps[0] === 'paste') return <div className="nv-prefs service-step">{paste}</div>
  const labels = {
    create: `Create the app at ${title}`,
    paste: `Paste what ${title} gives you`,
    approve: `Approve it at ${title}`,
    personal: 'Connect your own account',
  }
  return <ol className="nv-prefs service-steps">
    {steps.map((step, index) => {
      const setup = step === 'create' || step === 'paste'
      const done = setup && ready
      const active = setup ? !ready : ready
      return <li key={step} className="service-step" aria-current={active ? 'step' : undefined}>
        {!managed && <span className="service-number">{done ? <Check size={16} aria-label="Done" /> : index + 1}</span>}
        <div>
          <div className="service-step-heading"><strong>{labels[step]}</strong>
            {done && step === 'paste' && <LinkButton onClick={() => change(method)}>Change</LinkButton>}
          </div>
          {active && step === 'create' && <>
            {returnsCredentials && <p>{title} sends the details back to Druks. You paste nothing.</p>}
            {(!createUrl || manual) && (callbackUrl ? <>
              <p>{title} asks for this address. Copy it first.</p>
              <div className="service-links"><code>{callbackUrl}</code>
                <Button size="compact" onClick={async () => {
                  try { await navigator.clipboard.writeText(callbackUrl); setCopy('Copied') }
                  catch { setCopy('Copy failed') }
                }}>{copy}</Button>
              </div>
            </> : <p>Set urls.endpoint to give the client a redirect address.</p>)}
            <div className="service-links">
              {createUrl && <a className="druks-button druks-button--primary druks-button--compact" href={createUrl} target="_blank" rel="noreferrer">
                Create it at {title} <ExternalLink size={16} aria-hidden="true" />
              </a>}
              {returnsCredentials && !manual && <LinkButton onClick={() => setManual(true)}>I already have an app</LinkButton>}
              {(!returnsCredentials || manual) && <Guide service={service} />}
            </div>
          </>}
          {active && step === 'paste' && paste}
          {active && step === 'approve' && <>
            <p>{service.sharedMethods.includes('jwt') ? `Choose what Druks can use at ${title}.` : 'Sign in with the account that everyone uses.'}</p>
            <Button size="compact" variant="primary" disabled={busy} onClick={() => consent(service, true)}>Continue to {title} <ExternalLink size={16} aria-hidden="true" /></Button>
          </>}
          {active && step === 'personal' && <>
            <p>This shows that it works. Then each person connects theirs.</p>
            <Button size="compact" variant="primary" disabled={busy} onClick={() => consent(service, false)}>Connect</Button>
          </>}
          {active && !setup && error && <p role="alert" className="mcp-error">{error}</p>}
        </div>
      </li>
    })}
  </ol>
}
