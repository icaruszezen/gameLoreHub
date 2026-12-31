import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Alert,
  App as AntdApp,
  AutoComplete,
  Button,
  Drawer,
  Form,
  Input,
  Select,
  Space,
  Tag,
} from 'antd'
import { Save } from 'lucide-react'
import { ApiError } from '../api/client'
import {
  createEntity,
  ENTITY_TYPE_CONFIG,
  updateEntity,
  type EntityDetail,
  type EntityListItem,
} from '../api/entities'
import { EntityExtraEditor } from './EntityExtraEditor'
import {
  extraRowsToRecord,
  recordToExtraRows,
  type ExtraEntryRow,
} from '../utils/entityExtra'

interface CharacterFormValues {
  name: string
  folderPath?: string
  aliases?: string[]
  faction?: string
  summary?: string
  personalitySpeech?: string
  visualAnchor?: string
}

export interface CharacterFormDrawerProps {
  gameId: string
  open: boolean
  mode: 'create' | 'edit'
  character: EntityListItem | EntityDetail | null
  allEntities: EntityListItem[]
  factionSuggestions: string[]
  onClose: () => void
  onCreated?: (created: EntityDetail, openDetailAfter: boolean) => Promise<void> | void
  onUpdated?: (updated: EntityDetail) => Promise<void> | void
}

interface CharacterFormBodyProps {
  gameId: string
  mode: 'create' | 'edit'
  character: EntityListItem | EntityDetail | null
  allEntities: EntityListItem[]
  factionSuggestions: string[]
  onDirtyChange: (dirty: boolean) => void
  onSubmittingChange: (submitting: boolean) => void
  onCreated?: (created: EntityDetail, openDetailAfter: boolean) => Promise<void> | void
  onUpdated?: (updated: EntityDetail) => Promise<void> | void
  submitRef: React.MutableRefObject<((openDetailAfter?: boolean) => Promise<void>) | null>
}

