import { useState } from 'react'
import { Alert, Form, Input, Modal, Select } from 'antd'
import { ApiError } from '../api/client'
import {
  DOCUMENT_CATEGORY_LABELS,
  DOCUMENT_CATEGORY_LIST,
  updateDocument,
  type DocumentCategory,
  type DocumentDetail,
  type DocumentItem,
} from '../api/documents'

interface DocumentEditModalProps {
  gameId: string
  document: DocumentItem | null
  open: boolean
  onClose: () => void
  onSaved: (updated: DocumentDetail) => Promise<void> | void
}

interface EditFormValues {
  title: string
  category: DocumentCategory
  folderPath?: string
}

export function DocumentEditModal({
  gameId,
  document,
  open,
  onClose,
  onSaved,
}: DocumentEditModalProps) {
  return (
    <DocumentEditModalInner
      key={open && document ? `${document.id}-${document.updatedAt}` : 'closed'}
      gameId={gameId}
      document={document}
      open={open}
      onClose={onClose}
      onSaved={onSaved}
    />
  )
}

function DocumentEditModalInner({
  gameId,
  document,
  open,
  onClose,
  onSaved,
}: DocumentEditModalProps) {
  const [form] = Form.useForm<EditFormValues>()
  const [saving, setSaving] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  const handleSubmit = async () => {
    if (!document) return
    let values: EditFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    setErrorMsg(null)
    setSaving(true)
    try {
      const updated = await updateDocument(gameId, document.id, {
        title: values.title.trim(),
        category: values.category,
        folderPath: values.folderPath?.trim() ?? '',
      })
      await onSaved(updated)
      onClose()
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.message : '保存文档信息失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open={open}
      title="编辑文档信息"
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      destroyOnHidden
      onCancel={() => {
        if (!saving) onClose()
      }}
      onOk={() => void handleSubmit()}
    >
      {errorMsg ? (
        <Alert type="error" showIcon title={errorMsg} style={{ marginBottom: 14 }} />
      ) : null}

      <Form<EditFormValues>
        form={form}
        layout="vertical"
        initialValues={{
          title: document?.title ?? '',
          category: document?.category ?? 'worldview',
          folderPath: document?.folderPath ?? '',
        }}
      >
        <Form.Item
          label="文档标题"
          name="title"
          rules={[
            { required: true, message: '请输入文档标题' },
            { whitespace: true, message: '文档标题不能为空白' },
            { max: 255, message: '文档标题不能超过 255 个字符' },
          ]}
        >
          <Input placeholder="输入文档标题" maxLength={255} />
        </Form.Item>

        <Form.Item
          label="文档分类"
          name="category"
          rules={[{ required: true, message: '请选择文档分类' }]}
        >
          <Select
            options={DOCUMENT_CATEGORY_LIST.map((cat) => ({
              value: cat,
              label: DOCUMENT_CATEGORY_LABELS[cat],
            }))}
          />
        </Form.Item>

        <Form.Item
          label="目录层级路径（可选）"
          name="folderPath"
          extra="支持使用 / 分隔多级目录，例如：剧情/主线/第一章；留空表示根目录。"
          rules={[{ max: 300, message: '目录路径不能超过 300 个字符' }]}
        >
          <Input placeholder="例如：剧情/主线/第一章" maxLength={300} />
        </Form.Item>
      </Form>
    </Modal>
  )
}
