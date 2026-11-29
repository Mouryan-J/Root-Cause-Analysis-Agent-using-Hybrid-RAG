import type {
  AnalysisResult,
  DocumentOut,
  FeedbackItem,
  FeedbackRequest,
  IncidentListItem,
  IncidentRequest,
  IncidentResponse,
  Quota,
  SampleIncident,
  ServiceGraph,
} from '@/types/incident'

// "/api" in the Docker images (the frontend proxies it to the API, see
// next.config.ts); a full URL when the API is on another origin.
const BASE_URL = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000'

/** Public demo: anyone may use the app within daily limits, no key needed. */
export const PUBLIC_MODE = process.env.NEXT_PUBLIC_PUBLIC_MODE === 'true'

export const API_KEY_STORAGE = 'rootcause_api_key'
const VISITOR_STORAGE = 'rootcause_visitor_id'

/** An anonymous, random ID for this browser, so a public visitor sees their own incidents. */
function visitorId(): string {
  try {
    let id = localStorage.getItem(VISITOR_STORAGE)
    if (!id) {
      id = crypto.randomUUID()
      localStorage.setItem(VISITOR_STORAGE, id)
    }
    return id
  } catch {
    return 'anonymous-visitor-without-storage'
  }
}

function authHeaders(): Record<string, string> {
  if (typeof window === 'undefined') return {}
  const headers: Record<string, string> = { 'X-Visitor-Id': visitorId() }
  const key = localStorage.getItem(API_KEY_STORAGE)
  if (key) headers.Authorization = `Bearer ${key}`
  return headers
}

/** An API error with the server's own message (e.g. a daily limit). */
export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${BASE_URL}${path}`, {
    cache: 'no-store',
    ...init,
    headers: { ...(init.body ? { 'Content-Type': 'application/json' } : {}), ...authHeaders(), ...init.headers },
  })
  if (!res.ok) {
    const text = await res.text()
    let detail = text
    try {
      const parsed = JSON.parse(text)
      if (typeof parsed.detail === 'string') detail = parsed.detail
    } catch {
      // not JSON: keep the text
    }
    throw new ApiError(res.status, res.status === 429 ? detail : `Request failed (${res.status}): ${detail}`)
  }
  return res.json() as Promise<T>
}

export function submitIncident(data: IncidentRequest): Promise<IncidentResponse> {
  return request('/incidents/analyze', { method: 'POST', body: JSON.stringify(data) })
}

export async function getServiceGraph(serviceName: string): Promise<ServiceGraph> {
  try {
    return await request(`/graph/${encodeURIComponent(serviceName)}`)
  } catch {
    return { depends_on: [], depended_on_by: [] }
  }
}

export function listIncidents(limit = 20): Promise<IncidentListItem[]> {
  return request(`/incidents?limit=${limit}`)
}

export function getIncident(id: string): Promise<AnalysisResult> {
  return request(`/incidents/${id}`)
}

export function getQuota(): Promise<Quota> {
  return request('/incidents/quota')
}

export function setFeatured(id: string, featured: boolean): Promise<AnalysisResult> {
  return request(`/incidents/${id}/featured`, { method: 'POST', body: JSON.stringify({ featured }) })
}

export function getDocument(docId: string): Promise<DocumentOut> {
  return request(`/documents/${encodeURIComponent(docId)}`)
}

export function listSamples(): Promise<SampleIncident[]> {
  return request('/samples')
}

export function sendFeedback(incidentId: string, body: FeedbackRequest): Promise<FeedbackItem[]> {
  return request(`/incidents/${incidentId}/feedback`, { method: 'POST', body: JSON.stringify(body) })
}
