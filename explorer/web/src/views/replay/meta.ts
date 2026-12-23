import { CirclePlay } from 'lucide-react'
import type { ViewMeta } from '@/app/registry'

export const meta: ViewMeta = {
  id: 'replay',
  label: 'Replay',
  question: 'What did the buses do?',
  icon: CirclePlay,
  scope: ['day', 'rt', 'pid'],
}
