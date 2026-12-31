import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { Link, Outlet, useLocation, useNavigate } from 'react-router'
import {
  App as AntdApp,
  Breadcrumb,
  Button,
  Layout,
  Menu,
  Select,
  Tooltip,
  Typography,
} from 'antd'
import type { MenuProps } from 'antd'
import {
  BookOpen,
  FileText,
  Image as ImageIcon,
  Layers,
  LayoutGrid,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  SlidersHorizontal,
  Sun,
  UserRound,
} from 'lucide-react'
import { GlobalReindexBanner } from './GlobalReindexBanner'
import { useGames } from '../context/gamesContext'
import {
  useHeaderActionsValue,
  useHeaderBreadcrumbTailValue,
} from '../context/headerActionsContext'
import { useThemeMode } from '../context/themeContext'
import {
  buildCharactersListPath,
  GAME_MODULE_MAP,
  parseRouteContext,
  type GameModuleKey,
} from '../navigation/gameModules'

const { Sider, Header, Content } = Layout
const { Text } = Typography

const SIDER_STORAGE_KEY = 'glh.siderCollapsed'

function readStoredCollapsed(): boolean {
  try {
    return window.localStorage.getItem(SIDER_STORAGE_KEY) === 'true'
  } catch {
    return false
  }
}

