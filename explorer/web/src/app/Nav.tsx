import { viewHref } from '@/lib/links'
import { useScope, useSelection } from '@/lib/selection'
import { Link } from '@/ui/Link'
import { type RegisteredView, kitView, views } from './registry'

export function Nav({ current }: { current: string | undefined }) {
  const scope = useScope()
  const sel = useSelection()
  const item = ({ id, label, icon: Icon, question }: RegisteredView) => (
    <li key={id}>
      <Link href={viewHref(id, { ...scope, sel })} aria-current={id === current ? 'page' : undefined} title={question}>
        <Icon size={20} strokeWidth={1.75} aria-hidden />
        <span>{label}</span>
      </Link>
    </li>
  )
  return (
    <nav className="nav" aria-label="Views">
      <ul>{views.map(item)}</ul>
      <ul>{item(kitView)}</ul>
    </nav>
  )
}
