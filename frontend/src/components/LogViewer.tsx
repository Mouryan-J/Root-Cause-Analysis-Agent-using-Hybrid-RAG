'use client'

import { useEffect, useMemo, useRef, useState } from 'react'

// Above this many lines, show only the lines around evidence (and the start and
// end) until the user asks for everything.
const FULL_VIEW_LINES = 400
const CONTEXT = 3

/** Incident logs with line numbers. Evidence lines are marked; `focus` scrolls
 * to one line and highlights it. */
export default function LogViewer({
  logs,
  evidenceLines,
  focus,
}: {
  logs: string
  evidenceLines: Set<number>
  focus: { line: number; nonce: number } | null
}) {
  const lines = useMemo(() => logs.split('\n'), [logs])
  const [showAll, setShowAll] = useState(lines.length <= FULL_VIEW_LINES)
  const refs = useRef<Map<number, HTMLDivElement>>(new Map())

  const visible = useMemo(() => {
    if (showAll) return null
    const keep = new Set<number>()
    const add = (n: number) => n >= 1 && n <= lines.length && keep.add(n)
    for (let n = 1; n <= 20; n++) add(n)
    for (let n = lines.length - 19; n <= lines.length; n++) add(n)
    for (const e of evidenceLines) for (let d = -CONTEXT; d <= CONTEXT; d++) add(e + d)
    if (focus) for (let d = -CONTEXT; d <= CONTEXT; d++) add(focus.line + d)
    return keep
  }, [showAll, lines.length, evidenceLines, focus])

  useEffect(() => {
    if (!focus) return
    refs.current.get(focus.line)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }, [focus])

  const rows: React.ReactNode[] = []
  let gap = 0
  lines.forEach((text, i) => {
    const n = i + 1
    if (visible && !visible.has(n)) {
      gap++
      return
    }
    if (gap) {
      rows.push(
        <div key={`gap-${n}`} className="px-3 py-0.5 text-gray-600 italic select-none">
          … {gap} line{gap === 1 ? '' : 's'} hidden
        </div>
      )
      gap = 0
    }
    const isFocus = focus?.line === n
    rows.push(
      <div
        key={n}
        ref={(el) => {
          if (el) refs.current.set(n, el)
          else refs.current.delete(n)
        }}
        className={`flex gap-3 px-3 ${isFocus ? 'bg-yellow-900/60' : evidenceLines.has(n) ? 'bg-yellow-950/40' : ''}`}
      >
        <span className="w-10 shrink-0 text-right text-gray-600 select-none tabular-nums">{n}</span>
        <span className="whitespace-pre-wrap break-all text-gray-300">{text}</span>
      </div>
    )
  })
  if (gap) rows.push(<div key="gap-end" className="px-3 py-0.5 text-gray-600 italic">… {gap} lines hidden</div>)

  return (
    <div>
      <div className="max-h-96 overflow-auto rounded-lg border border-gray-800 bg-gray-950 py-2 font-mono text-xs leading-5">
        {rows}
      </div>
      {!showAll && (
        <button onClick={() => setShowAll(true)} className="mt-2 text-xs text-gray-500 hover:text-gray-300">
          Show all {lines.length.toLocaleString()} lines
        </button>
      )}
    </div>
  )
}
