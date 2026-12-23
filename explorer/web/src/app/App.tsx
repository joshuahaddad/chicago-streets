import { Suspense, useEffect } from 'react'
import { api } from '@/lib/api'
import { select, setScope, useScope, useSelection } from '@/lib/selection'
import { getLocation, navigate } from '@/lib/url'
import { useApi } from '@/lib/useApi'
import { useLocation } from '@/lib/useUrlState'
import { Empty, ErrorState, Loading } from '@/ui/Async'
import { ErrorBoundary } from '@/ui/ErrorBoundary'
import { Link } from '@/ui/Link'
import { ContextBar } from './ContextBar'
import { DetailsPanel } from './DetailsPanel'
import { Nav } from './Nav'
import { type RegisteredView, findView } from './registry'

function Stage({ view }: { view: RegisteredView }) {
  const { day } = useScope()
  const needsDay = view.scope.includes('day')
  const days = useApi(needsDay ? api.days() : null)
  const newest = days.data?.[0]?.day

  useEffect(() => {
    if (needsDay && !day && newest) setScope({ day: newest }, { replace: true })
  }, [needsDay, day, newest])

  if (needsDay && !day) {
    if (days.error) return <ErrorState error={days.error} onRetry={days.reload} />
    if (days.status === 'ready' && !newest) {
      return <Empty title="No days yet">Export a finished service day, and it will show up here.</Empty>
    }
    return <Loading label="Loading days" />
  }
  return <view.Component />
}

export function App() {
  const { path } = useLocation()
  const selection = useSelection()
  const view = findView(path)

  useEffect(() => {
    if (path === '/') navigate(`/replay${getLocation().search}`, { replace: true })
  }, [path])

  useEffect(() => {
    document.title = view ? `${view.label} · Explorer` : 'Explorer'
  }, [view])

  useEffect(() => {
    if (!selection) return
    const close = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented) select(null)
    }
    document.addEventListener('keydown', close)
    return () => document.removeEventListener('keydown', close)
  }, [selection])

  return (
    <div className="app">
      <a className="skip" href="#main">
        Skip to the view
      </a>
      <Nav current={view?.id} />
      <ContextBar view={view} />
      <main id="main" tabIndex={-1}>
        {view ? (
          <ErrorBoundary key={view.id}>
            <Suspense fallback={<Loading />}>
              <Stage view={view} />
            </Suspense>
          </ErrorBoundary>
        ) : (
          path !== '/' && (
            <Empty title="No such page">
              <Link href="/replay">Go to Replay</Link>
            </Empty>
          )
        )}
      </main>
      {selection && <DetailsPanel selection={selection} />}
    </div>
  )
}
