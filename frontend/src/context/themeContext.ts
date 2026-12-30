import { createContext, useContext } from 'react'
import type { ThemeMode } from '../api/settings'

export interface ThemeContextValue {
  mode: ThemeMode
  isDark: boolean
  setTheme: (nextMode: ThemeMode) => Promise<boolean>
  toggleTheme: () => Promise<boolean>
}

export const ThemeContext = createContext<ThemeContextValue | null>(null)

export function useThemeMode(): ThemeContextValue {
  const ctx = useContext(ThemeContext)
  if (!ctx) {
    throw new Error('useThemeMode must be used within ThemeProvider')
  }
  return ctx
}
