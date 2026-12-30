import { createContext, useContext } from 'react'
import type { ApiError } from '../api/client'
import type {
  GameCreatePayload,
  GameItem,
  GameUpdatePayload,
} from '../api/games'

export interface GamesContextValue {
  games: GameItem[]
  loading: boolean
  error: ApiError | null
  lastActiveGameId: string | null
  rememberGame: (gameId: string | null) => void
  refreshGames: () => Promise<void>
  createGame: (payload: GameCreatePayload) => Promise<GameItem>
  updateGame: (gameId: string, payload: GameUpdatePayload) => Promise<GameItem>
  deleteGame: (gameId: string) => Promise<void>
}

export const GamesContext = createContext<GamesContextValue | null>(null)

export function useGames(): GamesContextValue {
  const ctx = useContext(GamesContext)
  if (!ctx) {
    throw new Error('useGames must be used within GamesProvider')
  }
  return ctx
}
