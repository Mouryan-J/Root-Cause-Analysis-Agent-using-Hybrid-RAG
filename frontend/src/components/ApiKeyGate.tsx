'use client'

import { useState, useSyncExternalStore } from 'react'
import { API_KEY_STORAGE, PUBLIC_MODE } from '@/lib/api'

const AUTH_REQUIRED = process.env.NEXT_PUBLIC_AUTH_REQUIRED === 'true'

// The stored API key as an external store, so every component sees changes
// (including from other tabs) without setting state inside effects.
const listeners = new Set<() => void>()

function subscribe(listener: () => void) {
  listeners.add(listener)
  window.addEventListener('storage', listener)
  return () => {
    listeners.delete(listener)
    window.removeEventListener('storage', listener)
  }
}

function readKey(): string | null {
  try {
    return localStorage.getItem(API_KEY_STORAGE)
  } catch {
    return null
  }
}

export function setApiKey(key: string | null) {
  try {
    if (key) localStorage.setItem(API_KEY_STORAGE, key)
    else localStorage.removeItem(API_KEY_STORAGE)
  } catch {
    // storage unavailable: the key simply is not remembered
  }
  listeners.forEach((l) => l())
}

/** Clear the stored API key (e.g. on 401). */
export function clearApiKey() {
  setApiKey(null)
}

export function useApiKey(): string | null {
  return useSyncExternalStore(subscribe, readKey, () => null)
}

const noop = () => () => {}

/** False during server rendering and hydration, true once running in the browser. */
export function useIsClient(): boolean {
  return useSyncExternalStore(noop, () => true, () => false)
}

function KeyForm({ onDone, compact }: { onDone?: () => void; compact?: boolean }) {
  const [input, setInput] = useState('')
  const [error, setError] = useState<string | null>(null)

  function save(e: React.FormEvent) {
    e.preventDefault()
    if (!input.trim()) {
      setError('Please enter your API key')
      return
    }
    setApiKey(input.trim())
    onDone?.()
  }

  return (
    <form onSubmit={save} className={compact ? 'flex items-center gap-2' : 'space-y-4'}>
      <input
        type="password"
        value={input}
        onChange={(e) => {
          setInput(e.target.value)
          setError(null)
        }}
        placeholder="API key"
        autoFocus
        aria-label="API key"
        className={`rounded-lg bg-gray-900 border border-gray-700 text-gray-100 placeholder-gray-600 focus:border-red-500 focus:outline-none font-mono ${
          compact ? 'w-48 px-2 py-1 text-xs' : 'w-full px-4 py-2.5 text-sm'
        }`}
      />
      {error && <p className="text-xs text-red-400">{error}</p>}
      <button
        type="submit"
        className={`rounded-lg bg-red-600 font-semibold text-white hover:bg-red-500 transition-colors ${
          compact ? 'px-2 py-1 text-xs' : 'w-full px-4 py-2.5 text-sm'
        }`}
      >
        {compact ? 'Sign in' : 'Connect'}
      </button>
    </form>
  )
}

/** In the header of the public demo: lets the owner use their key (no limits). */
export function OwnerSignIn() {
  const key = useApiKey()
  const isClient = useIsClient()
  const [open, setOpen] = useState(false)
  if (!PUBLIC_MODE || !isClient) return null
  if (key) {
    return (
      <button onClick={() => setApiKey(null)} className="text-xs text-gray-500 hover:text-gray-300">
        Owner · sign out
      </button>
    )
  }
  if (open) return <KeyForm compact onDone={() => setOpen(false)} />
  return (
    <button onClick={() => setOpen(true)} className="text-xs text-gray-600 hover:text-gray-400">
      Owner sign-in
    </button>
  )
}

export default function ApiKeyGate({ children }: { children: React.ReactNode }) {
  const key = useApiKey()
  const isClient = useIsClient()

  // The public demo needs no key; otherwise render once a key is stored.
  if (PUBLIC_MODE || !AUTH_REQUIRED || key) return <>{children}</>
  // Not yet in the browser: render nothing rather than flash the key form.
  if (!isClient) return null

  return (
    <div className="flex min-h-screen items-center justify-center px-6">
      <div className="w-full max-w-sm space-y-6">
        <div>
          <p className="text-red-500 font-mono text-2xl font-bold">⬡</p>
          <h1 className="mt-2 text-xl font-bold">RootCause</h1>
          <p className="mt-1 text-sm text-gray-400">Enter your API key to continue.</p>
        </div>
        <KeyForm />
      </div>
    </div>
  )
}
