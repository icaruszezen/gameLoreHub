export interface ApiErrorBody {
  code: string
  message: string
  details?: unknown
}

export interface ApiErrorEnvelope {
  error: ApiErrorBody
  requestId?: string
}

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: unknown
  readonly requestId: string | null

  constructor(params: {
    status: number
    code: string
    message: string
    details?: unknown
    requestId?: string | null
  }) {
    super(params.message)
    this.name = 'ApiError'
    this.status = params.status
    this.code = params.code
    this.details = params.details ?? null
    this.requestId = params.requestId ?? null
  }
}

function isApiErrorEnvelope(value: unknown): value is ApiErrorEnvelope {
  if (typeof value !== 'object' || value === null) {
    return false
  }
  const maybeEnvelope = value as Record<string, unknown>
  if (typeof maybeEnvelope.error !== 'object' || maybeEnvelope.error === null) {
    return false
  }
  const err = maybeEnvelope.error as Record<string, unknown>
  return typeof err.code === 'string' && typeof err.message === 'string'
}

export async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers)
  if (!headers.has('Accept')) {
    headers.set('Accept', 'application/json')
  }

  let response: Response
  try {
    response = await fetch(path, { ...init, headers })
  } catch (networkError) {
    const detail =
      networkError instanceof Error ? networkError.message : '无法连接后端服务'
    throw new ApiError({
      status: 0,
      code: 'NETWORK_ERROR',
      message: `网络请求失败：${detail}`,
    })
  }

  const headerRequestId = response.headers.get('X-Request-ID')
  const contentType = response.headers.get('Content-Type') ?? ''
  const isJson = contentType.includes('application/json')
  const payload: unknown = isJson ? await response.json() : await response.text()

  if (!response.ok) {
    if (isApiErrorEnvelope(payload)) {
      throw new ApiError({
        status: response.status,
        code: payload.error.code,
        message: payload.error.message,
        details: payload.error.details,
        requestId: payload.requestId ?? headerRequestId,
      })
    }

    throw new ApiError({
      status: response.status,
      code: `HTTP_${response.status}`,
      message:
        typeof payload === 'string' && payload.trim().length > 0
          ? payload
          : `请求失败（HTTP ${response.status}）`,
      requestId: headerRequestId,
    })
  }

  return payload as T
}
