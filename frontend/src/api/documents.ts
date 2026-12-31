import { apiRequest } from './client'
import type { VectorSyncResult } from './assets'
import type { DeleteResultResponse, IndexStatus } from './games'
import type { JobItem } from './jobs'

export type DocumentCategory =
  | 'worldview'
  | 'main_story'
  | 'side_quest'
  | 'dialogue'
  | 'wiki'
  | 'other'

export type DocumentFormat = 'md' | 'txt' | 'pdf' | 'docx' | 'json'
export type DocumentStatus = 'pending' | 'indexing' | 'ready' | 'error'
export type ChunkEmbeddingStatus = 'pending' | 'ready' | 'error'
export type DocumentUploadItemStatus = 'queued' | 'duplicate' | 'failed'

export interface FolderTreeNode {
  name: string
  path: string
  count: number
  directCount: number
  children: FolderTreeNode[]
}

export const DOCUMENT_CATEGORY_LIST: readonly DocumentCategory[] = [
  'worldview',
  'main_story',
  'side_quest',
  'dialogue',
  'wiki',
  'other',
] as const

export const DOCUMENT_CATEGORY_LABELS: Record<DocumentCategory, string> = {
  worldview: '世界观设定',
  main_story: '主线剧情',
  side_quest: '支线任务',
  dialogue: '对话脚本',
  wiki: '百科词条',
  other: '其他文档',
}

export const DOCUMENT_FORMAT_LABELS: Record<DocumentFormat, string> = {
  md: 'MD',
  txt: 'TXT',
  pdf: 'PDF',
  docx: 'DOCX',
  json: 'JSON',
}

export const DOCUMENT_STATUS_LABELS: Record<DocumentStatus, string> = {
  pending: '待解析',
  indexing: '解析中',
  ready: '已就绪',
  error: '解析失败',
}

export const CHUNK_EMBEDDING_STATUS_LABELS: Record<ChunkEmbeddingStatus, string> = {
  pending: '待向量化',
  ready: '已索引',
  error: '索引失败',
}

export const ACCEPTED_DOCUMENT_EXTENSIONS =
  '.md,.markdown,.txt,.pdf,.docx,.json,text/markdown,text/plain,application/pdf,application/json,application/vnd.openxmlformats-officedocument.wordprocessingml.document'

export const DEFAULT_CHUNK_SIZE = 600
export const DEFAULT_CHUNK_OVERLAP = 80
export const DEFAULT_MIN_CHUNK_SIZE = 120
export const MAX_UPLOAD_DOCUMENTS_PER_BATCH = 100

export interface JsonMappingPayload {
  itemsPath?: string
  titleField?: string
  contentField?: string
  headingField?: string
  extraFields?: string[]
}

export interface DocumentItem {
  id: string
  title: string
  category: DocumentCategory
  folderPath: string
  sourceFilename: string
  sourceFormat: DocumentFormat
  rawPath: string
  fileSize: number
  contentSha256: string | null
  chunkCount: number
  manualEditedCount: number
  status: DocumentStatus
  errorMessage: string | null
  rawUrl: string
  refUri: string
  createdAt: string
  updatedAt: string
}

export interface DocumentDetail extends DocumentItem {
  originalText: string
  rawJsonText: string | null
  originalTextTruncated: boolean
  originalTextTotalLength: number
  headingPaths: string[]
}

export interface DocumentListResponse {
  items: DocumentItem[]
  total: number
  totalAll: number
  page: number
  pageSize: number
  categoryCounts: Record<DocumentCategory, number>
  statusCounts: Record<DocumentStatus, number>
  folderCounts: Record<string, number>
  folders: FolderTreeNode[]
  searchScope: string[]
  searchHint: string | null
  indexedChunkCount: number
  totalChunkCount: number
  pendingChunkCount: number
  errorChunkCount: number
  indexStatus: IndexStatus
  embeddingModel: string | null
  embeddingDim: number | null
  globalEmbeddingDim: number | null
}

export interface DocumentReparsePayload {
  overwriteManual?: boolean
  chunkSize?: number
  chunkOverlap?: number
  minChunkSize?: number
  jsonMapping?: JsonMappingPayload | null
}

