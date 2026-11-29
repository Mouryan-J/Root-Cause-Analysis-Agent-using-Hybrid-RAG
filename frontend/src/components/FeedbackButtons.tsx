'use client'

import type { Rating } from '@/types/incident'

/** Thumbs up / down. Clicking the current rating again clears it. */
export default function FeedbackButtons({
  rating,
  onRate,
  disabled,
  label,
}: {
  rating?: Rating
  onRate: (rating: Rating | 'clear') => void
  disabled?: boolean
  label: string
}) {
  const button = (value: Rating, icon: string, active: string) => (
    <button
      type="button"
      disabled={disabled}
      onClick={() => onRate(rating === value ? 'clear' : value)}
      aria-pressed={rating === value}
      aria-label={`${value === 'up' ? 'Helpful' : 'Not helpful'}: ${label}`}
      title={value === 'up' ? 'Helpful' : 'Not helpful'}
      className={`rounded px-1.5 py-0.5 text-xs transition-colors disabled:opacity-40 ${
        rating === value ? active : 'text-gray-600 hover:text-gray-300'
      }`}
    >
      {icon}
    </button>
  )
  return (
    <span className="inline-flex shrink-0 items-center gap-0.5">
      {button('up', '👍', 'bg-green-950 text-green-300')}
      {button('down', '👎', 'bg-red-950 text-red-300')}
    </span>
  )
}
