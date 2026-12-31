import { apiRequest } from './client'
import type {
  AssetRole,
  EntitySummary,
  EntityType,
  VlmCaptionSource,
  VlmStatus,
} from './entities'
import type { DeleteResultResponse, IndexStatus } from './games'
import type { JobItem } from './jobs'

export const UNASSIGNED_ENTITY_FILTER = 'unassigned'

export const ASSET_ROLE_LIST: readonly AssetRole[] = [
  'default_portrait',
  'three_view',
  'battle_damaged',
  'expression',
  'scene_ref',
  'prop_ref',
  'cg_screenshot',
  'other',
] as const

export const VLM_STATUS_LIST: readonly VlmStatus[] = [
  'none',
  'queued',
  'running',
  'done',
  'error',
] as const

export const VLM_STATUS_LABELS: Record<VlmStatus, string> = {
  none: '未打标',
  queued: '排队中',
  running: '打标中',
  done: '已打标',
  error: '打标失败',
}

export const VLM_CAPTION_SOURCE_LABELS: Record<VlmCaptionSource, string> = {
  none: '无描述',
  vlm: 'VLM 生成',
  manual: '人工精修',
  imported: '外部导入',
}

export const MAX_UPLOAD_ASSETS_PER_BATCH = 100

export const ACCEPTED_IMAGE_EXTENSIONS =
  '.png,.jpg,.jpeg,.webp,.gif,.bmp,.tiff,.tif,image/png,image/jpeg,image/webp,image/gif,image/bmp,image/tiff'

export function getDefaultAssetRoleForEntityType(type: EntityType): AssetRole {
  switch (type) {
    case 'character':
      return 'default_portrait'
    case 'scene':
      return 'scene_ref'
    case 'prop':
      return 'prop_ref'
    case 'faction':
    case 'concept':
      return 'other'
  }
}

export function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  const kb = bytes / 1024
  if (kb < 1024) return `${kb.toFixed(kb >= 100 ? 0 : 1)} KB`
  const mb = kb / 1024
  return `${mb.toFixed(mb >= 100 ? 0 : 2)} MB`
}

export interface AssetEntityBindingItem {
  entityId: string
  assetRole: AssetRole
  note: string
  sortOrder: number
  createdAt: string
  isEntityCover: boolean
  entity: EntitySummary
}

export interface AssetEntityBindingInput {
  entityId: string
  assetRole: AssetRole
  note?: string
  sortOrder?: number
}

export interface AssetItem {
  id: string
  originalName: string
  storageName: string
  thumbName: string
  mimeType: string
  fileSize: number
  width: number
  height: number
  sha256: string
  tags: string[]
  vlmCaption: string
  vlmCaptionSource: VlmCaptionSource
  vlmStatus: VlmStatus
  vlmError: string | null
  thumbUrl: string
  fileUrl: string
  refUri: string
  isGameCover: boolean
  coverEntityIds: string[]
  entities: AssetEntityBindingItem[]
  createdAt: string
  updatedAt: string
}

export type VectorSyncStatus =
  | 'synced'
  | 'skipped'
  | 'unconfigured'
  | 'dim_mismatch'
  | 'error'

export interface VectorSyncResult {
  status: VectorSyncStatus
  message: string | null
  code: string | null
  indexedCount: number
  skippedCount: number
}

export interface AssetDetail extends AssetItem {
  vectorSync?: VectorSyncResult | null
}

export interface AssetListResponse {
  items: AssetItem[]
  total: number
  page: number
  pageSize: number
  totalAll: number
  unassignedCount: number
  vlmStatusCounts: Record<VlmStatus, number>
  availableTags: string[]
  indexedAssetCount: number
  indexableAssetCount: number
  indexStatus: IndexStatus
  embeddingDim: number | null
  globalEmbeddingDim: number | null
}

export interface AssetListQuery {
  entityId?: string | null
  assetRole?: AssetRole | null
  vlmStatus?: VlmStatus | null
  tag?: string | null
  q?: string | null
  page?: number
  pageSize?: number
}

export type UploadItemStatus = 'created' | 'duplicate' | 'failed'

export interface AssetUploadItemResult {
  filename: string
  status: UploadItemStatus
  duplicate: boolean
  bindingAdded: boolean
  message: string
  errorCode: string | null
  asset: AssetDetail | null
}

export interface AssetUploadResponse {
  items: AssetUploadItemResult[]
  totalCount: number
  createdCount: number
  duplicateCount: number
  failedCount: number
  vlmJobId?: string | null
  vlmJob?: JobItem | null
  vlmWarning?: string | null
  vectorSync?: VectorSyncResult | null
}

export interface AssetUploadOptions {
  files: File[]
  entityId?: string | null
  assetRole?: AssetRole | null
  note?: string
  tags?: string[]
  autoVlm?: boolean
}