export interface DocumentReparseResponse {
  documentId: string
  jobId: string
  job: JobItem
  overwroteManualCount: number
}

export interface ChunkCreatePayload {
  headingPath?: string
  content: string
  linkedEntityIds?: string[]
  afterChunkId?: string | null
}

export interface ChunkUpdatePayload {
  headingPath?: string
  content?: string
  linkedEntityIds?: string[]
}

export interface ChunkMutationResponse extends ChunkItem {
  vectorSync?: VectorSyncResult | null
}

export interface ChunkDeleteResponse extends DeleteResultResponse {
  documentId: string
  chunkCount: number
  manualEditedCount: number
}

export interface DocumentUploadItemResult {
  filename: string
  status: DocumentUploadItemStatus
  duplicate: boolean
  documentId: string | null
  sourceFormat: DocumentFormat | null
  message: string
  errorCode: string | null
  document: DocumentItem | null
}

export interface DocumentUploadResponse {
  items: DocumentUploadItemResult[]
  totalCount: number
  queuedCount: number
  duplicateCount: number
  failedCount: number
  jobId: string | null
  job: JobItem | null
}

export interface ChunkItem {
  id: string
  documentId: string
  seqIndex: number
  headingPath: string
  content: string
  charCount: number
  tokenEstimate: number
  linkedEntityIds: string[]
  referencedAssetIds: string[]
  isManualEdited: boolean
  embeddingStatus: ChunkEmbeddingStatus
  updatedAt: string
}

export interface ChunkListResponse {
  documentId: string
  items: ChunkItem[]
  total: number
  page: number
  pageSize: number
  totalAll: number
  manualEditedCount: number
  availableHeadingPaths: string[]
}

export interface DocumentListQuery {
  category?: DocumentCategory | null
  status?: DocumentStatus | null
  folderPath?: string | null
  recursive?: boolean
  q?: string | null
  page?: number
  pageSize?: number
}

export interface DocumentUploadOptions {
  files: File[]
  category: DocumentCategory
  folderPath?: string
  extractFolderFromPath?: boolean
  jsonMapping?: JsonMappingPayload | null
  chunkSize?: number
  chunkOverlap?: number
  minChunkSize?: number
}

export interface DocumentUpdatePayload {
  title?: string
  category?: DocumentCategory
  folderPath?: string
}

export interface ChunkListQuery {
  q?: string | null
  headingPath?: string | null
  page?: number
  pageSize?: number
}

