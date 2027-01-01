import { apiRequest } from './client'

export type ThemeMode = 'light' | 'dark'
export type ModelTestTarget = 'embedding' | 'vlm' | 'rerank'
export type EmbeddingProtocol = 'openai_compatible' | 'vllm_multimodal'
export type RerankProtocol = 'standard' | 'vllm_multimodal'

export const EMBEDDING_PROTOCOL_LABELS: Record<EmbeddingProtocol, string> = {
  openai_compatible: 'OpenAI 兼容（纯文本）',
  vllm_multimodal: 'vLLM 多模态（messages）',
}

export const RERANK_PROTOCOL_LABELS: Record<RerankProtocol, string> = {
  standard: '标准纯文本重排',
  vllm_multimodal: 'vLLM 多模态图文重排',
}

export interface EmbeddingConfigResponse {
  protocol: EmbeddingProtocol
  baseUrl: string
  model: string
  dimensions: number | null
  concurrency: number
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
  protocol: RerankProtocol
  baseUrl: string
  model: string
  concurrency: number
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
  protocol?: EmbeddingProtocol
  baseUrl: string
  apiKey?: string | null
  model: string
  dimensions?: number | null
  concurrency?: number
}

export interface VlmConfigInput {
  baseUrl: string
  apiKey?: string | null
  model: string
  concurrency: number
}

export interface RerankConfigInput {
  enabled: boolean
  protocol?: RerankProtocol
  baseUrl: string
  apiKey?: string | null
  model: string
  concurrency?: number
}

export interface ModelSettingsUpdatePayload {
  embedding?: EmbeddingConfigInput
  vlm?: VlmConfigInput
  rerank?: RerankConfigInput
}

export interface ModelTestConfigOverride {
  protocol?: EmbeddingProtocol | RerankProtocol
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
