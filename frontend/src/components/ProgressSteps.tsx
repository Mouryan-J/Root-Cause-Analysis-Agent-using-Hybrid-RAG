'use client'

import { useEffect, useState } from 'react'
import type { JobInfo, StepProgress, StepStatus } from '@/types/incident'

const LABELS: Record<string, string> = {
  triage: 'Triage',
  retrieval: 'Retrieval',
  rca: 'Root cause analysis',
  remediation: 'Remediation',
}

const DOT: Record<StepStatus, string> = {
  pending: 'border-gray-700 bg-gray-900',
  running: 'border-blue-400 bg-blue-500 animate-pulse',
  done: 'border-green-500 bg-green-500',
  failed: 'border-red-500 bg-red-500',
}

function seconds(from?: string | null, to?: string | null, now = Date.now()): string | null {
  if (!from) return null
  const end = to ? new Date(to).getTime() : now
  return `${Math.max(0, (end - new Date(from).getTime()) / 1000).toFixed(1)}s`
}

export default function ProgressSteps({ steps, job }: { steps: StepProgress[]; job?: JobInfo | null }) {
  const running = steps.some((s) => s.status === 'running')
  const [now, setNow] = useState(() => Date.now())

  // Tick once a second while a step is running, so its elapsed time counts up.
  useEffect(() => {
    if (!running) return
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [running])

  return (
    <section>
      <h2 className="text-xs font-semibold uppercase tracking-widest text-gray-500 mb-3">Progress</h2>
      <ol className="grid grid-cols-1 gap-2 sm:grid-cols-4">
        {steps.map((s) => (
          <li key={s.step} className="rounded-lg border border-gray-800 bg-gray-900 px-3 py-2.5">
            <div className="flex items-center gap-2">
              <span className={`h-2.5 w-2.5 rounded-full border ${DOT[s.status]}`} />
              <span className="text-sm text-gray-200">{LABELS[s.step] ?? s.step}</span>
              <span className="ml-auto text-xs tabular-nums text-gray-500">
                {s.status === 'pending' ? '' : seconds(s.started_at, s.finished_at, now)}
              </span>
            </div>
            <p className="mt-1 text-xs text-gray-500 min-h-4">
              {s.status === 'running' ? 'running…' : s.status === 'failed' ? `failed${s.detail ? `: ${s.detail}` : ''}` : s.detail}
            </p>
          </li>
        ))}
      </ol>
      {job && job.attempts > 1 && job.status !== 'failed' && (
        <p className="mt-2 text-xs text-yellow-400">
          Attempt {job.attempts} of {job.max_attempts}
        </p>
      )}
      {job?.last_error && job.status !== 'done' && (
        <p className="mt-2 text-xs text-red-400 break-words">
          {job.status === 'failed' ? 'Analysis failed' : 'Last attempt failed, retrying'}: {job.last_error}
        </p>
      )}
    </section>
  )
}
