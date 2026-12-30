import { apiRequest } from './client'
import type { AssetItem } from './assets'
import type { DocumentCategory } from './documents'
import type { AssetRole, VlmStatus } from './entities'
import type { IndexStatus } from './games'

export type SearchMode = 'all' | 'lore' | 'entities' | 'assets'

export interface SearchRequestPayload {
  query: string
  mode?: SearchMode
  topK?: number
  category?: DocumentCategory | null
  documentId?: string | null
  entityId?: string | null
  assetRole?: AssetRole | null
  tags?: string[]
  vlmStatus?: VlmStatus | null
  useRerank?: boolean | null
}

export interface LoreSearchHit {
  chunkId: string
  documentId: string
  documentTitle: string
  documentCategory: DocumentCategory
  seqIndex: number
  headingPath: string
  content: string
  charCount: number
  tokenEstimate: number
  linkedEntityIds: string[]
  isManualEdited: boolean
  score: number
  rrfScore: number
  rerankScore: number | null
  vectorRank: number | null
  vectorScore: number | null
  vectorDistance: number | null
  ftsRank: number | null
  ftsScore: number | null
  matchedTerms: string[]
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
  indexedChunkCount: number
  totalChunkCount: number
  usedVector: boolean
  usedFts: boolean
  degradedToFts: boolean
  warning: string | null
}

export interface SearchResponse {
  query: string
  mode: SearchMode
  lore: LoreSearchHit[]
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
