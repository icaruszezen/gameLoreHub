import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import {
  Alert,
  App as AntdApp,
  AutoComplete,
  Button,
  Divider,
  Drawer,
  Form,
  Input,
  Select,
  Skeleton,
  Space,
  Tag,
  Typography,
} from 'antd'
import { ArrowLeft, ExternalLink, RotateCcw, Save, Trash2 } from 'lucide-react'
import { ApiError } from '../api/client'
import {
  createEntity,
  ENTITY_TYPE_CONFIG,
  ENTITY_TYPE_LIST,
  getEntity,
  updateEntity,
  type EntityDetail,
  type EntityListItem,
  type EntityType,
} from '../api/entities'
import { buildCharacterDetailPath } from '../navigation/gameModules'
import { EntityAssetsPanel } from './EntityAssetsPanel'
import { EntityTypeIcon } from './EntityCover'
import { EntityExtraEditor } from './EntityExtraEditor'
import { EntityRelationsPanel } from './EntityRelationsPanel'
import {
  extraRowsToRecord,
  recordToExtraRows,
  type ExtraEntryRow,
} from '../utils/entityExtra'

const { Text } = Typography

interface EntityFormValues {
  type: EntityType
  name: string
  folderPath?: string
  aliases?: string[]
  faction?: string
  summary?: string
  personalitySpeech?: string
  visualAnchor?: string
}

interface EntityFormFieldsProps {
  form: ReturnType<typeof Form.useForm<EntityFormValues>>[0]
  disabled: boolean
  factionSuggestions: string[]
  allEntities: EntityListItem[]
  currentEntityId: string | null
  initialPersonalitySpeech: string
  extraRows: ExtraEntryRow[]
  onExtraChange: (nextRows: ExtraEntryRow[]) => void
  onDirty: () => void
}