export function AppShell() {
  const { message } = AntdApp.useApp()
  const location = useLocation()
  const navigate = useNavigate()
  const { isDark, toggleTheme } = useThemeMode()
  const { games, loading: gamesLoading, lastActiveGameId, rememberGame } = useGames()
  const headerActions = useHeaderActionsValue()
  const breadcrumbTail = useHeaderBreadcrumbTailValue()

  const [collapsed, setCollapsed] = useState<boolean>(() => readStoredCollapsed())

  const routeCtx = useMemo(
    () => parseRouteContext(location.pathname),
    [location.pathname],
  )

  const currentRouteGame = useMemo(() => {
    if (!routeCtx.routeGameId) return null
    return games.find((item) => item.id === routeCtx.routeGameId) ?? null
  }, [games, routeCtx.routeGameId])

  useEffect(() => {
    if (routeCtx.routeGameId && currentRouteGame) {
      rememberGame(currentRouteGame.id)
    }
  }, [routeCtx.routeGameId, currentRouteGame, rememberGame])

  const selectedGameId = useMemo(() => {
    if (routeCtx.routeGameId && currentRouteGame) {
      return currentRouteGame.id
    }
    if (lastActiveGameId && games.some((item) => item.id === lastActiveGameId)) {
      return lastActiveGameId
    }
    return games[0]?.id ?? null
  }, [routeCtx.routeGameId, currentRouteGame, lastActiveGameId, games])

  const handleToggleCollapsed = () => {
    setCollapsed((prev) => {
      const next = !prev
      try {
        window.localStorage.setItem(SIDER_STORAGE_KEY, String(next))
      } catch {
        // Ignore storage errors.
      }
      return next
    })
  }

  const handleSwitchGame = (nextGameId: string) => {
    rememberGame(nextGameId)
    const targetModule: GameModuleKey = routeCtx.moduleKey ?? 'characters'
    navigate(`/games/${encodeURIComponent(nextGameId)}/${targetModule}`)
  }

  const handleModuleClick: MenuProps['onClick'] = ({ key }) => {
    const moduleKey = key as GameModuleKey
    const targetGameId = selectedGameId
    if (!targetGameId) {
      message.info('请先在游戏项目大厅创建一个游戏项目')
      if (location.pathname !== '/') {
        navigate('/')
      }
      return
    }
    navigate(`/games/${encodeURIComponent(targetGameId)}/${moduleKey}`)
  }

  const handleThemeToggle = async () => {
    const saved = await toggleTheme()
    if (!saved) {
      message.warning('已切换本地主题，但同步保存到后端配置失败')
    }
  }

  const menuItems: MenuProps['items'] = useMemo(
    () => [
      {
        key: 'characters',
        icon: <UserRound size={16} strokeWidth={1.75} />,
        label: '人物角色',
      },
      {
        key: 'entities',
        icon: <Layers size={16} strokeWidth={1.75} />,
        label: '实体库',
      },
      {
        key: 'knowledge',
        icon: <FileText size={16} strokeWidth={1.75} />,
        label: '文档与切片',
      },
      {
        key: 'assets',
        icon: <ImageIcon size={16} strokeWidth={1.75} />,
        label: '视觉素材',
      },
      {
        key: 'search',
        icon: <Search size={16} strokeWidth={1.75} />,
        label: '检索测试台',
      },
    ],
    [],
  )

  const selectedMenuKeys = useMemo(() => {
    if (routeCtx.section === 'game' && routeCtx.moduleKey) {
      return [routeCtx.moduleKey]
    }
    return []
  }, [routeCtx.section, routeCtx.moduleKey])

  const gameSelectOptions = useMemo(
    () =>
      games.map((game) => ({
        value: game.id,
        label: game.name,
        slug: game.slug,
        searchText: `${game.name} ${game.slug ?? ''}`.toLowerCase(),
      })),
    [games],
  )

  const breadcrumbItems = useMemo(() => {
    if (routeCtx.section === 'home') {
      return [{ title: '游戏项目大厅' }]
    }
    if (routeCtx.section === 'settings') {
      return [
        { title: <Link to="/">游戏项目大厅</Link> },
        { title: '模型与系统设置' },
      ]
    }
    if (routeCtx.section === 'game') {
      const gameLabel = currentRouteGame
        ? currentRouteGame.name
        : gamesLoading
          ? '加载中...'
          : '未找到项目'
      const moduleLabel = routeCtx.moduleKey
        ? GAME_MODULE_MAP[routeCtx.moduleKey].label
        : '人物角色'

      const items: Array<{ title: ReactNode }> = [
        { title: <Link to="/">游戏项目大厅</Link> },
        {
          title: currentRouteGame ? (
            <Link to={buildCharactersListPath(currentRouteGame.id)}>{gameLabel}</Link>
          ) : (
            gameLabel
          ),
        },
      ]

      if (routeCtx.moduleKey === 'characters' && routeCtx.characterId && currentRouteGame) {
        items.push({
          title: (
            <Link to={buildCharactersListPath(currentRouteGame.id)}>{moduleLabel}</Link>
          ),
        })
        items.push({ title: breadcrumbTail || '角色详情' })
      } else {
        items.push({ title: moduleLabel })
      }

      return items
    }
    return [
      { title: <Link to="/">游戏项目大厅</Link> },
      { title: '页面未找到' },
    ]
  }, [routeCtx, currentRouteGame, gamesLoading, breadcrumbTail])

  const isHomeActive = routeCtx.section === 'home'
  const isSettingsActive = routeCtx.section === 'settings'

  return (
    <Layout className="glh-app-layout" hasSider>
      <Sider
        className="glh-sider"
        width={220}
        collapsedWidth={64}
        collapsible
        collapsed={collapsed}
        trigger={null}
      >
        <div
          className={`glh-sider-top${collapsed ? ' glh-sider-top--collapsed' : ''}`}
        >
          <Tooltip title={collapsed ? 'GameLoreHub' : undefined} placement="right">
            <Link to="/" className="glh-brand-link" aria-label="GameLoreHub 首页">
              <span className="glh-brand-mark">
                <BookOpen size={16} strokeWidth={1.75} />
              </span>
              {!collapsed ? <span>GameLoreHub</span> : null}
            </Link>
          </Tooltip>

          {!collapsed ? (
            <Select
              aria-label="切换游戏项目"
              style={{ width: '100%' }}
              value={selectedGameId ?? undefined}
              loading={gamesLoading}
              disabled={games.length === 0 && !gamesLoading}
              placeholder={games.length === 0 ? '暂无游戏项目' : '选择游戏项目'}
              options={gameSelectOptions}
              showSearch={{
                filterOption: (input, option) =>
                  (option?.searchText ?? '').includes(input.trim().toLowerCase()),
              }}
              optionRender={(option) => (
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: 8,
                    minWidth: 0,
                  }}
                >
                  <Text ellipsis style={{ maxWidth: 130 }}>
                    {option.data.label}
                  </Text>
                  {option.data.slug ? (
                    <Text
                      type="secondary"
                      className="glh-mono"
                      style={{ fontSize: 11, flexShrink: 0 }}
                    >
                      {option.data.slug}
                    </Text>
                  ) : null}
                </div>
              )}
              onChange={handleSwitchGame}
              notFoundContent="未找到匹配项目"
            />
          ) : null}

          <Tooltip title={collapsed ? '所有游戏大厅' : undefined} placement="right">
            <button
              type="button"
              className={`glh-sider-nav-btn${isHomeActive ? ' glh-sider-nav-btn--active' : ''}${collapsed ? ' glh-sider-nav-btn--collapsed' : ''}`}
              onClick={() => navigate('/')}
            >
              <LayoutGrid size={16} strokeWidth={1.75} />
              {!collapsed ? <span>所有游戏大厅</span> : null}
            </button>
          </Tooltip>
        </div>

        <div className="glh-sider-middle">
          {!collapsed ? (
            <div className="glh-sider-section-label">当前游戏视图</div>
          ) : null}
          <Menu
            className="glh-sider-menu"
            mode="inline"
            inlineCollapsed={collapsed}
            selectedKeys={selectedMenuKeys}
            items={menuItems}
            onClick={handleModuleClick}
          />
        </div>

        <div
          className={`glh-sider-bottom${collapsed ? ' glh-sider-bottom--collapsed' : ''}`}
        >
          <Tooltip title={collapsed ? '模型与系统设置' : undefined} placement="right">
            <button
              type="button"
              className={`glh-sider-nav-btn${isSettingsActive ? ' glh-sider-nav-btn--active' : ''}${collapsed ? ' glh-sider-nav-btn--collapsed' : ''}`}
              onClick={() => navigate('/settings')}
            >
              <SlidersHorizontal size={16} strokeWidth={1.75} />
              {!collapsed ? <span>模型与系统设置</span> : null}
            </button>
          </Tooltip>

          <Tooltip
            title={
              collapsed
                ? isDark
                  ? '切换为浅色模式'
                  : '切换为深色模式'
                : undefined
            }
            placement="right"
          >
            <button
              type="button"
              className={`glh-sider-nav-btn${collapsed ? ' glh-sider-nav-btn--collapsed' : ''}`}
              onClick={() => void handleThemeToggle()}
              aria-label={isDark ? '切换为浅色模式' : '切换为深色模式'}
            >
              {isDark ? (
                <Sun size={16} strokeWidth={1.75} />
              ) : (
                <Moon size={16} strokeWidth={1.75} />
              )}
              {!collapsed ? (
                <span>{isDark ? '切换浅色模式' : '切换深色模式'}</span>
              ) : null}
            </button>
          </Tooltip>
        </div>
      </Sider>

      <Layout className="glh-main-layout">
        <Header className="glh-header">
          <div className="glh-header-left">
            <Tooltip title={collapsed ? '展开侧边栏' : '折叠侧边栏'}>
              <Button
                type="text"
                size="small"
                aria-label={collapsed ? '展开侧边栏' : '折叠侧边栏'}
                icon={
                  collapsed ? (
                    <PanelLeftOpen size={17} strokeWidth={1.75} />
                  ) : (
                    <PanelLeftClose size={17} strokeWidth={1.75} />
                  )
                }
                onClick={handleToggleCollapsed}
              />
            </Tooltip>
            <Breadcrumb items={breadcrumbItems} />
          </div>

          <div className="glh-header-actions">{headerActions}</div>
        </Header>

        <Content className="glh-content">
          {routeCtx.section === 'game' && currentRouteGame ? (
            <GlobalReindexBanner game={currentRouteGame} />
          ) : null}
          <Outlet />
        </Content>
      </Layout>
    </Layout>
  )
}
