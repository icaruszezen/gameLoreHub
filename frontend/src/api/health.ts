import { apiRequest } from './client'

export interface HealthResponse {
  status: string
  app: string
  version: string
  environment: string
  frontendDistReady: boolean
  mcpReady: boolean
  mcpPath: string
  timestamp: string
}

export function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return apiRequest<HealthResponse>('/api/v1/health', { signal })
}
