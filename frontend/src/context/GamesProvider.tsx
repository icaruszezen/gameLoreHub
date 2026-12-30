import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import { ApiError } from '../api/client'
import {
  createGame as apiCreateGame,
  deleteGame as apiDeleteGame,
  listGames,
  updateGame as apiUpdateGame,
  type GameCreatePayload,
  type GameItem,
  type GameUpdatePayload,
} from '../api/games'
import { GamesContext, type GamesContextValue } from './gamesContext'

const LAST_GAME_STORAGE_KEY = 'glh.lastGameId'

function readStoredGameId(): string | null {
  try {
    const raw = window.localStorage.getItem(LAST_GAME_STORAGE_KEY)
    return raw && raw.trim().length > 0 ? raw : null
  } catch {
    return null
  }
}

function writeStoredGameId(gameId: string | null): void {
  try {
    if (gameId) {
      window.localStorage.setItem(LAST_GAME_STORAGE_KEY, gameId)
    } else {
      window.localStorage.removeItem(LAST_GAME_STORAGE_KEY)
    }
  } catch {
    // Ignore storage quota or restricted-mode errors.
  }
}

function toApiError(err: unknown): ApiError {
  if (err instanceof ApiError) {
    return err
  }
  return new ApiError({
    status: 0,
    code: 'UNKNOWN_ERROR',
    message: err instanceof Error ? err.message : '加载游戏项目列表失败',
  })
}

export function GamesProvider({ children }: { children: ReactNode }) {
  const [games, setGames] = useState<GameItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<ApiError | null>(null)
  const [lastActiveGameId, setLastActiveGameId] = useState<string | null>(() =>
    readStoredGameId(),
  )

  const reconcileLastActive = useCallback((items: GameItem[]) => {
    setLastActiveGameId((prev) => {
      if (prev && items.some((item) => item.id === prev)) {
        return prev
      }
      const next = items[0]?.id ?? null
      writeStoredGameId(next)
      return next
    })
  }, [])

  const rememberGame = useCallback((gameId: string | null) => {
    setLastActiveGameId(gameId)
    writeStoredGameId(gameId)
  }, [])

  const refreshGames = useCallback(async () => {
    setLoading(true)
    try {
      const response = await listGames()
      setGames(response.items)
      setError(null)
      reconcileLastActive(response.items)
    } catch (err: unknown) {
      setError(toApiError(err))
    } finally {
      setLoading(false)
    }
  }, [reconcileLastActive])

  useEffect(() => {
    const controller = new AbortController()
    let active = true

    listGames(controller.signal)
      .then((response) => {
        if (!active) return
        setGames(response.items)
        setError(null)
        reconcileLastActive(response.items)
        setLoading(false)
      })
      .catch((err: unknown) => {
        if (!active || (err instanceof DOMException && err.name === 'AbortError')) {
          return
        }
        setError(toApiError(err))
        setLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [reconcileLastActive])

  const createGame = useCallback(async (payload: GameCreatePayload): Promise<GameItem> => {
    const created = await apiCreateGame(payload)
    setGames((prev) => [created, ...prev.filter((item) => item.id !== created.id)])
    setError(null)
    rememberGame(created.id)
    return created
  }, [rememberGame])

  const updateGame = useCallback(
    async (gameId: string, payload: GameUpdatePayload): Promise<GameItem> => {
      const updated = await apiUpdateGame(gameId, payload)
      setGames((prev) => prev.map((item) => (item.id === gameId ? updated : item)))
      return updated
    },
    [],
  )

  const deleteGame = useCallback(
    async (gameId: string): Promise<void> => {
      await apiDeleteGame(gameId)
      setGames((prev) => {
        const remaining = prev.filter((item) => item.id !== gameId)
        reconcileLastActive(remaining)
        return remaining
      })
    },
    [reconcileLastActive],
  )

  const value = useMemo<GamesContextValue>(
    () => ({
      games,
      loading,
      error,
      lastActiveGameId,
      rememberGame,
      refreshGames,
      createGame,
      updateGame,
      deleteGame,
    }),
    [
      games,
      loading,
      error,
      lastActiveGameId,
      rememberGame,
      refreshGames,
      createGame,
      updateGame,
      deleteGame,
    ],
  )

  return <GamesContext.Provider value={value}>{children}</GamesContext.Provider>
}
