import { App as AntdApp, ConfigProvider } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { BrowserRouter, Navigate, Route, Routes, useParams } from 'react-router'
import { AppShell } from './components/AppShell'
import { GamesProvider } from './context/GamesProvider'
import { HeaderActionsProvider } from './context/HeaderActionsProvider'
import { ReindexProvider } from './context/ReindexProvider'
import { ThemeProvider } from './context/ThemeProvider'
import { useThemeMode } from './context/themeContext'
import { AssetsPage } from './pages/AssetsPage'
import { CharacterDetailPage } from './pages/CharacterDetailPage'
import { CharactersPage } from './pages/CharactersPage'
import { EntitiesPage } from './pages/EntitiesPage'
import { HomePage } from './pages/HomePage'
import { KnowledgePage } from './pages/KnowledgePage'
import { NotFoundPage } from './pages/NotFoundPage'
import { SearchPage } from './pages/SearchPage'
import { SettingsPage } from './pages/SettingsPage'
import { getEditorialTheme } from './theme/themeConfig'

function GameDefaultRedirect() {
  const { gameId } = useParams<{ gameId: string }>()
  if (!gameId) {
    return <Navigate to="/" replace />
  }
  return <Navigate to={`/games/${encodeURIComponent(gameId)}/characters`} replace />
}

function ThemedAppRoot() {
  const { mode } = useThemeMode()

  return (
    <ConfigProvider locale={zhCN} theme={getEditorialTheme(mode)}>
      <AntdApp>
        <BrowserRouter>
          <GamesProvider>
            <ReindexProvider>
              <HeaderActionsProvider>
                <Routes>
                  <Route element={<AppShell />}>
                    <Route path="/" element={<HomePage />} />
                    <Route path="/settings" element={<SettingsPage />} />
                    <Route path="/games/:gameId" element={<GameDefaultRedirect />} />
                    <Route
                      path="/games/:gameId/characters"
                      element={<CharactersPage />}
                    />
                    <Route
                      path="/games/:gameId/characters/:entityId"
                      element={<CharacterDetailPage />}
                    />
                    <Route
                      path="/games/:gameId/entities"
                      element={<EntitiesPage />}
                    />
                    <Route
                      path="/games/:gameId/knowledge"
                      element={<KnowledgePage />}
                    />
                    <Route
                      path="/games/:gameId/assets"
                      element={<AssetsPage />}
                    />
                    <Route
                      path="/games/:gameId/search"
                      element={<SearchPage />}
                    />
                    <Route path="*" element={<NotFoundPage />} />
                  </Route>
                </Routes>
              </HeaderActionsProvider>
            </ReindexProvider>
          </GamesProvider>
        </BrowserRouter>
      </AntdApp>
    </ConfigProvider>
  )
}

export function App() {
  return (
    <ThemeProvider>
      <ThemedAppRoot />
    </ThemeProvider>
  )
}

export default App
