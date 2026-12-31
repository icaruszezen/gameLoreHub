import { apiRequest } from './client'
import type { FolderTreeNode } from './documents'
import type { DeleteResultResponse } from './games'

export type EntityType = 'character' | 'scene' | 'prop' | 'faction' | 'concept'
export type EntitySortBy = 'updated_desc' | 'name_asc' | 'assets_desc'
export type RelationDirection = 'outgoing' | 'incoming'
export type AssetRole =
  | 'default_portrait'
  | 'three_view'
  | 'battle_damaged'
  | 'expression'
  | 'scene_ref'
  | 'prop_ref'
  | 'cg_screenshot'
  | 'other'
export type VlmStatus = 'none' | 'queued' | 'running' | 'done' | 'error'
export type VlmCaptionSource = 'none' | 'vlm' | 'manual' | 'imported'

export interface EntitySummary {
  id: string
  type: EntityType
  name: string
  faction: string
  coverAssetId: string | null
  coverThumbUrl: string | null
}

export interface EntityRelationItem {
  id: string
  sourceEntityId: string
  targetEntityId: string
  relationType: string
  description: string
  stage: string
  createdAt: string
  sourceEntity: EntitySummary
  targetEntity: EntitySummary
}

export interface EntityRelationDetailItem extends EntityRelationItem {
  direction: RelationDirection
  otherEntity: EntitySummary
}

export interface EntityBoundAssetItem {
  assetId: string
  originalName: string
  mimeType: string
  width: number
  height: number
  assetRole: AssetRole
  note: string
  sortOrder: number
  tags: string[]
  vlmCaption: string
  vlmCaptionSource?: VlmCaptionSource
  vlmStatus: VlmStatus
  thumbUrl: string
  fileUrl: string
  createdAt: string
}

export interface EntityListItem {
  id: string
  type: EntityType
  name: string
  folderPath: string
  aliases: string[]
  faction: string
  summary: string
  personalitySpeech: string
  visualAnchor: string
  extra: Record<string, unknown>
  coverAssetId: string | null
  effectiveCoverAssetId: string | null
  coverThumbUrl: string | null
  assetCount: number
  relationCount: number
  refUri: string
  createdAt: string
  updatedAt: string
}

export interface EntityListResponse {
  items: EntityListItem[]
  total: number
  totalAll: number
  page: number
  pageSize: number
  typeCounts: Record<EntityType, number>
  factions: string[]
  factionSuggestions: string[]
  folderCounts: Record<string, number>
  folders: FolderTreeNode[]
}

export interface EntityDetail extends EntityListItem {
  relations: EntityRelationDetailItem[]
  assets: EntityBoundAssetItem[]
}

export interface EntityCreatePayload {
  type: EntityType
  name: string
  folderPath?: string
  aliases?: string[]
  faction?: string
  summary?: string
  personalitySpeech?: string
  visualAnchor?: string
  extra?: Record<string, unknown>
  coverAssetId?: string | null
}

export interface EntityUpdatePayload {
  type?: EntityType
  name?: string
  folderPath?: string
  aliases?: string[]
  faction?: string
  summary?: string
  personalitySpeech?: string
  visualAnchor?: string
  extra?: Record<string, unknown>
  coverAssetId?: string | null
}

export interface RelationCreatePayload {
  sourceEntityId: string
  targetEntityId: string
  relationType: string
  description?: string
  stage?: string
}

export interface EntityListQuery {
  type?: EntityType | null
  q?: string | null
  faction?: string | null
  folderPath?: string | null
  recursive?: boolean
  sort?: EntitySortBy
  page?: number
  pageSize?: number
}

export interface RelationListQuery {
  entityId?: string | null
  sourceEntityId?: string | null
  targetEntityId?: string | null
  relationType?: string | null
  stage?: string | null
  q?: string | null
  page?: number
  pageSize?: number
}

export interface RelationListResponse {
  items: EntityRelationItem[]
  total: number
  totalAll: number
  page: number
  pageSize: number
  relationTypes: string[]
}

export interface EntityTypeFieldConfig {
  type: EntityType
  label: string
  namePlaceholder: string
  factionLabel: string
  factionPlaceholder: string
  summaryLabel: string
  summaryPlaceholder: string
  visualAnchorLabel: string
  visualAnchorExtra: string
  visualAnchorPlaceholder: string
  showPersonalitySpeech: boolean
}