function EntityFormFields({
  form,
  disabled,
  factionSuggestions,
  allEntities,
  currentEntityId,
  initialPersonalitySpeech,
  extraRows,
  onExtraChange,
  onDirty,
}: EntityFormFieldsProps) {
  const watchedType = Form.useWatch('type', form) ?? 'character'
  const watchedName = Form.useWatch('name', form) ?? ''
  const fieldConfig = ENTITY_TYPE_CONFIG[watchedType]

  const duplicateEntities = useMemo(() => {
    const cleaned = watchedName.trim().toLowerCase()
    if (!cleaned) return []
    return allEntities.filter(
      (item) =>
        item.id !== currentEntityId &&
        item.type === watchedType &&
        item.name.trim().toLowerCase() === cleaned,
    )
  }, [allEntities, currentEntityId, watchedName, watchedType])

  const factionAutoOptions = useMemo(
    () => factionSuggestions.map((value) => ({ value })),
    [factionSuggestions],
  )

  const showPersonalityField =
    fieldConfig.showPersonalitySpeech || initialPersonalitySpeech.trim().length > 0

  return (
    <>
      {duplicateEntities.length > 0 ? (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 14 }}
          title={`当前游戏内已有 ${duplicateEntities.length} 个同名「${fieldConfig.label}」实体`}
          description="系统以不可变 UUID 区分实体，允许同名存在；如非不同形态或阶段对照，请确认是否重复录入。"
        />
      ) : null}

      <div className="glh-entity-form-top-row">
        <Form.Item
          name="type"
          label="实体类型"
          rules={[{ required: true, message: '请选择实体类型' }]}
          style={{ marginBottom: 14 }}
        >
          <Select
            disabled={disabled}
            options={ENTITY_TYPE_LIST.map((typeKey) => ({
              value: typeKey,
              label: (
                <Space size={6} align="center">
                  <span className="glh-inline-icon">
                    <EntityTypeIcon type={typeKey} size={14} />
                  </span>
                  <span>{ENTITY_TYPE_CONFIG[typeKey].label}</span>
                </Space>
              ),
            }))}
          />
        </Form.Item>

        <Form.Item
          name="name"
          label="实体名称"
          rules={[
            { required: true, whitespace: true, message: '请输入实体名称' },
            { max: 120, message: '实体名称最多 120 个字符' },
          ]}
          style={{ marginBottom: 14 }}
        >
          <Input
            disabled={disabled}
            maxLength={120}
            showCount
            placeholder={fieldConfig.namePlaceholder}
          />
        </Form.Item>
      </div>

      <div className="glh-entity-form-mid-row">
        <Form.Item
          name="aliases"
          label="别名 / 称号（可选）"
          extra="输入后回车确认，可录入外号、英文名或旧称，便于检索命中。"
          style={{ marginBottom: 14 }}
        >
          <Select
            mode="tags"
            disabled={disabled}
            tokenSeparators={[',', '，']}
            placeholder="例如：齐天大圣、小猴子"
            open={false}
            suffixIcon={null}
          />
        </Form.Item>

        <Form.Item
          name="faction"
          label={fieldConfig.factionLabel}
          rules={[{ max: 120, message: '所属势力最多 120 个字符' }]}
          style={{ marginBottom: 14 }}
        >
          <AutoComplete
            disabled={disabled}
            options={factionAutoOptions}
            filterOption={(input, option) =>
              (option?.value ?? '').toLowerCase().includes(input.trim().toLowerCase())
            }
            placeholder={fieldConfig.factionPlaceholder}
            allowClear
          />
        </Form.Item>
      </div>

      <Form.Item
        name="folderPath"
        label="目录层级路径（可选）"
        extra="使用 / 分隔层级，例如：角色/主角团 或 场景/序章，便于在实体库按目录筛选。"
        rules={[{ max: 300, message: '目录路径最多 300 个字符' }]}
        style={{ marginBottom: 14 }}
      >
        <Input
          disabled={disabled}
          maxLength={300}
          placeholder="例如：角色/主角团（留空归入根目录）"
        />
      </Form.Item>

      <Form.Item
        name="summary"
        label={fieldConfig.summaryLabel}
        rules={[{ max: 4000, message: '简介最多 4000 个字符' }]}
        style={{ marginBottom: 14 }}
      >
        <Input.TextArea
          disabled={disabled}
          rows={3}
          maxLength={4000}
          showCount
          placeholder={fieldConfig.summaryPlaceholder}
        />
      </Form.Item>

      {showPersonalityField ? (
        <Form.Item
          name="personalitySpeech"
          label="性格与口癖"
          extra="描述说话节奏、常用口头禅、情绪表达方式与处事原则。"
          rules={[{ max: 4000, message: '性格与口癖最多 4000 个字符' }]}
          style={{ marginBottom: 14 }}
        >
          <Input.TextArea
            disabled={disabled}
            rows={3}
            maxLength={4000}
            showCount
            placeholder="例如：言辞克制冷静，习惯短句陈述事实，危急时刻优先保护同伴。"
          />
        </Form.Item>
      ) : null}

      <Form.Item
        name="visualAnchor"
        label={fieldConfig.visualAnchorLabel}
        extra={fieldConfig.visualAnchorExtra}
        rules={[{ max: 4000, message: '视觉锚点最多 4000 个字符' }]}
        style={{ marginBottom: 14 }}
      >
        <Input.TextArea
          disabled={disabled}
          rows={4}
          maxLength={4000}
          showCount
          placeholder={fieldConfig.visualAnchorPlaceholder}
        />
      </Form.Item>

      <EntityExtraEditor
        rows={extraRows}
        disabled={disabled}
        onChange={(nextRows) => {
          onExtraChange(nextRows)
          onDirty()
        }}
      />
    </>
  )
}

interface EntityDrawerProps {
  gameId: string
  open: boolean
  mode: 'create' | 'edit'
  entityId: string | null
  initialCreateType: EntityType
  prefetchedDetail: EntityDetail | null
  allEntities: EntityListItem[]
  factionSuggestions: string[]
  navHistory: string[]
  onClose: () => void
  onCreated: (created: EntityDetail, keepEditing: boolean) => Promise<void>
  onUpdated: (updated: EntityDetail) => Promise<void>
  onRelationsMutated: () => Promise<void>
  onNavigateEntity: (nextEntityId: string) => void
  onNavigateBack: () => void
  onRequestDelete: (entity: EntityListItem) => void
}

interface CreateFormBodyProps {
  gameId: string
  initialType: EntityType
  allEntities: EntityListItem[]
  factionSuggestions: string[]
  onDirtyChange: (dirty: boolean) => void
  onSubmittingChange: (submitting: boolean) => void
  onCreated: (created: EntityDetail, keepEditing: boolean) => Promise<void>
  submitRef: React.MutableRefObject<((keepEditing: boolean) => Promise<void>) | null>
}

