'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { getIncident, getQuota, getServiceGraph, PUBLIC_MODE, sendFeedback, setFeatured } from '@/lib/api'
import DocumentViewer from '@/components/DocumentViewer'
import FeedbackButtons from '@/components/FeedbackButtons'
import LogViewer from '@/components/LogViewer'
import ProgressSteps from '@/components/ProgressSteps'
import ServiceGraphView from '@/components/ServiceGraphView'
import type {
  AnalysisResult,
  AnalysisStatus,
  EvidenceRef,
  FeedbackItem,
  FeedbackTarget,
  Rating,
  RootCause,
  ServiceGraph,
} from '@/types/incident'

const TERMINAL: AnalysisStatus[] = ['complete', 'failed']
const POLL_MS = 1000

const STATUS_BADGE: Record<AnalysisStatus, string> = {
  queued: 'bg-gray-800 text-gray-300',
  processing: 'bg-blue-950 text-blue-300',
  complete: 'bg-green-950 text-green-300',
  failed: 'bg-red-950 text-red-400',
}

const REF_LABEL: Record<EvidenceRef['kind'], string> = {
  log: 'log',
  metric: 'metric',
  title: 'title',
  description: 'description',
  graph: 'graph',
  document: 'doc',
}

function SectionTitle({ children }: { children: React.ReactNode }) {
  return <h2 className="text-xs font-semibold uppercase tracking-widest text-gray-500 mb-3">{children}</h2>
}

function ConfidenceBar({ value }: { value: number }) {
  const pct = Math.round(value * 100)
  const color = pct >= 75 ? 'bg-red-500' : pct >= 50 ? 'bg-orange-500' : 'bg-yellow-500'
  return (
    <div className="flex items-center gap-2 mt-1">
      <div className="flex-1 h-1.5 rounded-full bg-gray-800">
        <div className={`h-1.5 rounded-full ${color}`} style={{ width: `${pct}%` }} />
      </div>
      <span className="text-xs text-gray-500 w-8 text-right">{pct}%</span>
    </div>
  )
}

function Spinner() {
  return (
    <svg className="animate-spin h-4 w-4 text-blue-400" viewBox="0 0 24 24" fill="none">
      <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
      <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
    </svg>
  )
}

function refTitle(ref: EvidenceRef): string {
  if (ref.kind === 'log') return `Log line ${ref.line}`
  if (ref.kind === 'metric') return `Metric ${ref.key}`
  if (ref.kind === 'document') return `Document ${ref.doc_id}`
  return `From the ${ref.kind === 'graph' ? 'dependency graph' : `incident ${ref.kind}`}`
}

