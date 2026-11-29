export type Severity = 'critical' | 'high' | 'medium' | 'low'
export type AnalysisStatus = 'queued' | 'processing' | 'complete' | 'failed'

export interface IncidentRequest {
  title: string
  description: string
  service: string
  severity: Severity
  started_at: string
  resolved_at?: string
  logs?: string
  metrics?: Record<string, unknown>
  labels?: Record<string, string>
}

export interface IncidentResponse {
  incident_id: string
  status: AnalysisStatus
  created_at: string
  message: string
}

/** Where a piece of evidence came from. */
export interface EvidenceRef {
  kind: 'log' | 'metric' | 'title' | 'description' | 'graph' | 'document'
  line?: number | null
  key?: string | null
  doc_id?: string | null
}

export interface RootCause {
  description: string
  confidence: number
  evidence: string[]
  /** Aligned with `evidence`; null where no source matched. */
  evidence_refs: (EvidenceRef | null)[]
}

export type StepName = 'triage' | 'retrieval' | 'rca' | 'remediation'
export type StepStatus = 'pending' | 'running' | 'done' | 'failed'

export interface StepProgress {
  step: StepName
  status: StepStatus
  started_at?: string | null
  finished_at?: string | null
  detail?: string | null
}

export interface RetrievedDoc {
  doc_id: string
  title: string
  source: string
  score?: number | null
  reranked?: boolean | null
}

export interface JobInfo {
  status: 'queued' | 'running' | 'done' | 'failed'
  attempts: number
  max_attempts: number
  last_error?: string | null
}

export type FeedbackTarget = 'overall' | 'root_cause' | 'remediation'
export type Rating = 'up' | 'down'

export interface FeedbackItem {
  target: FeedbackTarget
  index: number
  rating: Rating
  comment?: string | null
}

export interface FeedbackRequest {
  target: FeedbackTarget
  index?: number
  rating: Rating | 'clear'
  comment?: string
}

export interface IncidentListItem {
  incident_id: string
  title: string
  service: string
  severity: Severity
  status: AnalysisStatus
  created_at: string
  completed_at?: string
  featured?: boolean
}

export interface AnalysisResult {
  incident_id: string
  status: AnalysisStatus
  created_at: string
  completed_at?: string
  title: string
  description: string
  service: string
  severity?: Severity | null
  logs?: string | null
  metrics?: Record<string, unknown> | null
  root_causes: RootCause[]
  contributing_factors: string[]
  remediation_steps: string[]
  summary?: string
  runbooks_referenced: string[]
  model_used?: string
  retrieved_docs: RetrievedDoc[]
  progress: StepProgress[]
  job?: JobInfo | null
  feedback: FeedbackItem[]
  featured: boolean
  /** The caller submitted it (or is the owner), so may vote on it. */
  can_give_feedback: boolean
}

export interface DocumentOut {
  doc_id: string
  title: string
  source: string
  content: string
  metadata: Record<string, unknown>
}

export interface SampleIncident {
  name: string
  title: string
  description: string
  service: string
  severity: Severity
  logs?: string | null
  metrics?: Record<string, unknown> | null
}

export interface GraphNode {
  name: string
  dep_type: string
}

export interface ServiceGraph {
  depends_on: GraphNode[]
  depended_on_by: GraphNode[]
}

/** Analyses the caller may still start today; null means no limit (the owner). */
export interface Quota {
  owner: boolean
  public_mode: boolean
  remaining_for_you: number | null
  remaining_today: number | null
  limit_per_visitor: number | null
  limit_total: number | null
}
