import { useRunId } from '@/lib/selection'
import { Empty } from '@/ui/Async'
import { View } from '@/ui/View'
import { meta } from './meta'

export default function Run() {
  const run = useRunId()
  return (
    <View>
      <Empty title={meta.question}>{run ? `Run ${run.vid} at ${run.stst} isn’t drawn yet.` : 'This view isn’t built yet.'}</Empty>
    </View>
  )
}
