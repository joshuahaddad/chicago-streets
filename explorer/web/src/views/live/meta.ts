import { Radio } from 'lucide-react'
import type { ViewMeta } from '@/app/registry'

export const meta: ViewMeta = {
  id: 'live',
  label: 'Live',
  question: 'What would serving see now?',
  icon: Radio,
  scope: ['rt', 'pid'],
}
