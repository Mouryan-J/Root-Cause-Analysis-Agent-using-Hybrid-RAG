'use client'

import { useEffect, useRef, useState } from 'react'
import { getDocument } from '@/lib/api'
import type { DocumentOut } from '@/types/incident'

function normalize(s: string): string {
  return s.toLowerCase().replace(/\s+/g, ' ').trim()
}

/** The line that quotes `highlight` (the same containment rule the backend's
 * evidence check uses), or -1. */
function matchLine(lines: string[], highlight?: string): number {
  if (!highlight) return -1
  const ev = normalize(highlight)
  return lines.findIndex((l) => {
    const line = normalize(l.replace(/^[#>*\-\d.\s`]+/, ''))
    return line.length > 0 && (line.includes(ev) || (line.length >= 12 && ev.includes(line)))
  })
}

/** For each line: a ``` fence, a line inside a code block, or ordinary text. */
function lineKinds(lines: string[]): ('fence' | 'code' | 'text')[] {
  let inCode = false
  return lines.map((l) => {
    if (l.trim().startsWith('```')) {
      inCode = !inCode
      return 'fence'
    }
    return inCode ? 'code' : 'text'
  })
}

/** A runbook or postmortem in a side panel. Render it with key={docId}, so
 * opening another document starts from a fresh state. */
export default function DocumentViewer({
  docId,
  highlight,
  onClose,
}: {
  docId: string
  highlight?: string
  onClose: () => void
}) {
  const [doc, setDoc] = useState<DocumentOut | null>(null)
  const [error, setError] = useState<string | null>(null)
  const marked = useRef<HTMLDivElement>(null)

  useEffect(() => {
    getDocument(docId)
      .then(setDoc)
      .catch((e) => setError(e instanceof Error ? e.message : 'Failed to load'))
  }, [docId])

  useEffect(() => {
    marked.current?.scrollIntoView({ block: 'center' })
  }, [doc])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const lines = doc?.content.split('\n') ?? []
  const kinds = lineKinds(lines)
  const hit = matchLine(lines, highlight)

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/60" onClick={onClose}>
      <aside
        className="h-full w-full max-w-2xl overflow-y-auto border-l border-gray-800 bg-gray-950 p-6"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-start justify-between gap-4">
          <div>
            <p className="font-mono text-xs text-gray-500">
              {docId} · {doc?.source ?? '…'}
            </p>
            <h2 className="mt-1 text-lg font-semibold text-gray-100">{doc?.title ?? 'Loading…'}</h2>
          </div>
          <button onClick={onClose} className="text-sm text-gray-500 hover:text-gray-200" aria-label="Close">
            ✕
          </button>
        </div>
        {error && <p className="text-sm text-red-400">{error}</p>}
        {highlight && doc && hit < 0 && (
          <p className="mb-3 text-xs text-gray-500">The cited text is a close paraphrase; no exact line to highlight.</p>
        )}
        <div className="space-y-0.5 text-sm leading-6">
          {lines.map((raw, i) => {
            if (kinds[i] === 'fence') return null
            const mark = i === hit
            const base = mark ? 'rounded bg-yellow-900/60 px-1 -mx-1' : ''
            const ref = mark ? marked : undefined
            if (kinds[i] === 'code')
              return (
                <div key={i} ref={ref} className={`font-mono text-xs text-gray-300 bg-gray-900 px-2 ${base}`}>
                  {raw || ' '}
                </div>
              )
            if (raw.startsWith('# ')) return null // the title is shown above
            if (raw.startsWith('## '))
              return (
                <h3 key={i} ref={ref} className={`pt-4 text-sm font-semibold text-gray-100 ${base}`}>
                  {raw.slice(3)}
                </h3>
              )
            if (raw.startsWith('### '))
              return (
                <h4 key={i} ref={ref} className={`pt-2 text-sm font-medium text-gray-200 ${base}`}>
                  {raw.slice(4)}
                </h4>
              )
            if (!raw.trim()) return <div key={i} className="h-2" />
            return (
              <div key={i} ref={ref} className={`text-gray-300 ${base}`}>
                {raw.replace(/\*\*/g, '')}
              </div>
            )
          })}
        </div>
      </aside>
    </div>
  )
}
