import { apiRequest } from './client'
import type { AssetItem } from './assets'
import type { AssetRole, VlmStatus } from './entities'
import type { IndexStatus } from './games'

export type SearchMode = 'all' | 'lore' | 'entities' | 'assets'

export interface SearchRequestPayload {
  query: string
  mode?: SearchMode
  topK?: number
  entityId?: string | null
  assetRole?: AssetRole | null
  tags?: string[]
  vlmStatus?: VlmStatus | null
  useRerank?: boolean | null
}

export interface AssetSearchHit {
  asset: AssetItem
  score: number
  distance: number
}

export interface SearchMeta {
  usedRerank: boolean
  embeddingMismatch: boolean
  indexStatus: IndexStatus
  embeddingModel: string | null
  embeddingDim: number | null
  globalEmbeddingDim: number | null
  indexedAssetCount: number
  totalAssetCount: number
  warning: string | null
}

export interface SearchResponse {
  query: string
  mode: SearchMode
  lore: unknown[]
  entities: unknown[]
  assets: AssetSearchHit[]
  meta: SearchMeta
}

export function searchGame(
  gameId: string,
  payload: SearchRequestPayload,
  signal?: AbortSignal,
): Promise<SearchResponse> {
  return apiRequest<SearchResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/search`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal,
    },
  )
}