function CreateFormBody({
  gameId,
  initialType,
  allEntities,
  factionSuggestions,
  onDirtyChange,
  onSubmittingChange,
  onCreated,
  submitRef,
}: CreateFormBodyProps) {
  const [form] = Form.useForm<EntityFormValues>()
  const [extraRows, setExtraRows] = useState<ExtraEntryRow[]>([])
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)

  const handleCreate = useCallback(
    async (keepEditing: boolean) => {
      let values: EntityFormValues
      try {
        values = await form.validateFields()
      } catch {
        return
      }

      const { record: extraRecord, error: extraError } = extraRowsToRecord(extraRows)
      if (extraError) {
        setSubmitError(extraError)
        return
      }

      setSubmitting(true)
      onSubmittingChange(true)
      setSubmitError(null)
      try {
        const created = await createEntity(gameId, {
          type: values.type,
          name: values.name.trim(),
          folderPath: values.folderPath?.trim() ?? '',
          aliases: values.aliases ?? [],
          faction: values.faction?.trim() ?? '',
          summary: values.summary?.trim() ?? '',
          personalitySpeech: values.personalitySpeech?.trim() ?? '',
          visualAnchor: values.visualAnchor?.trim() ?? '',
          extra: extraRecord,
        })
        onDirtyChange(false)
        await onCreated(created, keepEditing)
      } catch (err: unknown) {
        if (err instanceof ApiError) {
          setSubmitError(err.message)
        } else {
          setSubmitError(err instanceof Error ? err.message : '创建实体失败')
        }
      } finally {
        setSubmitting(false)
        onSubmittingChange(false)
      }
    },
    [extraRows, form, gameId, onCreated, onDirtyChange, onSubmittingChange],
  )

  useEffect(() => {
    submitRef.current = handleCreate
    return () => {
      submitRef.current = null
    }
  }, [handleCreate, submitRef])

  return (
    <Space orientation="vertical" size={14} style={{ width: '100%' }}>
      {submitError ? <Alert type="error" showIcon title={submitError} /> : null}
      <Form
        form={form}
        layout="vertical"
        requiredMark="optional"
        initialValues={{
          type: initialType,
          name: '',
          folderPath: '',
          aliases: [],
          faction: '',
          summary: '',
          personalitySpeech: '',
          visualAnchor: '',
        }}
        onValuesChange={() => onDirtyChange(true)}
      >
        <EntityFormFields
          form={form}
          disabled={submitting}
          factionSuggestions={factionSuggestions}
          allEntities={allEntities}
          currentEntityId={null}
          initialPersonalitySpeech=""
          extraRows={extraRows}
          onExtraChange={setExtraRows}
          onDirty={() => onDirtyChange(true)}
        />
      </Form>
    </Space>
  )
}

interface EditWorkspaceBodyProps {
  gameId: string
  entityId: string
  prefetchedDetail: EntityDetail | null
  allEntities: EntityListItem[]
  factionSuggestions: string[]
  isDirty: boolean
  onDirtyChange: (dirty: boolean) => void
  onSubmittingChange: (submitting: boolean) => void
  onDetailLoaded: (detail: EntityDetail | null) => void
  onUpdated: (updated: EntityDetail) => Promise<void>
  onRelationsMutated: () => Promise<void>
  onNavigateEntity: (targetEntityId: string) => void
  saveRef: React.MutableRefObject<(() => Promise<void>) | null>
}