export const ENTITY_TYPE_LIST: readonly EntityType[] = [
  'character',
  'scene',
  'prop',
  'faction',
  'concept',
] as const

export const ENTITY_TYPE_CONFIG: Record<EntityType, EntityTypeFieldConfig> = {
  character: {
    type: 'character',
    label: '角色',
    namePlaceholder: '例如：天命人 / 丹恒 / 阿米娅',
    factionLabel: '所属势力 / 阵营',
    factionPlaceholder: '选择或输入角色归属的阵营或组织',
    summaryLabel: '角色定位与简介',
    summaryPlaceholder: '简述身份背景、核心职责、在主线中的关键定位。',
    visualAnchorLabel: '外貌与服饰视觉锚点',
    visualAnchorExtra:
      '记录稳定的发型发色、瞳色、服饰剪裁、标志饰品与体态，用于跨镜一致参考。',
    visualAnchorPlaceholder:
      '例如：黑发束高马尾，青黑立领风衣配暗金盘扣，左耳单枚玉坠，手持长枪。',
    showPersonalitySpeech: true,
  },
  scene: {
    type: 'scene',
    label: '场景',
    namePlaceholder: '例如：黑风山 / 仙舟罗浮 / 宁姆格福',
    factionLabel: '归属区域 / 控制势力',
    factionPlaceholder: '选择或输入该场景所属势力或大区',
    summaryLabel: '场景定位与简介',
    summaryPlaceholder: '简述地理区位、剧情功能、历史变迁与氛围特征。',
    visualAnchorLabel: '环境与光影视觉锚点',
    visualAnchorExtra:
      '记录建筑形制、植被地貌、常见天气时间与主色调光影。',
    visualAnchorPlaceholder:
      '例如：潮湿石阶与残破古刹，常年薄雾笼罩，冷青阴天光影配微弱暖黄灯笼。',
    showPersonalitySpeech: false,
  },
  prop: {
    type: 'prop',
    label: '道具',
    namePlaceholder: '例如：如意金箍棒 / 紧箍 / 圣杯',
    factionLabel: '所属势力 / 持有归属',
    factionPlaceholder: '选择或输入道具归属阵营或来源组织',
    summaryLabel: '道具用途与背景',
    summaryPlaceholder: '简述道具来历、功能规则、剧情中的流转与意义。',
    visualAnchorLabel: '材质与造型视觉锚点',
    visualAnchorExtra:
      '记录尺寸比例、材质反光、核心纹饰与发光或破损状态。',
    visualAnchorPlaceholder:
      '例如：暗金铸铁细环，表面蚀刻细密梵文，边缘有轻微氧化磨损质感。',
    showPersonalitySpeech: false,
  },
  faction: {
    type: 'faction',
    label: '势力',
    namePlaceholder: '例如：花果山 / 星穹列车 / 罗德岛',
    factionLabel: '上级阵营 / 所属联盟',
    factionPlaceholder: '可选，若隶属更大体系可填写上级势力名',
    summaryLabel: '势力宗旨与架构',
    summaryPlaceholder: '简述组织立场、核心理念、领地范围与内部层级。',
    visualAnchorLabel: '徽记与制服视觉锚点',
    visualAnchorExtra:
      '记录旗帜纹章、成员统一配色、服饰制式与建筑风格识别点。',
    visualAnchorPlaceholder:
      '例如：深青与素白为主色，胸徽为折翼飞鸟铜章，建筑偏几何石拱制式。',
    showPersonalitySpeech: false,
  },
  concept: {
    type: 'concept',
    label: '概念',
    namePlaceholder: '例如：六根 / 源石技艺 / 黄金律法',
    factionLabel: '关联势力 / 体系归属',
    factionPlaceholder: '可选，若与特定阵营或学派强绑定可填写',
    summaryLabel: '概念定义与规则',
    summaryPlaceholder: '简述专有名词定义、运作逻辑、禁忌代价及对世界观的影响。',
    visualAnchorLabel: '视觉表现与符号锚点',
    visualAnchorExtra:
      '记录该概念在画面中的具象符号、能量形态或特效风格（可选）。',
    visualAnchorPlaceholder:
      '例如：显现为半透明金色篆文光环，伴随细微灰烬颗粒缓慢上升。',
    showPersonalitySpeech: false,
  },
}

export const RELATION_TYPE_PRESETS: readonly string[] = [
  '师徒',
  '上下级',
  '盟友',
  '同伴',
  '敌对',
  '宿敌',
  '亲属',
  '归属于',
  '位于',
  '持有',
  '昔日同袍',
  '衍生自',
] as const

