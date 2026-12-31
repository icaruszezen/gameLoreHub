import { apiRequest } from './client'
import type { AssetItem } from './assets'
import type { ChunkEmbeddingStatus, DocumentCategory } from './documents'
import type {
  AssetRole,
  EntityBoundAssetItem,
  EntityListItem,
  EntityRelationDetailItem,
  EntityType,
  VlmStatus,
} from './entities'
import type { IndexMismatchReason, IndexStatus } from './games'
import type { EmbeddingProtocol } from './settings'

export type SearchMode = 'all' | 'lore' | 'entities' | 'assets'

export type EntityMatchSource =
  | 'name'
  | 'alias'
  | 'faction'
  | 'visual_anchor'
  | 'summary'
  | 'personality_speech'
  | 'extra'
  | 'relation'
  | 'lore_link'
  | 'asset_link'
  | 'filter_focus'

export type AssetMatchMode = 'vector' | 'lexical'

export const SEARCH_MODE_LABELS: Record<SearchMode, string> = {
  all: '综合三栏',
  lore: '仅剧情切片',
  entities: '仅实体关系',
  assets: '仅视觉素材',
}

export const ENTITY_MATCH_SOURCE_LABELS: Record<EntityMatchSource, string> = {
  name: '名称命中',
  alias: '别名命中',
  faction: '阵营命中',
  visual_anchor: '视觉锚点',
  summary: '简介命中',
  personality_speech: '性格口癖',
  extra: '扩展属性',
  relation: '关系联查',
  lore_link: '剧情关联',
  asset_link: '素材关联',
  filter_focus: '聚焦实体',
}

export interface SearchRequestPayload {
  query: string
  mode?: SearchMode
  topK?: number
  category?: DocumentCategory | null
  documentId?: string | null
  entityId?: string | null
  entityType?: EntityType | null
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
  referencedAssetIds: string[]
  isManualEdited: boolean
  embeddingStatus: ChunkEmbeddingStatus
  updatedAt: string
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

export interface EntitySearchHit {
  entity: EntityListItem
  score: number
  matchSources: EntityMatchSource[]
  matchedTerms: string[]
  relations: EntityRelationDetailItem[]
  assets: EntityBoundAssetItem[]
}

export interface AssetSearchHit {
  asset: AssetItem
  score: number
  distance: number
  rerankScore?: number | null
  matchMode: AssetMatchMode
  matchedTerms: string[]
}

export interface SearchMeta {
  usedRerank: boolean
  usedAssetRerank?: boolean
  embeddingMismatch: boolean
  indexStatus: IndexStatus
  indexMismatchReason?: IndexMismatchReason | null
  embeddingModel: string | null
  embeddingProtocol?: EmbeddingProtocol | null
  embeddingDim: number | null
  globalEmbeddingDim: number | null
  globalEmbeddingModel?: string | null
  globalEmbeddingProtocol?: EmbeddingProtocol | null
  indexedAssetCount: number
  totalAssetCount: number
  indexedChunkCount: number
  totalChunkCount: number
  totalEntityCount: number
  usedVector: boolean
  usedFts: boolean
  degradedToFts: boolean
  usedAssetVector: boolean
  assetsDegradedToLexical: boolean
  loreWarning: string | null
  assetWarning: string | null
  warning: string | null
}

export interface SearchResponse {
  query: string
  mode: SearchMode
  lore: LoreSearchHit[]
  entities: EntitySearchHit[]
  assets: AssetSearchHit[]
  meta: SearchMeta
}

export interface ResolvedAssetReference {
  uri: string
  assetId: string
  originalName: string
  mimeType: string
  width: number
  height: number
  tags: string[]
  vlmCaption: string
  vlmCaptionSource: string
  thumbUrl: string
  fileUrl: string
}

export interface ResolvedEntityReference {
  uri: string
  entityId: string
  type: string
  name: string
  faction: string
  summary: string
  coverThumbUrl: string | null
}

export interface ResolvedDocumentReference {
  uri: string
  documentId: string
  title: string
  category: string
  folderPath: string
  chunkCount: number
}

export interface ReferenceResolveResponse {
  gameId: string
  uris: string[]
  assets: ResolvedAssetReference[]
  entities: ResolvedEntityReference[]
  documents: ResolvedDocumentReference[]
  missingUris: string[]
}

export function resolveReferences(
  gameId: string,
  payload: { text?: string; uris?: string[] },
  signal?: AbortSignal,
): Promise<ReferenceResolveResponse> {
  return apiRequest<ReferenceResolveResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/references/resolve`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal,
    },
  )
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
