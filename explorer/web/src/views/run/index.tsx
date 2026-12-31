import { useRunId } from '@/lib/selection'
import { Finder } from './Finder'
import { RunPage } from './RunPage'

export default function Run() {
  const run = useRunId()
  return run ? <RunPage run={run} /> : <Finder />
}
