import { apiRequest } from './client'
import {
  EMBEDDING_PROTOCOL_LABELS,
  type EmbeddingProtocol,
} from './settings'

export type IndexStatus = 'ready' | 'uninitialized' | 'dim_mismatch' | 'missing'
export type IndexMismatchReason = 'dim' | 'model' | 'protocol'

export interface GameStats {
  entityCount: number
  documentCount: number
  chunkCount: number
  assetCount: number
  storageReady: boolean
  indexStatus: IndexStatus
  indexMismatchReason?: IndexMismatchReason | null
  embeddingModel: string | null
  embeddingProtocol?: EmbeddingProtocol | null
  embeddingDim: number | null
  globalEmbeddingDim: number | null
  globalEmbeddingModel?: string | null
  globalEmbeddingProtocol?: EmbeddingProtocol | null
}

export function formatIndexMismatchTitle(stats: GameStats): string {
  if (stats.indexMismatchReason === 'protocol') {
    const fromLabel = stats.embeddingProtocol
      ? EMBEDDING_PROTOCOL_LABELS[stats.embeddingProtocol]
      : '旧协议'
    const toLabel = stats.globalEmbeddingProtocol
      ? EMBEDDING_PROTOCOL_LABELS[stats.globalEmbeddingProtocol]
      : '新协议'
    return `向量索引协议已变更（${fromLabel} → ${toLabel}）`
  }
  if (stats.indexMismatchReason === 'model') {
    return `向量索引模型已变更（${stats.embeddingModel ?? '旧模型'} → ${stats.globalEmbeddingModel ?? '新模型'}）`
  }
  return `向量索引维度不匹配（当前游戏 ${stats.embeddingDim ?? '?'} 维 / 全局配置 ${stats.globalEmbeddingDim ?? '?'} 维）`
}

export function formatIndexMismatchTag(stats: GameStats): string {
  if (stats.indexMismatchReason === 'protocol') {
    const fromLabel = stats.embeddingProtocol === 'vllm_multimodal' ? '多模态' : '纯文本'
    const toLabel = stats.globalEmbeddingProtocol === 'vllm_multimodal' ? '多模态' : '纯文本'
    return `协议 ${fromLabel} → ${toLabel}`
  }
  if (stats.indexMismatchReason === 'model') {
    return `${stats.embeddingModel ?? '?'} → ${stats.globalEmbeddingModel ?? '?'}`
  }
  return `${stats.embeddingDim ?? '?'} 维 → ${stats.globalEmbeddingDim ?? '?'} 维`
}

export interface GameItem {
  id: string
  slug: string | null
  name: string
  description: string
  artStyleAnchor: string
  coverAssetId: string | null
  createdAt: string
  updatedAt: string
  stats: GameStats
}

export interface GameListResponse {
  items: GameItem[]
  total: number
}

export interface GameCreatePayload {
  name: string
  slug?: string | null
  description?: string
  artStyleAnchor?: string
}

export interface GameUpdatePayload {
  name?: string
  slug?: string | null
  description?: string
  artStyleAnchor?: string
  coverAssetId?: string | null
}

export interface DeleteResultResponse {
  deleted: boolean
  id: string
}

export const GAME_SLUG_PATTERN = /^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$/

export function listGames(signal?: AbortSignal): Promise<GameListResponse> {
  return apiRequest<GameListResponse>('/api/v1/games', { signal })
}

export function getGame(gameId: string, signal?: AbortSignal): Promise<GameItem> {
  return apiRequest<GameItem>(`/api/v1/games/${encodeURIComponent(gameId)}`, { signal })
}

export function createGame(payload: GameCreatePayload): Promise<GameItem> {
  return apiRequest<GameItem>('/api/v1/games', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
}

export function updateGame(gameId: string, payload: GameUpdatePayload): Promise<GameItem> {
  return apiRequest<GameItem>(`/api/v1/games/${encodeURIComponent(gameId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
}

export function deleteGame(gameId: string): Promise<DeleteResultResponse> {
  return apiRequest<DeleteResultResponse>(`/api/v1/games/${encodeURIComponent(gameId)}`, {
    method: 'DELETE',
  })
}

export function getAssetThumbUrl(gameId: string, assetId: string): string {
  return `/api/v1/games/${encodeURIComponent(gameId)}/assets/${encodeURIComponent(assetId)}/thumb`
}
