import { apiRequest } from './client'

export type ThemeMode = 'light' | 'dark'
export type ModelTestTarget = 'embedding' | 'vlm' | 'rerank'

export interface EmbeddingConfigResponse {
  baseUrl: string
  model: string
  dimensions: number | null
  apiKeyMasked: string
  hasApiKey: boolean
  isConfigured: boolean
}

export interface VlmConfigResponse {
  baseUrl: string
  model: string
  concurrency: number
  apiKeyMasked: string
  hasApiKey: boolean
  isConfigured: boolean
}

export interface RerankConfigResponse {
  enabled: boolean
  baseUrl: string
  model: string
  apiKeyMasked: string
  hasApiKey: boolean
  isConfigured: boolean
}

export interface ModelSettingsResponse {
  embedding: EmbeddingConfigResponse
  vlm: VlmConfigResponse
  rerank: RerankConfigResponse
  updatedAt: string | null
}

export interface EmbeddingConfigInput {
  baseUrl: string
  apiKey?: string | null
  model: string
  dimensions?: number | null
}

export interface VlmConfigInput {
  baseUrl: string
  apiKey?: string | null
  model: string
  concurrency: number
}

export interface RerankConfigInput {
  enabled: boolean
  baseUrl: string
  apiKey?: string | null
  model: string
}

export interface ModelSettingsUpdatePayload {
  embedding?: EmbeddingConfigInput
  vlm?: VlmConfigInput
  rerank?: RerankConfigInput
}

export interface ModelTestConfigOverride {
  baseUrl?: string
  apiKey?: string
  model?: string
  dimensions?: number | null
}

export interface ModelTestRequest {
  target: ModelTestTarget
  config?: ModelTestConfigOverride
}

export interface ModelTestResponse {
  target: ModelTestTarget
  ok: boolean
  latencyMs: number
  message: string
  model: string
  endpoint: string
  detectedDimensions: number | null
  upstreamStatus: number | null
  errorCode: string | null
}

export interface PreferencesResponse {
  theme: ThemeMode
  updatedAt: string | null
}

export function getModelSettings(signal?: AbortSignal): Promise<ModelSettingsResponse> {
  return apiRequest<ModelSettingsResponse>('/api/v1/settings/models', { signal })
}

export function updateModelSettings(
  payload: ModelSettingsUpdatePayload,
): Promise<ModelSettingsResponse> {
  return apiRequest<ModelSettingsResponse>('/api/v1/settings/models', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
}

export function testModelConnectivity(
  payload: ModelTestRequest,
): Promise<ModelTestResponse> {
  return apiRequest<ModelTestResponse>('/api/v1/settings/models/test', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
}

export function getPreferences(signal?: AbortSignal): Promise<PreferencesResponse> {
  return apiRequest<PreferencesResponse>('/api/v1/settings/preferences', { signal })
}

export function updatePreferences(theme: ThemeMode): Promise<PreferencesResponse> {
  return apiRequest<PreferencesResponse>('/api/v1/settings/preferences', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ theme }),
  })
}