function CharacterFormBody({
  gameId,
  mode,
  character,
  allEntities,
  factionSuggestions,
  onDirtyChange,
  onSubmittingChange,
  onCreated,
  onUpdated,
  submitRef,
}: CharacterFormBodyProps) {
  const [form] = Form.useForm<CharacterFormValues>()
  const [extraRows, setExtraRows] = useState<ExtraEntryRow[]>(() =>
    mode === 'edit' && character ? recordToExtraRows(character.extra) : [],
  )
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)

  const initialValues = useMemo<CharacterFormValues>(
    () =>
      mode === 'edit' && character
        ? {
            name: character.name,
            folderPath: character.folderPath ?? '',
            aliases: character.aliases,
            faction: character.faction,
            summary: character.summary,
            personalitySpeech: character.personalitySpeech,
            visualAnchor: character.visualAnchor,
          }
        : {
            name: '',
            folderPath: '',
            aliases: [],
            faction: '',
            summary: '',
            personalitySpeech: '',
            visualAnchor: '',
          },
    [character, mode],
  )

  const watchedName = Form.useWatch('name', form) ?? ''
  const fieldConfig = ENTITY_TYPE_CONFIG.character

  const duplicateCharacters = useMemo(() => {
    const cleaned = watchedName.trim().toLowerCase()
    if (!cleaned) return []
    const currentId = mode === 'edit' ? character?.id ?? null : null
    return allEntities.filter(
      (item) =>
        item.id !== currentId &&
        item.type === 'character' &&
        item.name.trim().toLowerCase() === cleaned,
    )
  }, [allEntities, character?.id, mode, watchedName])

  const factionAutoOptions = useMemo(
    () => factionSuggestions.map((value) => ({ value })),
    [factionSuggestions],
  )

  const handleSubmit = useCallback(
    async (openDetailAfter = false) => {
      let values: CharacterFormValues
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
        if (mode === 'create') {
          const created = await createEntity(gameId, {
            type: 'character',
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
          await onCreated?.(created, openDetailAfter)
        } else if (character) {
          const updated = await updateEntity(gameId, character.id, {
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
          await onUpdated?.(updated)
        }
      } catch (err: unknown) {
        if (err instanceof ApiError) {
          setSubmitError(err.message)
        } else {
          setSubmitError(
            err instanceof Error
              ? err.message
              : mode === 'create'
                ? '创建角色失败'
                : '保存角色资料失败',
          )
        }
      } finally {
        setSubmitting(false)
        onSubmittingChange(false)
      }
    },
    [
      character,
      extraRows,
      form,
      gameId,
      mode,
      onCreated,
      onDirtyChange,
      onSubmittingChange,
      onUpdated,
    ],
  )

  useEffect(() => {
    submitRef.current = handleSubmit
    return () => {
      submitRef.current = null
    }
  }, [handleSubmit, submitRef])

  return (
    <Space orientation="vertical" size={14} style={{ width: '100%' }}>
      {submitError ? <Alert type="error" showIcon title={submitError} /> : null}

      {duplicateCharacters.length > 0 ? (
        <Alert
          type="info"
          showIcon
          title={`当前游戏内已有 ${duplicateCharacters.length} 位同名角色`}
          description="系统以不可变 UUID 区分实体，允许同名存在（例如不同形态或阶段）；如非刻意区分请确认是否重复录入。"
        />
      ) : null}

      <Form
        form={form}
        layout="vertical"
        requiredMark="optional"
        initialValues={initialValues}
        onValuesChange={() => onDirtyChange(true)}
      >
        <Form.Item
          name="name"
          label="角色名称"
          rules={[
            { required: true, whitespace: true, message: '请输入角色名称' },
            { max: 120, message: '角色名称最多 120 个字符' },
          ]}
          style={{ marginBottom: 14 }}
        >
          <Input
            disabled={submitting}
            maxLength={120}
            showCount
            placeholder={fieldConfig.namePlaceholder}
          />
        </Form.Item>

        <div className="glh-entity-form-mid-row">
          <Form.Item
            name="aliases"
            label="别名 / 英文名 / 称号"
            extra="回车添加，便于检索与跨语种称呼匹配。"
            style={{ marginBottom: 14 }}
          >
            <Select
              mode="tags"
              disabled={submitting}
              tokenSeparators={[',', '，']}
              placeholder="例如：Perlica、监督"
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
              disabled={submitting}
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
          label="目录层级路径"
          extra="使用 / 分隔层级，例如：角色/主角团（留空归入根目录）。"
          rules={[{ max: 300, message: '目录路径最多 300 个字符' }]}
          style={{ marginBottom: 14 }}
        >
          <Input
            disabled={submitting}
            maxLength={300}
            placeholder="例如：角色/主角团"
          />
        </Form.Item>

        <Form.Item
          name="summary"
          label={fieldConfig.summaryLabel}
          rules={[{ max: 4000, message: '简介最多 4000 个字符' }]}
          style={{ marginBottom: 14 }}
        >
          <Input.TextArea
            disabled={submitting}
            rows={4}
            maxLength={4000}
            showCount
            placeholder={fieldConfig.summaryPlaceholder}
          />
        </Form.Item>

        <Form.Item
          name="personalitySpeech"
          label="性格与口癖"
          extra="记录说话节奏、常用口头禅、典型台词与处事原则。"
          rules={[{ max: 4000, message: '性格与口癖最多 4000 个字符' }]}
          style={{ marginBottom: 14 }}
        >
          <Input.TextArea
            disabled={submitting}
            rows={4}
            maxLength={4000}
            showCount
            placeholder="例如：言辞克制冷静，习惯短句陈述事实，危急时刻优先保护同伴。"
          />
        </Form.Item>

        <Form.Item
          name="visualAnchor"
          label={fieldConfig.visualAnchorLabel}
          extra={
            <span style={{ display: 'block', paddingRight: 96 }}>
              {fieldConfig.visualAnchorExtra}
            </span>
          }
          rules={[{ max: 4000, message: '视觉锚点最多 4000 个字符' }]}
          style={{ marginBottom: 14 }}
        >
          <Input.TextArea
            disabled={submitting}
            rows={4}
            maxLength={4000}
            showCount
            placeholder={fieldConfig.visualAnchorPlaceholder}
          />
        </Form.Item>

        <EntityExtraEditor
          rows={extraRows}
          disabled={submitting}
          onChange={(nextRows) => {
            setExtraRows(nextRows)
            onDirtyChange(true)
          }}
        />
      </Form>
    </Space>
  )
}

export function CharacterFormDrawer({
  gameId,
  open,
  mode,
  character,
  allEntities,
  factionSuggestions,
  onClose,
  onCreated,
  onUpdated,
}: CharacterFormDrawerProps) {
  const { modal } = AntdApp.useApp()
  const [isDirty, setIsDirty] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const submitRef = useRef<((openDetailAfter?: boolean) => Promise<void>) | null>(null)

  const handleCloseAttempt = useCallback(() => {
    if (submitting) return
    if (!isDirty) {
      onClose()
      return
    }
    modal.confirm({
      title: '放弃未保存的更改？',
      content: '当前角色表单存在尚未保存的内容，继续关闭将丢失这些修改。',
      okText: '放弃更改',
      cancelText: '继续编辑',
      okButtonProps: { danger: true },
      onOk: () => {
        setIsDirty(false)
        onClose()
      },
    })
  }, [isDirty, modal, onClose, submitting])

  const drawerTitle =
    mode === 'create' ? (
      <span>新建人物角色</span>
    ) : (
      <Space size={8} align="center">
        <Tag variant="outlined" style={{ marginInlineEnd: 0 }}>
          编辑资料
        </Tag>
        <span>{character?.name ?? '人物角色'}</span>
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
            onClick={() => void submitRef.current?.(false)}
          >
            创建并留在列表
          </Button>
          <Button
            type="primary"
            loading={submitting}
            onClick={() => void submitRef.current?.(true)}
          >
            创建并进入详情页
          </Button>
        </Space>
      </div>
    ) : (
      <div className="glh-drawer-footer-row">
        <div />
        <Space size={8}>
          <Button disabled={submitting} onClick={handleCloseAttempt}>
            取消
          </Button>
          <Button
            type="primary"
            loading={submitting}
            icon={<Save size={14} strokeWidth={1.75} />}
            onClick={() => void submitRef.current?.(false)}
          >
            保存资料
          </Button>
        </Space>
      </div>
    )

  const bodyKey =
    mode === 'edit' && character
      ? `edit-${gameId}-${character.id}-${character.updatedAt}`
      : `create-${gameId}`

  return (
    <Drawer
      title={drawerTitle}
      open={open}
      size={600}
      destroyOnHidden
      mask={{ closable: !submitting }}
      afterOpenChange={(visible) => {
        if (!visible) {
          setIsDirty(false)
          setSubmitting(false)
        }
      }}
      onClose={handleCloseAttempt}
      footer={drawerFooter}
      styles={{ body: { padding: '20px 24px 28px' } }}
    >
      {open ? (
        <CharacterFormBody
          key={bodyKey}
          gameId={gameId}
          mode={mode}
          character={character}
          allEntities={allEntities}
          factionSuggestions={factionSuggestions}
          onDirtyChange={setIsDirty}
          onSubmittingChange={setSubmitting}
          onCreated={onCreated}
          onUpdated={onUpdated}
          submitRef={submitRef}
        />
      ) : null}
    </Drawer>
  )
}
