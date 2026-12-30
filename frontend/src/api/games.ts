import { apiRequest } from './client'

export type IndexStatus = 'ready' | 'uninitialized' | 'dim_mismatch' | 'missing'

export interface GameStats {
  entityCount: number
  documentCount: number
  chunkCount: number
  assetCount: number
  storageReady: boolean
  indexStatus: IndexStatus
  embeddingModel: string | null
  embeddingDim: number | null
  globalEmbeddingDim: number | null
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
