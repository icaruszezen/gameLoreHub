import { apiRequest } from './client'

export type JobType = 'doc_ingest' | 'vlm_batch' | 'rebuild_vectors'
export type JobStatus = 'queued' | 'running' | 'done' | 'error' | 'cancelled'

export interface JobItemError {
  assetId: string | null
  documentId: string | null
  label: string
  error: string
}

export interface JobItem {
  id: string
  type: JobType
  status: JobStatus
  total: number
  done: number
  failed: number
  processed: number
  progress: number
  message: string
  errorLog: string
  errors: JobItemError[]
  failedAssetIds: string[]
  failedDocumentIds: string[]
  createdAt: string
  updatedAt: string
}

export interface JobListResponse {
  items: JobItem[]
  total: number
  activeCount: number
}

export interface VlmBatchPayload {
  assetIds?: string[]
  force?: boolean
  overwriteManual?: boolean
  onlyFailed?: boolean
}

export interface VlmBatchResponse {
  jobId: string | null
  job: JobItem | null
  queuedCount: number
  queuedAssetIds: string[]
  skippedDoneCount: number
  skippedProtectedCount: number
  skippedInProgressCount: number
  missingAssetIds: string[]
  message: string
}

export interface ReindexResponse {
  jobId: string
  job: JobItem
}

export interface ListJobsQuery {
  type?: JobType
  status?: JobStatus
  limit?: number
}

export const JOB_TYPE_LABELS: Record<JobType, string> = {
  doc_ingest: '文档解析与索引',
  vlm_batch: '批量语义打标（VLM）',
  rebuild_vectors: '重建全库向量索引',
}

export const JOB_STATUS_LABELS: Record<JobStatus, string> = {
  queued: '排队中',
  running: '执行中',
  done: '已完成',
  error: '失败',
  cancelled: '已取消',
}

export function isJobActive(status: JobStatus): boolean {
  return status === 'queued' || status === 'running'
}

export function listJobs(
  gameId: string,
  query?: ListJobsQuery,
  signal?: AbortSignal,
): Promise<JobListResponse> {
  const params = new URLSearchParams()
  if (query?.type) params.set('type', query.type)
  if (query?.status) params.set('status', query.status)
  if (query?.limit) params.set('limit', String(query.limit))
  const suffix = params.toString() ? `?${params.toString()}` : ''
  return apiRequest<JobListResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/jobs${suffix}`,
    { signal },
  )
}

export function getJob(
  gameId: string,
  jobId: string,
  signal?: AbortSignal,
): Promise<JobItem> {
  return apiRequest<JobItem>(
    `/api/v1/games/${encodeURIComponent(gameId)}/jobs/${encodeURIComponent(jobId)}`,
    { signal },
  )
}

export function cancelJob(gameId: string, jobId: string): Promise<JobItem> {
  return apiRequest<JobItem>(
    `/api/v1/games/${encodeURIComponent(gameId)}/jobs/${encodeURIComponent(jobId)}/cancel`,
    { method: 'POST' },
  )
}

export function triggerVlmBatch(
  gameId: string,
  payload: VlmBatchPayload,
): Promise<VlmBatchResponse> {
  return apiRequest<VlmBatchResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/assets/vlm-batch`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}

export function triggerReindex(gameId: string): Promise<ReindexResponse> {
  return apiRequest<ReindexResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/reindex`,
    { method: 'POST' },
  )
}
