import { useMemo, useState } from 'react'
import {
  Alert,
  App as AntdApp,
  AutoComplete,
  Button,
  Input,
  Popconfirm,
  Segmented,
  Select,
  Space,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import {
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  GitBranch,
  Plus,
  Trash2,
} from 'lucide-react'
import { ApiError } from '../api/client'
import {
  createRelation,
  deleteRelation,
  ENTITY_TYPE_CONFIG,
  RELATION_TYPE_PRESETS,
  type EntityDetail,
  type EntityListItem,
  type RelationDirection,
} from '../api/entities'
import { EntityAvatarThumb } from './EntityCover'

const { Text } = Typography

interface EntityRelationsPanelProps {
  gameId: string
  entity: EntityDetail
  allEntities: EntityListItem[]
  onRelationsChanged: () => Promise<void>
  onNavigateEntity: (targetEntityId: string) => void
}

export function EntityRelationsPanel({
  gameId,
  entity,
  allEntities,
  onRelationsChanged,
  onNavigateEntity,
}: EntityRelationsPanelProps) {
  const { message } = AntdApp.useApp()

  const [addingOpen, setAddingOpen] = useState(false)
  const [direction, setDirection] = useState<RelationDirection>('outgoing')
  const [otherEntityId, setOtherEntityId] = useState<string | undefined>(undefined)
  const [relationType, setRelationType] = useState('')
  const [stage, setStage] = useState('')
  const [description, setDescription] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [deletingId, setDeletingId] = useState<string | null>(null)
  const [formError, setFormError] = useState<string | null>(null)

  const candidateOptions = useMemo(
    () =>
      allEntities
        .filter((item) => item.id !== entity.id)
        .map((item) => ({
          value: item.id,
          label: item.name,
          type: item.type,
          faction: item.faction,
          searchText: `${item.name} ${item.aliases.join(' ')} ${item.faction} ${ENTITY_TYPE_CONFIG[item.type].label}`.toLowerCase(),
        })),
    [allEntities, entity.id],
  )

  const presetOptions = useMemo(
    () => RELATION_TYPE_PRESETS.map((value) => ({ value })),
    [],
  )

  const resetAddForm = () => {
    setOtherEntityId(undefined)
    setRelationType('')
    setStage('')
    setDescription('')
    setFormError(null)
  }

  const handleAddRelation = async () => {
    const cleanedType = relationType.trim()
    if (!otherEntityId) {
      setFormError('请选择要关联的目标实体')
      return
    }
    if (!cleanedType) {
      setFormError('请输入或选择关系类型')
      return
    }

    const sourceEntityId = direction === 'outgoing' ? entity.id : otherEntityId
    const targetEntityId = direction === 'outgoing' ? otherEntityId : entity.id

    setSubmitting(true)
    setFormError(null)
    try {
      await createRelation(gameId, {
        sourceEntityId,
        targetEntityId,
        relationType: cleanedType,
        stage: stage.trim(),
        description: description.trim(),
      })
      message.success('已添加实体关系')
      resetAddForm()
      await onRelationsChanged()
    } catch (err: unknown) {
      if (err instanceof ApiError) {
        setFormError(err.message)
      } else {
        setFormError(err instanceof Error ? err.message : '添加实体关系失败')
      }
    } finally {
      setSubmitting(false)
    }
  }

  const handleDeleteRelation = async (relationId: string) => {
    setDeletingId(relationId)
    try {
      await deleteRelation(gameId, relationId)
      message.success('已删除该条关系')
      await onRelationsChanged()
    } catch (err: unknown) {
      const msg =
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : '删除实体关系失败'
      message.error(msg)
    } finally {
      setDeletingId(null)
    }
  }

  return (
    <div className="glh-relations-section">
      <div className="glh-panel-section-head">
        <Space size={6} align="center">
          <span className="glh-inline-icon" style={{ color: 'var(--glh-text-secondary)' }}>
            <GitBranch size={15} strokeWidth={1.75} />
          </span>
          <Text strong style={{ fontSize: 14 }}>
            实体关系网
          </Text>
          <span className="glh-stat-pill">{entity.relations.length}</span>
        </Space>

        <Button
          size="small"
          type={addingOpen ? 'default' : 'primary'}
          icon={<Plus size={14} strokeWidth={1.75} />}
          disabled={candidateOptions.length === 0 && !addingOpen}
          onClick={() => {
            setAddingOpen((prev) => !prev)
            setFormError(null)
          }}
        >
          {addingOpen ? '收起表单' : '添加关系'}
        </Button>
      </div>

      {addingOpen ? (
        <div className="glh-relation-add-box">
          <Space orientation="vertical" size={10} style={{ width: '100%' }}>
            {formError ? <Alert type="error" showIcon title={formError} /> : null}

            <div className="glh-relation-dir-row">
              <Text type="secondary" style={{ fontSize: 12.5, flexShrink: 0 }}>
                关系方向
              </Text>
              <Segmented<RelationDirection>
                size="small"
                value={direction}
                disabled={submitting}
                options={[
                  {
                    value: 'outgoing',
                    label: (
                      <Space size={4} align="center">
                        <span>{entity.name}</span>
                        <ArrowRight size={12} strokeWidth={1.75} />
                        <span>对方</span>
                      </Space>
                    ),
                  },
                  {
                    value: 'incoming',
                    label: (
                      <Space size={4} align="center">
                        <span>对方</span>
                        <ArrowRight size={12} strokeWidth={1.75} />
                        <span>{entity.name}</span>
                      </Space>
                    ),
                  },
                ]}
                onChange={setDirection}
              />
            </div>

            <div className="glh-relation-form-grid">
              <Select
                aria-label="选择关联实体"
                placeholder="搜索并选择关联实体..."
                value={otherEntityId}
                disabled={submitting}
                options={candidateOptions}
                showSearch={{
                  filterOption: (input, option) =>
                    (option?.searchText ?? '').includes(input.trim().toLowerCase()),
                }}
                optionRender={(option) => (
                  <div className="glh-relation-select-option">
                    <Space size={6} align="center" style={{ minWidth: 0 }}>
                      <Tag
                        variant="outlined"
                        style={{ marginInlineEnd: 0, fontSize: 11.5 }}
                      >
                        {ENTITY_TYPE_CONFIG[option.data.type].label}
                      </Tag>
                      <Text ellipsis style={{ maxWidth: 160 }}>
                        {option.data.label}
                      </Text>
                    </Space>
                    {option.data.faction ? (
                      <Text
                        type="secondary"
                        ellipsis
                        style={{ fontSize: 11.5, maxWidth: 96 }}
                      >
                        {option.data.faction}
                      </Text>
                    ) : null}
                  </div>
                )}
                onChange={(val) => {
                  setOtherEntityId(val)
                  setFormError(null)
                }}
                notFoundContent="当前游戏暂无其他可选实体"
              />

              <AutoComplete
                value={relationType}
                disabled={submitting}
                options={presetOptions}
                filterOption={(input, option) =>
                  (option?.value ?? '').toLowerCase().includes(input.trim().toLowerCase())
                }
                placeholder="关系类型，如：师徒 / 宿敌 / 归属于"
                onChange={(val) => {
                  setRelationType(val)
                  setFormError(null)
                }}
              />
            </div>

            <div className="glh-relation-form-grid">
              <Input
                value={stage}
                disabled={submitting}
                maxLength={120}
                placeholder="剧情阶段（可选），如：序章 / 第三章"
                onChange={(e) => setStage(e.target.value)}
              />
              <Input
                value={description}
                disabled={submitting}
                maxLength={1000}
                placeholder="关系说明（可选），一句话补充背景"
                onChange={(e) => setDescription(e.target.value)}
                onPressEnter={() => void handleAddRelation()}
              />
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <Button
                size="small"
                disabled={submitting}
                onClick={() => {
                  resetAddForm()
                  setAddingOpen(false)
                }}
              >
                取消
              </Button>
              <Button
                size="small"
                type="primary"
                loading={submitting}
                onClick={() => void handleAddRelation()}
              >
                确认添加
              </Button>
            </div>
          </Space>
        </div>
      ) : null}

      {entity.relations.length === 0 ? (
        <div className="glh-extra-empty">
          <Text type="secondary" style={{ fontSize: 12.5 }}>
            {candidateOptions.length === 0
              ? '当前游戏内仅此一个实体，再创建其他实体后即可建立关系网。'
              : '暂未建立实体关系，点击右上角「添加关系」维护人物、场景与势力脉络。'}
          </Text>
        </div>
      ) : (
        <Space orientation="vertical" size={8} style={{ width: '100%' }}>
          {entity.relations.map((rel) => {
            const isOutgoing = rel.direction === 'outgoing'
            const other = rel.otherEntity
            return (
              <div key={rel.id} className="glh-relation-item">
                <div className="glh-relation-item-main">
                  <div className="glh-relation-item-top">
                    <Tooltip
                      title={
                        isOutgoing
                          ? `${rel.sourceEntity.name} → ${rel.targetEntity.name}`
                          : `${rel.sourceEntity.name} → ${rel.targetEntity.name}`
                      }
                    >
                      <span className="glh-relation-dir-badge">
                        {isOutgoing ? (
                          <ArrowRight size={12} strokeWidth={1.75} />
                        ) : (
                          <ArrowLeft size={12} strokeWidth={1.75} />
                        )}
                        <span>{isOutgoing ? '指向' : '来自'}</span>
                      </span>
                    </Tooltip>

                    <Tag variant="outlined" style={{ marginInlineEnd: 0 }}>
                      {rel.relationType}
                    </Tag>

                    <button
                      type="button"
                      className="glh-relation-entity-link"
                      onClick={() => onNavigateEntity(other.id)}
                    >
                      <EntityAvatarThumb
                        name={other.name}
                        type={other.type}
                        coverThumbUrl={other.coverThumbUrl}
                        size={22}
                      />
                      <span className="glh-relation-entity-name">{other.name}</span>
                      <span className="glh-relation-entity-type">
                        {ENTITY_TYPE_CONFIG[other.type].label}
                      </span>
                      <ArrowUpRight size={13} strokeWidth={1.75} />
                    </button>

                    {rel.stage ? (
                      <Tag
                        variant="outlined"
                        style={{
                          marginInlineEnd: 0,
                          fontSize: 11.5,
                          color: 'var(--glh-text-secondary)',
                        }}
                      >
                        {rel.stage}
                      </Tag>
                    ) : null}
                  </div>

                  {rel.description ? (
                    <Text
                      type="secondary"
                      style={{
                        display: 'block',
                        fontSize: 12.5,
                        lineHeight: 1.6,
                        marginTop: 6,
                      }}
                    >
                      {rel.description}
                    </Text>
                  ) : null}
                </div>

                <Popconfirm
                  title="确认删除该条关系？"
                  okText="删除"
                  cancelText="取消"
                  okButtonProps={{ danger: true }}
                  onConfirm={() => void handleDeleteRelation(rel.id)}
                >
                  <Tooltip title="删除关系">
                    <Button
                      type="text"
                      size="small"
                      danger
                      loading={deletingId === rel.id}
                      aria-label={`删除与 ${other.name} 的关系`}
                      icon={<Trash2 size={14} strokeWidth={1.75} />}
                    />
                  </Tooltip>
                </Popconfirm>
              </div>
            )
          })}
        </Space>
      )}
    </div>
  )
}
