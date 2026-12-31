import type { EntityType } from '../api/entities'

export type GameModuleKey =
  | 'characters'
  | 'entities'
  | 'knowledge'
  | 'assets'
  | 'search'

export interface GameModuleMeta {
  key: GameModuleKey
  label: string
  milestone: string
  summary: string
  capabilities: string[]
}

export const GAME_MODULES: readonly GameModuleMeta[] = [
  {
    key: 'characters',
    label: '人物角色',
    milestone: '角色画册与档案',
    summary: '以画册卡片浏览游戏内全部人物角色，点击进入独立角色详情页优雅阅读档案设定、关系网、多列瀑布流视觉素材与相关剧情文档。',
    capabilities: [
      '竖版人物画册卡片与列表双视图切换，支持按势力、目录、关键词筛选与多维度排序',
      '独立角色详情页：顶部完整主立绘档案头，下方分区展陈角色档案、瀑布流素材墙与关联剧情',
      '默认纯净阅读体验，按需打开专注资料抽屉编辑，关系与素材支持页内直接轻量维护',
    ],
  },
  {
    key: 'entities',
    label: '实体库',
    milestone: 'P1 阶段（Task 4）',
    summary: '全量结构化索引当前游戏的角色、场景、道具、势力与核心概念卡片，维护人物性格口癖、稳定视觉锚点与实体关系网。',
    capabilities: [
      '按角色 / 场景 / 道具 / 势力 / 概念分组浏览，支持画廊与列表双视图',
      '点击角色直达角色详情页，非角色实体支持右侧宽抽屉不跳页编辑设定与关系网',
      '抽屉内直接拖图上传并绑定立绘、三视图与用途标签',
    ],
  },
  {
    key: 'knowledge',
    label: '文档与切片',
    milestone: 'P2 阶段（Task 7 / Task 8）',
    summary: '导入 Markdown、TXT、PDF、DOCX 与 JSON 设定文档，按标题层级自动切片并支持单条精修保护与混合向量索引。',
    capabilities: [
      '左右分栏浏览文档分类目录、原文预览与带 heading_path 的切片列表',
      '单条切片修改/增删即时增量更新 FTS5 中文分词与 sqlite-vec 向量',
      '重解析时默认保护手工精修切片（is_manual_edited），支持维度变更后一键重建',
    ],
  },
  {
    key: 'assets',
    label: '视觉素材',
    milestone: 'P1 阶段（Task 5 / Task 6）',
    summary: '以单游戏独立目录管理高清原图与 400px WebP 缩略图，支持 SHA-256 去重、多对多实体关联与异步 VLM 语义打标。',
    capabilities: [
      '批量拖拽上传自动去重，高清灯箱缩放预览与右侧抽屉精修画面描述',
      '支持一张多人 CG 同时关联多个角色、场景并分别标记用途标签',
      '后台限流异步 VLM 打标队列，自动写入向量索引支持以文搜图',
    ],
  },
  {
    key: 'search',
    label: '检索测试台',
    milestone: 'P3 阶段（Task 9）',
    summary: '面向下游二创工作流与只读 MCP 的实时检索验证台，三栏同步展示命中的剧情切片、关联实体与参考视觉素材。',
    capabilities: [
      '中文 FTS5 BM25 与 sqlite-vec 语义检索 RRF 融合，支持可选 Rerank 精排',
      '左中右三栏并排呈现切片出处与高亮、关联实体关系网、以文搜图参考墙',
      '严格按当前 gameId 物理隔离检索，验证无跨游戏串台',
    ],
  },
] as const

export const GAME_MODULE_MAP: Record<GameModuleKey, GameModuleMeta> = {
  characters: GAME_MODULES[0],
  entities: GAME_MODULES[1],
  knowledge: GAME_MODULES[2],
  assets: GAME_MODULES[3],
  search: GAME_MODULES[4],
}

export function isGameModuleKey(value: string | undefined): value is GameModuleKey {
  return (
    value === 'characters' ||
    value === 'entities' ||
    value === 'knowledge' ||
    value === 'assets' ||
    value === 'search'
  )
}

export function buildCharactersListPath(gameId: string): string {
  return `/games/${encodeURIComponent(gameId)}/characters`
}

export function buildCharacterDetailPath(gameId: string, entityId: string): string {
  return `/games/${encodeURIComponent(gameId)}/characters/${encodeURIComponent(entityId)}`
}

export function buildEntityDrawerPath(gameId: string, entityId: string): string {
  return `/games/${encodeURIComponent(gameId)}/entities?entityId=${encodeURIComponent(entityId)}`
}

export function buildEntityTargetPath(
  gameId: string,
  entityId: string,
  entityType?: EntityType | null,
): string {
  if (entityType === 'character') {
    return buildCharacterDetailPath(gameId, entityId)
  }
  return buildEntityDrawerPath(gameId, entityId)
}

export interface ParsedRouteContext {
  section: 'home' | 'settings' | 'game' | 'other'
  routeGameId: string | null
  moduleKey: GameModuleKey | null
  characterId: string | null
}

function safeDecode(segment: string): string {
  try {
    return decodeURIComponent(segment)
  } catch {
    return segment
  }
}

export function parseRouteContext(pathname: string): ParsedRouteContext {
  if (pathname === '/' || pathname === '') {
    return { section: 'home', routeGameId: null, moduleKey: null, characterId: null }
  }
  if (pathname === '/settings' || pathname.startsWith('/settings/')) {
    return { section: 'settings', routeGameId: null, moduleKey: null, characterId: null }
  }

  const match = /^\/games\/([^/]+)(?:\/([^/]+))?(?:\/([^/]+))?/.exec(pathname)
  if (match) {
    const decodedId = safeDecode(match[1])
    const rawModule = match[2]
    const rawSubId = match[3]
    const moduleKey = isGameModuleKey(rawModule) ? rawModule : null
    const characterId =
      moduleKey === 'characters' && rawSubId ? safeDecode(rawSubId) : null
    return {
      section: 'game',
      routeGameId: decodedId,
      moduleKey,
      characterId,
    }
  }

  return { section: 'other', routeGameId: null, moduleKey: null, characterId: null }
}
