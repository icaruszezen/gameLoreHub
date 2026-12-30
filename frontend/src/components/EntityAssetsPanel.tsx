import { Image, Space, Tag, Tooltip, Typography } from 'antd'
import { Image as ImageIcon, Layers } from 'lucide-react'
import { ASSET_ROLE_LABELS, type EntityDetail } from '../api/entities'

const { Text } = Typography

function formatDateTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString('zh-CN', { hour12: false })
}

interface EntityAssetsPanelProps {
  entity: EntityDetail
}

export function EntityAssetsPanel({ entity }: EntityAssetsPanelProps) {
  return (
    <div className="glh-drawer-assets-col">
      <div className="glh-panel-section-head">
        <Space size={6} align="center">
          <span className="glh-inline-icon" style={{ color: 'var(--glh-text-secondary)' }}>
            <ImageIcon size={15} strokeWidth={1.75} />
          </span>
          <Text strong style={{ fontSize: 14 }}>
            关联视觉素材
          </Text>
          <span className="glh-stat-pill">{entity.assetCount}</span>
        </Space>
      </div>

      {entity.assets.length > 0 ? (
        <Image.PreviewGroup>
          <div className="glh-drawer-asset-grid">
            {entity.assets.map((asset) => {
              const isCover = entity.effectiveCoverAssetId === asset.assetId
              return (
                <div
                  key={`${asset.assetId}-${asset.assetRole}`}
                  className="glh-drawer-asset-card"
                >
                  <div className="glh-drawer-asset-thumb">
                    <Image
                      src={asset.thumbUrl}
                      alt={asset.originalName}
                      preview={{ src: asset.fileUrl }}
                      style={{ width: '100%', height: '100%', objectFit: 'cover' }}
                    />
                  </div>
                  <div className="glh-drawer-asset-meta">
                    <Space size={4} wrap>
                      <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11.5 }}>
                        {ASSET_ROLE_LABELS[asset.assetRole]}
                      </Tag>
                      {isCover ? (
                        <Tag variant="outlined" style={{ marginInlineEnd: 0, fontSize: 11.5 }}>
                          封面
                        </Tag>
                      ) : null}
                    </Space>
                    <Tooltip title={asset.note || asset.vlmCaption || asset.originalName}>
                      <Text
                        type="secondary"
                        ellipsis
                        style={{ fontSize: 12, display: 'block', marginTop: 4 }}
                      >
                        {asset.note || asset.vlmCaption || asset.originalName}
                      </Text>
                    </Tooltip>
                  </div>
                </div>
              )
            })}
          </div>
        </Image.PreviewGroup>
      ) : null}

      <div className="glh-asset-slot-placeholder">
        <div className="glh-asset-slot-icon">
          <Layers size={18} strokeWidth={1.75} />
        </div>
        <Text strong style={{ fontSize: 13.5 }}>
          {entity.assets.length > 0
            ? '素材上传与用途绑定即将接入'
            : '预留关联图片面板位'}
        </Text>
        <Text
          type="secondary"
          style={{ fontSize: 12.5, lineHeight: 1.65, textAlign: 'center' }}
        >
          完成视觉素材库（Task 5）后，可在此直接拖拽上传立绘、三视图、场景参考图并标注用途与封面。
        </Text>
      </div>

      <div className="glh-meta-box" style={{ marginTop: 'auto' }}>
        <Space orientation="vertical" size={8} style={{ width: '100%' }}>
          <div>
            <Text type="secondary" style={{ display: 'block', fontSize: 12, marginBottom: 2 }}>
              实体不可变 UUID（API / MCP 寻址）
            </Text>
            <Text code copyable={{ text: entity.id }} style={{ fontSize: 11.5 }}>
              {entity.id}
            </Text>
          </div>
          <div className="glh-meta-kv-row">
            <Text type="secondary" style={{ fontSize: 12 }}>
              创建时间
            </Text>
            <Text type="secondary" style={{ fontSize: 12 }}>
              {formatDateTime(entity.createdAt)}
            </Text>
          </div>
          <div className="glh-meta-kv-row">
            <Text type="secondary" style={{ fontSize: 12 }}>
              最近更新
            </Text>
            <Text type="secondary" style={{ fontSize: 12 }}>
              {formatDateTime(entity.updatedAt)}
            </Text>
          </div>
        </Space>
      </div>
    </div>
  )
}