export const ASSET_ROLE_LABELS: Record<AssetRole, string> = {
  default_portrait: '默认立绘',
  three_view: '三视图',
  battle_damaged: '战损形态',
  expression: '表情差分',
  scene_ref: '场景参考',
  prop_ref: '道具参考',
  cg_screenshot: '剧情 CG',
  other: '其他素材',
}

export function isEntityType(value: string | null | undefined): value is EntityType {
  return (
    value === 'character' ||
    value === 'scene' ||
    value === 'prop' ||
    value === 'faction' ||
    value === 'concept'
  )
}

export function listEntities(
  gameId: string,
  query?: EntityListQuery,
  signal?: AbortSignal,
): Promise<EntityListResponse> {
  const params = new URLSearchParams()
  if (query?.type) {
    params.set('type', query.type)
  }
  if (query?.q && query.q.trim().length > 0) {
    params.set('q', query.q.trim())
  }
  if (query?.faction && query.faction.trim().length > 0) {
    params.set('faction', query.faction.trim())
  }
  if (query?.folderPath !== undefined && query.folderPath !== null) {
    params.set('folderPath', query.folderPath)
  }
  if (query?.recursive !== undefined) {
    params.set('recursive', String(query.recursive))
  }
  if (query?.sort && query.sort !== 'updated_desc') {
    params.set('sort', query.sort)
  }
  if (query?.page && query.page > 1) {
    params.set('page', String(query.page))
  }
  if (query?.pageSize) {
    params.set('pageSize', String(query.pageSize))
  }
  const suffix = params.toString() ? `?${params.toString()}` : ''
  return apiRequest<EntityListResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/entities${suffix}`,
    { signal },
  )
}

export function getEntity(
  gameId: string,
  entityId: string,
  signal?: AbortSignal,
): Promise<EntityDetail> {
  return apiRequest<EntityDetail>(
    `/api/v1/games/${encodeURIComponent(gameId)}/entities/${encodeURIComponent(entityId)}`,
    { signal },
  )
}

export function createEntity(
  gameId: string,
  payload: EntityCreatePayload,
): Promise<EntityDetail> {
  return apiRequest<EntityDetail>(
    `/api/v1/games/${encodeURIComponent(gameId)}/entities`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}

export function updateEntity(
  gameId: string,
  entityId: string,
  payload: EntityUpdatePayload,
): Promise<EntityDetail> {
  return apiRequest<EntityDetail>(
    `/api/v1/games/${encodeURIComponent(gameId)}/entities/${encodeURIComponent(entityId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}

export function deleteEntity(
  gameId: string,
  entityId: string,
): Promise<DeleteResultResponse> {
  return apiRequest<DeleteResultResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/entities/${encodeURIComponent(entityId)}`,
    { method: 'DELETE' },
  )
}

export function listRelations(
  gameId: string,
  query?: RelationListQuery,
  signal?: AbortSignal,
): Promise<RelationListResponse> {
  const params = new URLSearchParams()
  if (query?.entityId) params.set('entityId', query.entityId)
  if (query?.sourceEntityId) params.set('sourceEntityId', query.sourceEntityId)
  if (query?.targetEntityId) params.set('targetEntityId', query.targetEntityId)
  if (query?.relationType) params.set('relationType', query.relationType)
  if (query?.stage) params.set('stage', query.stage)
  if (query?.q && query.q.trim().length > 0) params.set('q', query.q.trim())
  if (query?.page && query.page > 1) params.set('page', String(query.page))
  if (query?.pageSize) params.set('pageSize', String(query.pageSize))
  const suffix = params.toString() ? `?${params.toString()}` : ''
  return apiRequest<RelationListResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/relations${suffix}`,
    { signal },
  )
}

export function createRelation(
  gameId: string,
  payload: RelationCreatePayload,
): Promise<EntityRelationItem> {
  return apiRequest<EntityRelationItem>(
    `/api/v1/games/${encodeURIComponent(gameId)}/relations`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}

export function deleteRelation(
  gameId: string,
  relationId: string,
): Promise<DeleteResultResponse> {
  return apiRequest<DeleteResultResponse>(
    `/api/v1/games/${encodeURIComponent(gameId)}/relations/${encodeURIComponent(relationId)}`,
    { method: 'DELETE' },
  )
}
