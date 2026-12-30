import { Button, Input, Space, Tooltip, Typography } from 'antd'
import { Plus, Trash2 } from 'lucide-react'
import { nextExtraRowUid, type ExtraEntryRow } from '../utils/entityExtra'

const { Text } = Typography

interface EntityExtraEditorProps {
  rows: ExtraEntryRow[]
  disabled?: boolean
  onChange: (nextRows: ExtraEntryRow[]) => void
}

export function EntityExtraEditor({
  rows,
  disabled = false,
  onChange,
}: EntityExtraEditorProps) {
  const handleAddRow = () => {
    onChange([
      ...rows,
      {
        uid: nextExtraRowUid(),
        key: '',
        valueText: '',
        isJsonValue: false,
      },
    ])
  }

  const handleUpdateRow = (
    uid: string,
    patch: Partial<Pick<ExtraEntryRow, 'key' | 'valueText' | 'isJsonValue'>>,
  ) => {
    onChange(rows.map((row) => (row.uid === uid ? { ...row, ...patch } : row)))
  }

  const handleRemoveRow = (uid: string) => {
    onChange(rows.filter((row) => row.uid !== uid))
  }

  return (
    <div className="glh-extra-editor">
      <div className="glh-extra-editor-head">
        <div>
          <Text strong style={{ fontSize: 13.5 }}>
            自定义扩展属性（可选）
          </Text>
          <Text
            type="secondary"
            style={{ display: 'block', fontSize: 12, marginTop: 2 }}
          >
            补充武器、职阶、首次出场章节、身高年龄等结构化键值信息（写入 extra_json）。
          </Text>
        </div>
        <Button
          size="small"
          disabled={disabled}
          icon={<Plus size={14} strokeWidth={1.75} />}
          onClick={handleAddRow}
        >
          添加属性
        </Button>
      </div>

      {rows.length === 0 ? (
        <div className="glh-extra-empty">
          <Text type="secondary" style={{ fontSize: 12.5 }}>
            暂无扩展属性，点击右上角「添加属性」按需补充。
          </Text>
        </div>
      ) : (
        <Space orientation="vertical" size={8} style={{ width: '100%' }}>
          {rows.map((row) => (
            <div key={row.uid} className="glh-extra-row">
              <Input
                value={row.key}
                disabled={disabled}
                maxLength={80}
                placeholder="属性名，如：武器"
                onChange={(e) => handleUpdateRow(row.uid, { key: e.target.value })}
              />
              <Input
                value={row.valueText}
                disabled={disabled}
                placeholder="属性值，如：如意金箍棒"
                onChange={(e) =>
                  handleUpdateRow(row.uid, {
                    valueText: e.target.value,
                    isJsonValue: false,
                  })
                }
              />
              <Tooltip title="删除此属性">
                <Button
                  type="text"
                  danger
                  size="small"
                  disabled={disabled}
                  aria-label="删除扩展属性"
                  icon={<Trash2 size={14} strokeWidth={1.75} />}
                  onClick={() => handleRemoveRow(row.uid)}
                />
              </Tooltip>
            </div>
          ))}
        </Space>
      )}
    </div>
  )
}
