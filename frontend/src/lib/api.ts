import type {
  AnalysisResult,
  DocumentOut,
  FeedbackItem,
  FeedbackRequest,
  IncidentListItem,
  IncidentRequest,
  IncidentResponse,
  SampleIncident,
  ServiceGraph,
} from '@/types/incident'

const BASE_URL = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000'

function authHeaders(): Record<string, string> {
  if (typeof window === 'undefined') return {}
  const key = localStorage.getItem('rootcause_api_key')
  return key ? { Authorization: `Bearer ${key}` } : {}
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${BASE_URL}${path}`, {
    cache: 'no-store',
    ...init,
    headers: { ...(init.body ? { 'Content-Type': 'application/json' } : {}), ...authHeaders(), ...init.headers },
  })
  if (!res.ok) {
    const text = await res.text()
    throw new Error(`Request failed (${res.status}): ${text}`)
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
  return request(`/incidents/?limit=${limit}`)
}

export function getIncident(id: string): Promise<AnalysisResult> {
  return request(`/incidents/${id}`)
}

export function getDocument(docId: string): Promise<DocumentOut> {
  return request(`/documents/${encodeURIComponent(docId)}`)
}

export function listSamples(): Promise<SampleIncident[]> {
  return request('/samples/')
}

export function sendFeedback(incidentId: string, body: FeedbackRequest): Promise<FeedbackItem[]> {
  return request(`/incidents/${incidentId}/feedback`, { method: 'POST', body: JSON.stringify(body) })
}