export function listDocuments(
  gameId: string,
  query?: DocumentListQuery,
  signal?: AbortSignal,
): Promise<DocumentListResponse> {
  const params = new URLSearchParams()
  if (query?.category) params.set('category', query.category)
  if (query?.status) params.set('status', query.status)
  if (query?.folderPath !== undefined && query.folderPath !== null) {
    params.set('folderPath', query.folderPath)
  }
  if (query?.recursive !== undefined) {
    params.set('recursive', String(query.recursive))
  }
  if (query?.q && query.q.trim().length > 0) params.set('q', query.q.trim())
  if (query?.page && query.page > 1) params.set('page', String(query.page))
  if (query?.pageSize) params.set('pageSize', String(query.pageSize))
  const suffix = params.toString() ? `?${params.toString()}` : ''
  return apiRequest<DocumentListResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/documents${suffix}`,
    { signal },
  )
}

export function getDocument(
  gameId: string,
  docId: string,
  signal?: AbortSignal,
): Promise<DocumentDetail> {
  return apiRequest<DocumentDetail>(
    `/api/v1/games/${encodeURIComponent(gameId)}/documents/${encodeURIComponent(docId)}`,
    { signal },
  )
}

export function uploadDocuments(
  gameId: string,
  options: DocumentUploadOptions,
): Promise<DocumentUploadResponse> {
  const formData = new FormData()
  for (const file of options.files) {
    formData.append('files', file)
  }
  formData.append('category', options.category)
  if (options.folderPath !== undefined && options.folderPath.trim().length > 0) {
    formData.append('folderPath', options.folderPath.trim())
  }
  if (options.extractFolderFromPath) {
    formData.append('extractFolderFromPath', 'true')
  }
  if (options.jsonMapping) {
    const cleaned: JsonMappingPayload = {}
    if (options.jsonMapping.itemsPath?.trim()) {
      cleaned.itemsPath = options.jsonMapping.itemsPath.trim()
    }
    if (options.jsonMapping.titleField?.trim()) {
      cleaned.titleField = options.jsonMapping.titleField.trim()
    }
    if (options.jsonMapping.contentField?.trim()) {
      cleaned.contentField = options.jsonMapping.contentField.trim()
    }
    if (options.jsonMapping.headingField?.trim()) {
      cleaned.headingField = options.jsonMapping.headingField.trim()
    }
    if (options.jsonMapping.extraFields && options.jsonMapping.extraFields.length > 0) {
      cleaned.extraFields = options.jsonMapping.extraFields
        .map((item) => item.trim())
        .filter(Boolean)
    }
    if (Object.keys(cleaned).length > 0) {
      formData.append('jsonMapping', JSON.stringify(cleaned))
    }
  }
  if (options.chunkSize !== undefined) {
    formData.append('chunkSize', String(options.chunkSize))
  }
  if (options.chunkOverlap !== undefined) {
    formData.append('chunkOverlap', String(options.chunkOverlap))
  }
  if (options.minChunkSize !== undefined) {
    formData.append('minChunkSize', String(options.minChunkSize))
  }
  return apiRequest<DocumentUploadResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/documents/upload`,
    {
      method: 'POST',
      body: formData,
    },
  )
}

export function updateDocument(
  gameId: string,
  docId: string,
  payload: DocumentUpdatePayload,
): Promise<DocumentDetail> {
  return apiRequest<DocumentDetail>(
    `/api/v1/games/${encodeURIComponent(gameId)}/documents/${encodeURIComponent(docId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}

export function deleteDocument(
  gameId: string,
  docId: string,
): Promise<DeleteResultResponse> {
  return apiRequest<DeleteResultResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/documents/${encodeURIComponent(docId)}`,
    { method: 'DELETE' },
  )
}

export function listDocumentChunks(
  gameId: string,
  docId: string,
  query?: ChunkListQuery,
  signal?: AbortSignal,
): Promise<ChunkListResponse> {
  const params = new URLSearchParams()
  if (query?.q && query.q.trim().length > 0) params.set('q', query.q.trim())
  if (query?.headingPath && query.headingPath.trim().length > 0) {
    params.set('headingPath', query.headingPath.trim())
  }
  if (query?.page && query.page > 1) params.set('page', String(query.page))
  if (query?.pageSize) params.set('pageSize', String(query.pageSize))
  const suffix = params.toString() ? `?${params.toString()}` : ''
  return apiRequest<ChunkListResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/documents/${encodeURIComponent(docId)}/chunks${suffix}`,
    { signal },
  )
}

export function reparseDocument(
  gameId: string,
  docId: string,
  payload: DocumentReparsePayload = {},
): Promise<DocumentReparseResponse> {
  return apiRequest<DocumentReparseResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/documents/${encodeURIComponent(docId)}/reparse`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}

export function createDocumentChunk(
  gameId: string,
  docId: string,
  payload: ChunkCreatePayload,
): Promise<ChunkMutationResponse> {
  return apiRequest<ChunkMutationResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/documents/${encodeURIComponent(docId)}/chunks`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}

export function updateChunk(
  gameId: string,
  chunkId: string,
  payload: ChunkUpdatePayload,
): Promise<ChunkMutationResponse> {
  return apiRequest<ChunkMutationResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/chunks/${encodeURIComponent(chunkId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}

export function deleteChunk(
  gameId: string,
  chunkId: string,
): Promise<ChunkDeleteResponse> {
  return apiRequest<ChunkDeleteResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/chunks/${encodeURIComponent(chunkId)}`,
    { method: 'DELETE' },
  )
}

export function isJsonFilename(filename: string): boolean {
  return filename.trim().toLowerCase().endsWith('.json')
}
