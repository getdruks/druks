import { Search } from 'lucide-react'

export function SearchField({ label, value, onChange }: {
  label: string, value: string, onChange: (value: string) => void
}) {
  return (
    <label className="druks-field druks-field--compact agents-search">
      <Search size={16} aria-hidden="true" />
      <input type="search" aria-label={label} placeholder={label} value={value} onChange={(event) => onChange(event.target.value)} />
    </label>
  )
}