function EditWorkspaceBody({
  gameId,
  entityId,
  prefetchedDetail,
  allEntities,
  factionSuggestions,
  isDirty,
  onDirtyChange,
  onSubmittingChange,
  onDetailLoaded,
  onUpdated,
  onRelationsMutated,
  onNavigateEntity,
  saveRef,
}: EditWorkspaceBodyProps) {
  const { message } = AntdApp.useApp()
  const [form] = Form.useForm<EntityFormValues>()

  const initialDetail =
    prefetchedDetail && prefetchedDetail.id === entityId ? prefetchedDetail : null

  const [detail, setDetail] = useState<EntityDetail | null>(initialDetail)
  const [loading, setLoading] = useState<boolean>(initialDetail === null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [extraRows, setExtraRows] = useState<ExtraEntryRow[]>(() =>
    initialDetail ? recordToExtraRows(initialDetail.extra) : [],
  )
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [reloadTick, setReloadTick] = useState(0)

  const syncFormFromDetail = useCallback(
    (item: EntityDetail) => {
      form.setFieldsValue({
        type: item.type,
        name: item.name,
        folderPath: item.folderPath ?? '',
        aliases: item.aliases,
        faction: item.faction,
        summary: item.summary,
        personalitySpeech: item.personalitySpeech,
        visualAnchor: item.visualAnchor,
      })
      setExtraRows(recordToExtraRows(item.extra))
      onDirtyChange(false)
      setSaveError(null)
    },
    [form, onDirtyChange],
  )

  // Hydrate form if prefetchedDetail matched immediately on mount.
  useEffect(() => {
    if (initialDetail) {
      form.setFieldsValue({
        type: initialDetail.type,
        name: initialDetail.name,
        folderPath: initialDetail.folderPath ?? '',
        aliases: initialDetail.aliases,
        faction: initialDetail.faction,
        summary: initialDetail.summary,
        personalitySpeech: initialDetail.personalitySpeech,
        visualAnchor: initialDetail.visualAnchor,
      })
      onDetailLoaded(initialDetail)
    }
    // Only run on initial mount for this keyed entity instance.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Fetch latest detail when not prefetched or when explicitly reloaded.
  useEffect(() => {
    if (initialDetail !== null && reloadTick === 0) {
      return
    }
    const controller = new AbortController()
    let active = true

    getEntity(gameId, entityId, controller.signal)
      .then((fetched) => {
        if (!active) return
        setDetail(fetched)
        setLoadError(null)
        setLoading(false)
        syncFormFromDetail(fetched)
        onDetailLoaded(fetched)
      })
      .catch((err: unknown) => {
        if (!active || (err instanceof DOMException && err.name === 'AbortError')) {
          return
        }
        const msg =
          err instanceof ApiError
            ? err.message
            : err instanceof Error
              ? err.message
              : '加载实体详情失败'
        setLoadError(msg)
        setLoading(false)
        onDetailLoaded(null)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [entityId, gameId, initialDetail, onDetailLoaded, reloadTick, syncFormFromDetail])

  const handleSave = useCallback(async () => {
    if (!detail) return
    let values: EntityFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }

    const { record: extraRecord, error: extraError } = extraRowsToRecord(extraRows)
    if (extraError) {
      setSaveError(extraError)
      return
    }

    setSaving(true)
    onSubmittingChange(true)
    setSaveError(null)
    try {
      const updated = await updateEntity(gameId, detail.id, {
        type: values.type,
        name: values.name.trim(),
        folderPath: values.folderPath?.trim() ?? '',
        aliases: values.aliases ?? [],
        faction: values.faction?.trim() ?? '',
        summary: values.summary?.trim() ?? '',
        personalitySpeech: values.personalitySpeech?.trim() ?? '',
        visualAnchor: values.visualAnchor?.trim() ?? '',
        extra: extraRecord,
      })
      setDetail(updated)
      syncFormFromDetail(updated)
      onDetailLoaded(updated)
      message.success(`已保存「${updated.name}」`)
      await onUpdated(updated)
    } catch (err: unknown) {
      if (err instanceof ApiError) {
        setSaveError(err.message)
      } else {
        setSaveError(err instanceof Error ? err.message : '保存实体失败')
      }
    } finally {
      setSaving(false)
      onSubmittingChange(false)
    }
  }, [
    detail,
    extraRows,
    form,
    gameId,
    message,
    onDetailLoaded,
    onSubmittingChange,
    onUpdated,
    syncFormFromDetail,
  ])

  useEffect(() => {
    saveRef.current = handleSave
    return () => {
      saveRef.current = null
    }
  }, [handleSave, saveRef])

  const handleRelationsChanged = useCallback(async () => {
    try {
      const refreshed = await getEntity(gameId, entityId)
      setDetail(refreshed)
      onDetailLoaded(refreshed)
    } catch {
      // Keep current detail if silent refresh fails.
    }
    await onRelationsMutated()
  }, [entityId, gameId, onDetailLoaded, onRelationsMutated])

  if (loading) {
    return (
      <div className="glh-drawer-split">
        <div className="glh-drawer-main-col">
          <Skeleton active paragraph={{ rows: 9 }} />
        </div>
        <div className="glh-drawer-assets-col">
          <Skeleton active paragraph={{ rows: 5 }} />
        </div>
      </div>
    )
  }

  if (loadError || !detail) {
    return (
      <Alert
        type="error"
        showIcon
        title="无法加载实体详情"
        description={loadError ?? '该实体可能已被删除。'}
        action={
          <Button
            size="small"
            onClick={() => {
              setLoading(true)
              setLoadError(null)
              setReloadTick((prev) => prev + 1)
            }}
          >
            重试
          </Button>
        }
      />
    )
  }

  return (
    <div className="glh-drawer-split">
      <div className="glh-drawer-main-col">
        {saveError ? (
          <Alert
            type="error"
            showIcon
            style={{ marginBottom: 14 }}
            title={saveError}
          />
        ) : null}

        <Form
          form={form}
          layout="vertical"
          requiredMark="optional"
          onValuesChange={() => onDirtyChange(true)}
        >
          <EntityFormFields
            form={form}
            disabled={saving}
            factionSuggestions={factionSuggestions}
            allEntities={allEntities}
            currentEntityId={detail.id}
            initialPersonalitySpeech={detail.personalitySpeech}
            extraRows={extraRows}
            onExtraChange={setExtraRows}
            onDirty={() => onDirtyChange(true)}
          />
        </Form>

        {isDirty ? (
          <div className="glh-dirty-bar">
            <Text type="secondary" style={{ fontSize: 12.5 }}>
              基础设定有未保存的更改
            </Text>
            <Space size={8}>
              <Button
                size="small"
                icon={<RotateCcw size={13} strokeWidth={1.75} />}
                disabled={saving}
                onClick={() => syncFormFromDetail(detail)}
              >
                撤销更改
              </Button>
              <Button
                size="small"
                type="primary"
                loading={saving}
                icon={<Save size={13} strokeWidth={1.75} />}
                onClick={() => void handleSave()}
              >
                保存设定
              </Button>
            </Space>
          </div>
        ) : null}

        <Divider style={{ margin: '20px 0 18px' }} />

        <EntityRelationsPanel
          gameId={gameId}
          entity={detail}
          allEntities={allEntities}
          onRelationsChanged={handleRelationsChanged}
          onNavigateEntity={onNavigateEntity}
        />
      </div>

      <EntityAssetsPanel
        gameId={gameId}
        entity={detail}
        onAssetsChanged={handleRelationsChanged}
      />
    </div>
  )
}

export function EntityDrawer({
  gameId,
  open,
  mode,
  entityId,
  initialCreateType,
  prefetchedDetail,
  allEntities,
  factionSuggestions,
  navHistory,
  onClose,
  onCreated,
  onUpdated,
  onRelationsMutated,
  onNavigateEntity,
  onNavigateBack,
  onRequestDelete,
}: EntityDrawerProps) {
  const navigate = useNavigate()
  const { modal } = AntdApp.useApp()
  const [isDirty, setIsDirty] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [activeDetail, setActiveDetail] = useState<EntityDetail | null>(null)
  const createSubmitRef = useRef<((keepEditing: boolean) => Promise<void>) | null>(null)
  const editSaveRef = useRef<(() => Promise<void>) | null>(null)

  const confirmDiscardIfDirty = useCallback(
    (action: () => void) => {
      if (submitting) return
      if (!isDirty) {
        action()
        return
      }
      modal.confirm({
        title: '放弃未保存的更改？',
        content: '当前表单存在尚未保存的内容，继续操作将会丢失这些修改。',
        okText: '放弃更改',
        cancelText: '继续编辑',
        okButtonProps: { danger: true },
        onOk: () => {
          setIsDirty(false)
          action()
        },
      })
    },
    [isDirty, modal, submitting],
  )

  const handleCloseAttempt = () => {
    confirmDiscardIfDirty(() => {
      setActiveDetail(null)
      onClose()
    })
  }

  const handleNavigateAttempt = (nextEntityId: string) => {
    confirmDiscardIfDirty(() => {
      onNavigateEntity(nextEntityId)
    })
  }

  const handleBackAttempt = () => {
    confirmDiscardIfDirty(() => {
      onNavigateBack()
    })
  }

  const currentSummaryItem = useMemo(() => {
    if (mode !== 'edit' || !entityId) return null
    if (activeDetail && activeDetail.id === entityId) return activeDetail
    return allEntities.find((item) => item.id === entityId) ?? null
  }, [activeDetail, allEntities, entityId, mode])

  const drawerTitle =
    mode === 'create' ? (
      <span>新建实体</span>
    ) : (
      <Space size={8} align="center" wrap>
        {navHistory.length > 0 ? (
          <Button
            type="text"
            size="small"
            icon={<ArrowLeft size={14} strokeWidth={1.75} />}
            onClick={handleBackAttempt}
            style={{ paddingInline: 6 }}
          >
            返回上一实体
          </Button>
        ) : null}
        {currentSummaryItem ? (
          <>
            <Tag variant="outlined" style={{ marginInlineEnd: 0 }}>
              {ENTITY_TYPE_CONFIG[currentSummaryItem.type].label}
            </Tag>
            <span>{currentSummaryItem.name}</span>
          </>
        ) : (
          <span>实体详情</span>
        )}
      </Space>
    )

  const drawerFooter =
    mode === 'create' ? (
      <div className="glh-drawer-footer-row">
        <div />
        <Space size={8}>
          <Button disabled={submitting} onClick={handleCloseAttempt}>
            取消
          </Button>
          <Button
            disabled={submitting}
            onClick={() => void createSubmitRef.current?.(false)}
          >
            创建并关闭
          </Button>
          <Button
            type="primary"
            loading={submitting}
            onClick={() => void createSubmitRef.current?.(true)}
          >
            创建并继续编辑
          </Button>
        </Space>
      </div>
    ) : (
      <div className="glh-drawer-footer-row">
        <div>
          {currentSummaryItem ? (
            <Button
              danger
              type="text"
              disabled={submitting}
              icon={<Trash2 size={14} strokeWidth={1.75} />}
              onClick={() => onRequestDelete(currentSummaryItem)}
            >
              删除实体
            </Button>
          ) : null}
        </div>
        <Space size={8}>
          <Button disabled={submitting} onClick={handleCloseAttempt}>
            关闭
          </Button>
          <Button
            type="primary"
            loading={submitting}
            disabled={!currentSummaryItem}
            icon={<Save size={14} strokeWidth={1.75} />}
            onClick={() => void editSaveRef.current?.()}
          >
            保存设定
          </Button>
        </Space>
      </div>
    )

  const handleOpenCharacterDetailPage = () => {
    if (!currentSummaryItem || currentSummaryItem.type !== 'character') return
    const targetId = currentSummaryItem.id
    confirmDiscardIfDirty(() => {
      setActiveDetail(null)
      onClose()
      navigate(buildCharacterDetailPath(gameId, targetId))
    })
  }

  const drawerExtra =
    mode === 'edit' && currentSummaryItem?.type === 'character' ? (
      <Button
        size="small"
        icon={<ExternalLink size={13} strokeWidth={1.75} />}
        onClick={handleOpenCharacterDetailPage}
      >
        打开角色详情页
      </Button>
    ) : null

  return (
    <Drawer
      title={drawerTitle}
      extra={drawerExtra}
      open={open}
      size={mode === 'create' ? 560 : 860}
      destroyOnHidden
      mask={{ closable: !submitting }}
      afterOpenChange={(visible) => {
        if (!visible) {
          setIsDirty(false)
          setSubmitting(false)
          setActiveDetail(null)
        }
      }}
      onClose={handleCloseAttempt}
      footer={drawerFooter}
      styles={{
        body: {
          padding: mode === 'create' ? '20px 24px' : '20px 24px 28px',
        },
      }}
    >
      {open && mode === 'create' ? (
        <CreateFormBody
          key={`create-${gameId}-${initialCreateType}`}
          gameId={gameId}
          initialType={initialCreateType}
          allEntities={allEntities}
          factionSuggestions={factionSuggestions}
          onDirtyChange={setIsDirty}
          onSubmittingChange={setSubmitting}
          onCreated={onCreated}
          submitRef={createSubmitRef}
        />
      ) : null}

      {open && mode === 'edit' && entityId ? (
        <EditWorkspaceBody
          key={`edit-${gameId}-${entityId}`}
          gameId={gameId}
          entityId={entityId}
          prefetchedDetail={prefetchedDetail}
          allEntities={allEntities}
          factionSuggestions={factionSuggestions}
          isDirty={isDirty}
          onDirtyChange={setIsDirty}
          onSubmittingChange={setSubmitting}
          onDetailLoaded={setActiveDetail}
          onUpdated={onUpdated}
          onRelationsMutated={onRelationsMutated}
          onNavigateEntity={handleNavigateAttempt}
          saveRef={editSaveRef}
        />
      ) : null}
    </Drawer>
  )
}
