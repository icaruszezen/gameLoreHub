import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { getPreferences, updatePreferences, type ThemeMode } from '../api/settings'
import { ThemeContext, type ThemeContextValue } from './themeContext'

const THEME_STORAGE_KEY = 'glh.theme'

function readStoredTheme(): ThemeMode {
  try {
    const raw = window.localStorage.getItem(THEME_STORAGE_KEY)
    return raw === 'dark' ? 'dark' : 'light'
  } catch {
    return 'light'
  }
}

function writeStoredTheme(mode: ThemeMode): void {
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, mode)
  } catch {
    // Ignore storage quota or restricted-mode errors.
  }
}

function applyThemeToDocument(mode: ThemeMode): void {
  document.documentElement.setAttribute('data-theme', mode)
  document.documentElement.style.colorScheme = mode
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [mode, setMode] = useState<ThemeMode>(() => readStoredTheme())
  const userToggledRef = useRef(false)

  useEffect(() => {
    applyThemeToDocument(mode)
  }, [mode])

  useEffect(() => {
    const controller = new AbortController()
    let active = true

    getPreferences(controller.signal)
      .then((prefs) => {
        if (!active || userToggledRef.current) return
        setMode(prefs.theme)
        writeStoredTheme(prefs.theme)
        applyThemeToDocument(prefs.theme)
      })
      .catch(() => {
        // Keep localStorage fallback silently on initial boot if backend is unreachable.
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [])

  const setTheme = useCallback(async (nextMode: ThemeMode): Promise<boolean> => {
    userToggledRef.current = true
    setMode(nextMode)
    writeStoredTheme(nextMode)
    applyThemeToDocument(nextMode)
    try {
      await updatePreferences(nextMode)
      return true
    } catch {
      return false
    }
  }, [])

  const toggleTheme = useCallback((): Promise<boolean> => {
    return setTheme(mode === 'dark' ? 'light' : 'dark')
  }, [mode, setTheme])

  const value = useMemo<ThemeContextValue>(
    () => ({
      mode,
      isDark: mode === 'dark',
      setTheme,
      toggleTheme,
    }),
    [mode, setTheme, toggleTheme],
  )

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>
}