export interface AssetUpdatePayload {
  originalName?: string
  tags?: string[]
  vlmCaption?: string
  captionSource?: 'manual' | 'imported' | 'vlm'
}

export interface AssetBatchEntitiesPayload {
  assetIds: string[]
  entityId: string
  assetRole: AssetRole
  note?: string
}

export interface AssetBatchEntitiesResponse {
  updatedCount: number
  addedBindingCount: number
  skippedCount: number
  missingAssetIds: string[]
  vectorSync?: VectorSyncResult | null
}

export interface AssetBatchTagsPayload {
  assetIds: string[]
  addTags?: string[]
  removeTags?: string[]
}

export interface AssetBatchTagsResponse {
  updatedCount: number
  missingAssetIds: string[]
  vectorSync?: VectorSyncResult | null
}

export interface AssetBatchDeletePayload {
  assetIds: string[]
}

export interface AssetBatchDeleteResponse {
  deletedCount: number
  deletedIds: string[]
  missingAssetIds: string[]
}

export function listAssets(
  gameId: string,
  query?: AssetListQuery,
  signal?: AbortSignal,
): Promise<AssetListResponse> {
  const params = new URLSearchParams()
  if (query?.entityId) {
    params.set('entityId', query.entityId)
  }
  if (query?.assetRole) {
    params.set('assetRole', query.assetRole)
  }
  if (query?.vlmStatus) {
    params.set('vlmStatus', query.vlmStatus)
  }
  if (query?.tag && query.tag.trim().length > 0) {
    params.set('tag', query.tag.trim())
  }
  if (query?.q && query.q.trim().length > 0) {
    params.set('q', query.q.trim())
  }
  if (query?.page && query.page > 1) {
    params.set('page', String(query.page))
  }
  if (query?.pageSize) {
    params.set('pageSize', String(query.pageSize))
  }
  const suffix = params.toString() ? `?${params.toString()}` : ''
  return apiRequest<AssetListResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/assets${suffix}`,
    { signal },
  )
}

export function getAsset(
  gameId: string,
  assetId: string,
  signal?: AbortSignal,
): Promise<AssetDetail> {
  return apiRequest<AssetDetail>(
    `/api/v1/games/${encodeURIComponent(gameId)}/assets/${encodeURIComponent(assetId)}`,
    { signal },
  )
}

export function uploadAssets(
  gameId: string,
  options: AssetUploadOptions,
): Promise<AssetUploadResponse> {
  const formData = new FormData()
  for (const file of options.files) {
    formData.append('files', file)
  }
  if (options.entityId) {
    formData.append('entityId', options.entityId)
  }
  if (options.assetRole) {
    formData.append('assetRole', options.assetRole)
  }
  if (options.note && options.note.trim().length > 0) {
    formData.append('note', options.note.trim())
  }
  if (options.tags && options.tags.length > 0) {
    formData.append('tags', JSON.stringify(options.tags))
  }
  if (options.autoVlm !== undefined) {
    formData.append('autoVlm', String(options.autoVlm))
  }
  return apiRequest<AssetUploadResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/assets/upload`,
    {
      method: 'POST',
      body: formData,
    },
  )
}

export function updateAsset(
  gameId: string,
  assetId: string,
  payload: AssetUpdatePayload,
): Promise<AssetDetail> {
  return apiRequest<AssetDetail>(
    `/api/v1/games/${encodeURIComponent(gameId)}/assets/${encodeURIComponent(assetId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}

export function replaceAssetEntities(
  gameId: string,
  assetId: string,
  bindings: AssetEntityBindingInput[],
): Promise<AssetDetail> {
  return apiRequest<AssetDetail>(
    `/api/v1/games/${encodeURIComponent(gameId)}/assets/${encodeURIComponent(assetId)}/entities`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bindings }),
    },
  )
}

export function deleteAsset(
  gameId: string,
  assetId: string,
): Promise<DeleteResultResponse> {
  return apiRequest<DeleteResultResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/assets/${encodeURIComponent(assetId)}`,
    { method: 'DELETE' },
  )
}

export function batchBindAssetEntities(
  gameId: string,
  payload: AssetBatchEntitiesPayload,
): Promise<AssetBatchEntitiesResponse> {
  return apiRequest<AssetBatchEntitiesResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/assets/batch-entities`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}

export function batchUpdateAssetTags(
  gameId: string,
  payload: AssetBatchTagsPayload,
): Promise<AssetBatchTagsResponse> {
  return apiRequest<AssetBatchTagsResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/assets/batch-tags`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}

export function batchDeleteAssets(
  gameId: string,
  payload: AssetBatchDeletePayload,
): Promise<AssetBatchDeleteResponse> {
  return apiRequest<AssetBatchDeleteResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/assets/batch-delete`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}