function RootCauseCard({
  rc,
  rating,
  onRate,
  onEvidence,
  busy,
  canRate,
}: {
  rc: RootCause
  rating?: Rating
  onRate: (r: Rating | 'clear') => void
  onEvidence: (ref: EvidenceRef, text: string) => void
  busy: boolean
  canRate: boolean
}) {
  return (
    <div className="rounded-lg border border-gray-800 bg-gray-900 p-4 space-y-2">
      <div className="flex items-start gap-3">
        <p className="flex-1 text-sm text-gray-100">{rc.description}</p>
        {canRate && <FeedbackButtons rating={rating} onRate={onRate} disabled={busy} label={rc.description} />}
      </div>
      <ConfidenceBar value={rc.confidence} />
      {rc.evidence.length > 0 && (
        <ul className="mt-2 space-y-1">
          {rc.evidence.map((e, i) => {
            const ref = rc.evidence_refs?.[i] ?? null
            return (
              <li key={i} className="flex items-start gap-2 text-xs text-gray-500">
                <span className="select-none">›</span>
                {ref ? (
                  <button
                    type="button"
                    onClick={() => onEvidence(ref, e)}
                    title={refTitle(ref)}
                    className="text-left text-gray-400 underline decoration-gray-700 underline-offset-2 hover:text-gray-200 hover:decoration-gray-400"
                  >
                    {e}
                    <span className="ml-1.5 rounded bg-gray-800 px-1 py-px font-mono text-[10px] text-gray-500 no-underline">
                      {REF_LABEL[ref.kind]}
                      {ref.kind === 'log' ? ` ${ref.line}` : ref.kind === 'document' ? ` ${ref.doc_id}` : ''}
                    </span>
                  </button>
                ) : (
                  <span>{e}</span>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}

export default function ResultsPoller({ id }: { id: string }) {
  const [result, setResult] = useState<AnalysisResult | null>(null)
  const [graph, setGraph] = useState<ServiceGraph | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [feedback, setFeedback] = useState<FeedbackItem[]>([])
  const [feedbackBusy, setFeedbackBusy] = useState(false)
  const [comment, setComment] = useState('')
  const [doc, setDoc] = useState<{ id: string; highlight?: string } | null>(null)
  const [logFocus, setLogFocus] = useState<{ line: number; nonce: number } | null>(null)
  const [flash, setFlash] = useState<string | null>(null)
  const sections = useRef<Record<string, HTMLElement | null>>({})
  const [isOwner, setIsOwner] = useState(false)

  useEffect(() => {
    if (PUBLIC_MODE) getQuota().then((q) => setIsOwner(q.owner)).catch(() => setIsOwner(false))
  }, [])

  async function toggleFeatured() {
    if (!result) return
    try {
      setResult(await setFeatured(id, !result.featured))
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not update')
    }
  }

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | null = null
    let stopped = false
    async function poll() {
      try {
        const data = await getIncident(id)
        if (stopped) return
        setResult(data)
        setFeedback(data.feedback)
        if (TERMINAL.includes(data.status)) {
          if (data.service) getServiceGraph(data.service).then(setGraph)
          return
        }
      } catch (err) {
        if (!stopped) setError(err instanceof Error ? err.message : 'Fetch failed')
        return
      }
      timer = setTimeout(poll, POLL_MS)
    }
    poll()
    return () => {
      stopped = true
      if (timer) clearTimeout(timer)
    }
  }, [id])

  const evidenceLines = useMemo(() => {
    const s = new Set<number>()
    result?.root_causes.forEach((rc) => rc.evidence_refs?.forEach((r) => r?.kind === 'log' && r.line && s.add(r.line)))
    return s
  }, [result])

  const ratingFor = (target: FeedbackTarget, index = -1) =>
    feedback.find((f) => f.target === target && f.index === index)?.rating

  const rate = useCallback(
    async (target: FeedbackTarget, index: number, rating: Rating | 'clear', note?: string) => {
      setFeedbackBusy(true)
      try {
        setFeedback(await sendFeedback(id, { target, index, rating, comment: note || undefined }))
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Feedback failed')
      } finally {
        setFeedbackBusy(false)
      }
    },
    [id]
  )

  function scrollTo(key: string) {
    sections.current[key]?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    setFlash(key)
    setTimeout(() => setFlash((f) => (f === key ? null : f)), 1500)
  }

  function showEvidence(ref: EvidenceRef, text: string) {
    if (ref.kind === 'log' && ref.line) {
      setLogFocus({ line: ref.line, nonce: Date.now() })
      scrollTo('logs')
    } else if (ref.kind === 'document' && ref.doc_id) {
      setDoc({ id: ref.doc_id, highlight: text })
    } else if (ref.kind === 'metric' && ref.key) {
      scrollTo(`metric:${ref.key}`)
    } else if (ref.kind === 'graph') {
      scrollTo('graph')
    } else {
      scrollTo('incident')
    }
  }

  const flashClass = (key: string) => (flash === key ? 'ring-1 ring-yellow-500/70' : '')

  if (error && !result) {
    return <div className="rounded-lg bg-red-950 border border-red-800 px-4 py-3 text-sm text-red-300">{error}</div>
  }

  if (!result) {
    return (
      <div className="flex items-center gap-3 text-sm text-gray-400">
        <Spinner />
        Loading…
      </div>
    )
  }

  const isLive = !TERMINAL.includes(result.status)
  const metrics = Object.entries(result.metrics ?? {})

  return (
    <div className="space-y-8">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div className="space-y-1">
          <p className="text-xs text-gray-500 font-mono">{result.incident_id}</p>
          <p className="text-xs text-gray-600">
            Submitted {new Date(result.created_at).toLocaleString()}
            {result.completed_at && <> · Finished {new Date(result.completed_at).toLocaleString()}</>}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {result.featured && (
            <span className="rounded-full bg-yellow-950 px-2.5 py-0.5 text-xs font-medium text-yellow-300">featured</span>
          )}
          {isOwner && result.status === 'complete' && (
            <button onClick={toggleFeatured} className="text-xs text-gray-500 hover:text-gray-300">
              {result.featured ? 'Unfeature' : 'Feature for everyone'}
            </button>
          )}
          <span
            className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium ${STATUS_BADGE[result.status]}`}
          >
            {isLive && <Spinner />}
            {result.status}
          </span>
        </div>
      </div>

      {error && <p className="text-xs text-red-400">{error}</p>}

      <ProgressSteps steps={result.progress} job={result.job} />

      {/* The incident as submitted */}
      <section
        ref={(el) => {
          sections.current.incident = el
        }}
        className={`rounded-lg border border-gray-800 bg-gray-900/50 p-4 transition-shadow ${flashClass('incident')}`}
      >
        <p className="text-xs font-mono text-gray-500">
          {result.service}
          {result.severity && ` · ${result.severity}`}
        </p>
        <p className="mt-1 text-sm font-medium text-gray-100">{result.title}</p>
        <p className="mt-1 text-sm text-gray-400 whitespace-pre-wrap">{result.description}</p>
      </section>

      {/* Summary + overall feedback */}
      {result.summary && (
        <section>
          <SectionTitle>Summary</SectionTitle>
          <p className="text-sm text-gray-300 leading-relaxed">{result.summary}</p>
        </section>
      )}

      {/* Root Causes */}
      {result.root_causes.length > 0 && (
        <section>
          <SectionTitle>Root Causes</SectionTitle>
          <div className="space-y-3">
            {result.root_causes.map((rc, i) => (
              <RootCauseCard
                key={i}
                rc={rc}
                rating={ratingFor('root_cause', i)}
                onRate={(r) => rate('root_cause', i, r)}
                onEvidence={showEvidence}
                busy={feedbackBusy}
                canRate={result.can_give_feedback}
              />
            ))}
          </div>
          <p className="mt-2 text-xs text-gray-600">Click an evidence line to see where it came from.</p>
        </section>
      )}

      {/* Contributing Factors */}
      {result.contributing_factors.length > 0 && (
        <section>
          <SectionTitle>Contributing Factors</SectionTitle>
          <ul className="space-y-2">
            {result.contributing_factors.map((f, i) => (
              <li key={i} className="flex gap-2 text-sm text-gray-300">
                <span className="text-gray-600 select-none">·</span>
                {f}
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* Remediation Steps */}
      {result.remediation_steps.length > 0 && (
        <section>
          <SectionTitle>Remediation Steps</SectionTitle>
          <ol className="space-y-2">
            {result.remediation_steps.map((step, i) => (
              <li key={i} className="flex items-start gap-3 text-sm text-gray-300">
                <span className="text-gray-600 select-none tabular-nums w-4">{i + 1}.</span>
                <span className="flex-1">{step}</span>
                {result.can_give_feedback && (<FeedbackButtons
                  rating={ratingFor('remediation', i)}
                  onRate={(r) => rate('remediation', i, r)}
                  disabled={feedbackBusy}
                  label={`step ${i + 1}`}
                />)}
              </li>
            ))}
          </ol>
        </section>
      )}

      {/* Documents the analysis used */}
      {(result.retrieved_docs.length > 0 || result.runbooks_referenced.length > 0) && (
        <section>
          <SectionTitle>Documents Used</SectionTitle>
          <div className="space-y-1.5">
            {result.retrieved_docs.map((d) => (
              <button
                key={d.doc_id}
                type="button"
                onClick={() => setDoc({ id: d.doc_id })}
                className="flex w-full items-center gap-3 rounded-md border border-gray-800 bg-gray-900 px-3 py-2 text-left hover:border-gray-600"
              >
                <span className="font-mono text-xs text-gray-400 w-16 shrink-0">{d.doc_id}</span>
                <span className="flex-1 text-sm text-gray-200">{d.title}</span>
                <span className="text-xs text-gray-500">{d.source}</span>
                {typeof d.score === 'number' && d.reranked && (
                  <span className="text-xs tabular-nums text-gray-600">{d.score.toFixed(2)}</span>
                )}
              </button>
            ))}
            {result.retrieved_docs.length === 0 &&
              result.runbooks_referenced.map((rb) => (
                <button
                  key={rb}
                  type="button"
                  onClick={() => setDoc({ id: rb })}
                  className="mr-2 rounded-md bg-gray-800 px-2.5 py-1 text-xs font-mono text-gray-300 hover:bg-gray-700"
                >
                  {rb}
                </button>
              ))}
          </div>
        </section>
      )}

      {/* Logs */}
      {result.logs && (
        <section
          ref={(el) => {
            sections.current.logs = el
          }}
        >
          <SectionTitle>Logs</SectionTitle>
          <LogViewer logs={result.logs} evidenceLines={evidenceLines} focus={logFocus} />
        </section>
      )}

      {/* Metrics */}
      {metrics.length > 0 && (
        <section>
          <SectionTitle>Metrics</SectionTitle>
          <dl className="grid grid-cols-1 gap-x-6 gap-y-1 sm:grid-cols-2">
            {metrics.map(([k, v]) => (
              <div
                key={k}
                ref={(el) => {
                  sections.current[`metric:${k}`] = el
                }}
                className={`flex justify-between gap-3 rounded px-2 py-1 text-xs transition-shadow ${flashClass(`metric:${k}`)}`}
              >
                <dt className="font-mono text-gray-500">{k}</dt>
                <dd className="font-mono text-gray-300 text-right break-all">{typeof v === 'object' ? JSON.stringify(v) : String(v)}</dd>
              </div>
            ))}
          </dl>
        </section>
      )}

      {/* Service Dependency Graph */}
      {graph && result.service && (
        <div
          ref={(el) => {
            sections.current.graph = el
          }}
          className={`rounded-lg transition-shadow ${flashClass('graph')}`}
        >
          <ServiceGraphView service={result.service} graph={graph} />
        </div>
      )}

      {/* Overall feedback */}
      {result.status === 'complete' && result.can_give_feedback && (
        <section className="rounded-lg border border-gray-800 bg-gray-900/50 p-4">
          <div className="flex items-center gap-3">
            <p className="flex-1 text-sm text-gray-300">Was this analysis useful?</p>
            <FeedbackButtons
              rating={ratingFor('overall')}
              onRate={(r) => rate('overall', -1, r, comment)}
              disabled={feedbackBusy}
              label="the analysis overall"
            />
          </div>
          <div className="mt-3 flex gap-2">
            <input
              value={comment}
              onChange={(e) => setComment(e.target.value)}
              maxLength={2000}
              placeholder="Optional: what was right or wrong?"
              className="flex-1 rounded-md bg-gray-900 border border-gray-700 px-3 py-1.5 text-xs text-gray-200 placeholder-gray-600 focus:border-red-500 focus:outline-none"
            />
            <button
              type="button"
              disabled={feedbackBusy || !comment.trim() || !ratingFor('overall')}
              onClick={() => rate('overall', -1, ratingFor('overall')!, comment)}
              className="rounded-md bg-gray-800 px-3 py-1.5 text-xs text-gray-300 hover:bg-gray-700 disabled:opacity-40"
            >
              Save note
            </button>
          </div>
          {feedback.find((f) => f.target === 'overall')?.comment && (
            <p className="mt-2 text-xs text-gray-500">Saved note: {feedback.find((f) => f.target === 'overall')?.comment}</p>
          )}
        </section>
      )}

      {/* Model */}
      {result.model_used && (
        <p className="text-xs text-gray-600">
          Analyzed by <span className="font-mono">{result.model_used}</span>
        </p>
      )}

      {doc && (
        <DocumentViewer
          key={`${doc.id}:${doc.highlight ?? ''}`}
          docId={doc.id}
          highlight={doc.highlight}
          onClose={() => setDoc(null)}
        />
      )}
    </div>
  )
}
