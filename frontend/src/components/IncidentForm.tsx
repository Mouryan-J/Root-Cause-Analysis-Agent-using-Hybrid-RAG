'use client'

import { useRouter } from 'next/navigation'
import { useEffect, useRef, useState } from 'react'
import { getQuota, listSamples, PUBLIC_MODE, submitIncident } from '@/lib/api'
import { localDateTimeValue } from '@/lib/datetime'
import { useIsClient } from '@/components/ApiKeyGate'
import type { Quota, SampleIncident, Severity } from '@/types/incident'

const SEVERITIES: Severity[] = ['critical', 'high', 'medium', 'low']

const SEVERITY_COLORS: Record<Severity, string> = {
  critical: 'text-red-400',
  high: 'text-orange-400',
  medium: 'text-yellow-400',
  low: 'text-green-400',
}

// Matches the API's limit (MAX_LOG_CHARS). The analysis reads an excerpt that
// keeps the error and warning lines, so large files are fine.
const MAX_LOG_CHARS = 1_000_000

const INPUT =
  'w-full rounded-lg bg-gray-900 border border-gray-700 px-4 py-2.5 text-sm text-gray-100 placeholder-gray-600 focus:border-red-500 focus:outline-none'

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

export default function IncidentForm() {
  const router = useRouter()
  const fileInput = useRef<HTMLInputElement>(null)
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [samples, setSamples] = useState<SampleIncident[]>([])
  const [uploaded, setUploaded] = useState<string | null>(null)
  const [quota, setQuota] = useState<Quota | null>(null)

  const [form, setForm] = useState({
    title: '',
    description: '',
    service: '',
    severity: 'high' as Severity,
    started_at: '',
    logs: '',
    metrics: '',
  })

  // "Started at" defaults to now in the browser's time zone. The server renders
  // in UTC, so the default is only filled in once the form runs in the browser.
  const isClient = useIsClient()
  const startedAt = form.started_at || (isClient ? localDateTimeValue() : '')

  useEffect(() => {
    listSamples().then(setSamples).catch(() => setSamples([]))
    getQuota().then(setQuota).catch(() => setQuota(null))
  }, [])

  const set = (field: keyof typeof form) => (
    e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>
  ) => setForm((f) => ({ ...f, [field]: e.target.value }))

  function loadSample(s: SampleIncident) {
    setForm((f) => ({
      ...f,
      title: s.title,
      description: s.description,
      service: s.service,
      severity: s.severity,
      logs: s.logs ?? '',
      metrics: s.metrics ? JSON.stringify(s.metrics, null, 2) : '',
    }))
    setUploaded(null)
    setError(null)
  }

  async function handleFile(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    const text = await file.text()
    if (text.length > MAX_LOG_CHARS) {
      setError(`${file.name} is ${formatBytes(file.size)}; the limit is ${MAX_LOG_CHARS.toLocaleString()} characters.`)
      return
    }
    setForm((f) => ({ ...f, logs: text }))
    setUploaded(`${file.name} (${formatBytes(file.size)}, ${text.split('\n').length.toLocaleString()} lines)`)
    setError(null)
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault()
    setError(null)
    let metrics: Record<string, unknown> | undefined
    if (form.metrics.trim()) {
      try {
        const parsed = JSON.parse(form.metrics)
        if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) throw new Error()
        metrics = parsed
      } catch {
        setError('Metrics must be a JSON object, e.g. {"error_rate": 0.14}')
        return
      }
    }
    setSubmitting(true)
    try {
      const { incident_id } = await submitIncident({
        title: form.title,
        description: form.description,
        service: form.service,
        severity: form.severity,
        started_at: new Date(startedAt).toISOString(),
        logs: form.logs || undefined,
        metrics,
      })
      router.push(`/incidents/${incident_id}`)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Submission failed')
      setSubmitting(false)
      getQuota().then(setQuota).catch(() => undefined)
    }
  }

  const remaining =
    quota && !quota.owner ? Math.min(quota.remaining_for_you ?? Infinity, quota.remaining_today ?? Infinity) : null
  const exhausted = remaining === 0

  return (
    <form onSubmit={handleSubmit} className="space-y-6">
      {samples.length > 0 && (
        <div className="rounded-lg border border-gray-800 bg-gray-900/50 p-4">
          <p className="text-xs font-semibold uppercase tracking-widest text-gray-500 mb-3">Try a sample incident</p>
          <div className="flex flex-wrap gap-2">
            {samples.map((s) => (
              <button
                key={s.name}
                type="button"
                onClick={() => loadSample(s)}
                className="rounded-md border border-gray-700 bg-gray-900 px-3 py-1.5 text-xs text-gray-300 hover:border-red-500 hover:text-gray-100 transition-colors"
              >
                {s.name}
              </button>
            ))}
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 gap-6 sm:grid-cols-2">
        <div className="sm:col-span-2">
          <label className="block text-sm font-medium text-gray-300 mb-1.5">Title</label>
          <input
            required
            value={form.title}
            onChange={set('title')}
            placeholder="e.g. API gateway returning 502s on /checkout"
            className={INPUT}
          />
        </div>

        <div>
          <label className="block text-sm font-medium text-gray-300 mb-1.5">Service</label>
          <input required value={form.service} onChange={set('service')} placeholder="e.g. payment-service" className={INPUT} />
        </div>

        <div>
          <label className="block text-sm font-medium text-gray-300 mb-1.5">Severity</label>
          <select value={form.severity} onChange={set('severity')} className={INPUT}>
            {SEVERITIES.map((s) => (
              <option key={s} value={s} className={SEVERITY_COLORS[s]}>
                {s.charAt(0).toUpperCase() + s.slice(1)}
              </option>
            ))}
          </select>
        </div>

        <div className="sm:col-span-2">
          <label className="block text-sm font-medium text-gray-300 mb-1.5">Started at</label>
          <input type="datetime-local" required value={startedAt} onChange={set('started_at')} className={INPUT} />
        </div>

        <div className="sm:col-span-2">
          <label className="block text-sm font-medium text-gray-300 mb-1.5">Description</label>
          <textarea
            required
            rows={4}
            value={form.description}
            onChange={set('description')}
            placeholder="Describe what happened, what was the impact, and any initial hypotheses…"
            className={`${INPUT} resize-none`}
          />
        </div>

        <div className="sm:col-span-2">
          <div className="flex items-center justify-between mb-1.5">
            <label className="block text-sm font-medium text-gray-300">
              Logs <span className="text-gray-500">(optional)</span>
            </label>
            <button
              type="button"
              onClick={() => fileInput.current?.click()}
              className="text-xs text-gray-400 hover:text-gray-200 transition-colors"
            >
              Upload a log file…
            </button>
            <input
              ref={fileInput}
              type="file"
              accept=".log,.txt,.json,.out,text/plain"
              onChange={handleFile}
              className="hidden"
            />
          </div>
          {uploaded && <p className="mb-1.5 text-xs text-gray-500">Loaded {uploaded}</p>}
          <textarea
            rows={6}
            value={form.logs}
            onChange={(e) => {
              set('logs')(e)
              setUploaded(null)
            }}
            placeholder="Paste relevant log lines here, or upload a log file…"
            className={`${INPUT} font-mono resize-y`}
          />
        </div>

        <div className="sm:col-span-2">
          <label className="block text-sm font-medium text-gray-300 mb-1.5">
            Metrics <span className="text-gray-500">(optional, JSON)</span>
          </label>
          <textarea
            rows={3}
            value={form.metrics}
            onChange={set('metrics')}
            placeholder='{"error_rate_5xx": 0.14, "p99_latency_ms": 2900}'
            className={`${INPUT} font-mono resize-y`}
          />
        </div>
      </div>

      {PUBLIC_MODE && (
        <p className="text-xs text-gray-500">
          This is a public demo. Please don&apos;t paste secrets or personal data: anyone with an incident&apos;s link
          can view it.
        </p>
      )}

      {error && (
        <p className="rounded-lg bg-red-950 border border-red-800 px-4 py-3 text-sm text-red-300">{error}</p>
      )}

      {quota && !quota.owner && (
        <p className="text-xs text-gray-400">
          {exhausted
            ? quota.remaining_today === 0
              ? 'The demo has used all of today\u2019s analyses. Please come back tomorrow.'
              : `You have reached the limit of ${quota.limit_per_visitor} ${quota.limit_per_visitor === 1 ? 'analysis' : 'analyses'} for the last 24 hours. Please come back later.`
            : `You can run ${remaining} more ${remaining === 1 ? 'analysis' : 'analyses'} today.`}
        </p>
      )}

      <button
        type="submit"
        disabled={submitting || exhausted}
        className="w-full rounded-lg bg-red-600 px-6 py-3 text-sm font-semibold text-white hover:bg-red-500 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
      >
        {submitting ? 'Submitting…' : 'Analyze Incident'}
      </button>
    </form>
  )
}
