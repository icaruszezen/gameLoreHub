import { useEffect, useState } from 'react'
import { Alert, Button, Progress, Space, Tag, Tooltip, Typography } from 'antd'
import {
  Ban,
  ChevronDown,
  ChevronUp,
  DatabaseZap,
  X,
} from 'lucide-react'
import type { GameItem } from '../api/games'
import {
  isJobActive,
  JOB_STATUS_LABELS,
  JOB_TYPE_LABELS,
} from '../api/jobs'
import { useReindex } from '../context/reindexContext'

const { Text } = Typography

interface GlobalReindexBannerProps {
  game: GameItem
}

export function GlobalReindexBanner({ game }: GlobalReindexBannerProps) {
  const {
    triggeringByGame,
    cancellingByJob,
    syncGameReindexJobs,
    triggerGameReindex,
    cancelGameReindex,
    dismissReindexJob,
    getVisibleReindexJob,
  } = useReindex()

  const [errorsExpanded, setErrorsExpanded] = useState(false)

  useEffect(() => {
    void syncGameReindexJobs(game.id)
  }, [game.id, syncGameReindexJobs])

  const visibleJob = getVisibleReindexJob(game.id)
  const isMismatch = game.stats.indexStatus === 'dim_mismatch'
  const triggering = Boolean(triggeringByGame[game.id])

  if (!visibleJob && !isMismatch) {
    return null
  }

  if (visibleJob) {
    const active = isJobActive(visibleJob.status)
    const hasErrors = visibleJob.errors.length > 0
    const isPartialFail = visibleJob.status === 'done' && visibleJob.failed > 0
    const tagColor =
      visibleJob.status === 'error'
        ? 'error'
        : isPartialFail
          ? 'warning'
          : visibleJob.status === 'done'
            ? 'success'
            : visibleJob.status === 'cancelled'
              ? 'default'
              : 'processing'
    const progressStatus =
      visibleJob.status === 'error'
        ? 'exception'
        : visibleJob.status === 'done' && !isPartialFail
          ? 'success'
          : active
            ? 'active'
            : 'normal'

    return (
      <div className="glh-global-reindex-wrap">
        <div className="glh-job-banner" role="status" aria-live="polite" style={{ marginBottom: 0 }}>
          <div className="glh-job-banner-top">
            <Space size={8} align="center" wrap>
              <span className="glh-inline-icon" style={{ color: 'var(--glh-text-secondary)' }}>
                <DatabaseZap size={15} strokeWidth={1.75} />
              </span>
              <Text strong style={{ fontSize: 13.5 }}>
                {JOB_TYPE_LABELS[visibleJob.type]}
              </Text>
              <Tag color={tagColor} variant="outlined" style={{ marginInlineEnd: 0 }}>
                {isPartialFail ? '部分失败' : JOB_STATUS_LABELS[visibleJob.status]}
              </Tag>
              <Text type="secondary" style={{ fontSize: 12.5 }}>
                {visibleJob.total > 0
                  ? `已处理 ${visibleJob.processed} / ${visibleJob.total}${visibleJob.failed > 0 ? `（失败 ${visibleJob.failed}）` : ''}`
                  : visibleJob.message}
              </Text>
            </Space>

            <Space size={6} wrap>
              {hasErrors ? (
                <Button
                  size="small"
                  type="text"
                  icon={
                    errorsExpanded ? (
                      <ChevronUp size={13.5} strokeWidth={1.75} />
                    ) : (
                      <ChevronDown size={13.5} strokeWidth={1.75} />
                    )
                  }
                  onClick={() => setErrorsExpanded((prev) => !prev)}
                >
                  失败明细（{visibleJob.errors.length}）
                </Button>
              ) : null}

              {!active && isMismatch ? (
                <Button
                  size="small"
                  type="primary"
                  loading={triggering}
                  icon={<DatabaseZap size={13} strokeWidth={1.75} />}
                  onClick={() => void triggerGameReindex(game.id)}
                >
                  重新执行重建
                </Button>
              ) : null}

              {active ? (
                <Button
                  size="small"
                  danger
                  loading={Boolean(cancellingByJob[visibleJob.id])}
                  icon={<Ban size={13} strokeWidth={1.75} />}
                  onClick={() => void cancelGameReindex(game.id, visibleJob.id)}
                >
                  取消任务
                </Button>
              ) : (
                <Tooltip title="收起任务提示">
                  <Button
                    size="small"
                    type="text"
                    aria-label="收起任务提示"
                    icon={<X size={14} strokeWidth={1.75} />}
                    onClick={() => dismissReindexJob(game.id, visibleJob.id)}
                  />
                </Tooltip>
              )}
            </Space>
          </div>

          <div className="glh-job-banner-progress">
            <Progress
              percent={visibleJob.progress}
              size="small"
              status={progressStatus}
              showInfo={visibleJob.total > 0}
            />
            {visibleJob.message ? (
              <Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 2 }}>
                {visibleJob.message}
              </Text>
            ) : null}
          </div>

          {errorsExpanded && hasErrors ? (
            <div className="glh-job-error-list">
              {visibleJob.errors.map((err, idx) => (
                <div key={`${err.assetId ?? err.documentId ?? 'err'}-${idx}`} className="glh-job-error-row">
                  <Text strong style={{ fontSize: 12.5 }}>
                    {err.label || '索引重建异常'}
                  </Text>
                  <Text type="danger" style={{ fontSize: 12.5, wordBreak: 'break-word' }}>
                    {err.error}
                  </Text>
                </div>
              ))}
            </div>
          ) : null}
        </div>
      </div>
    )
  }

  return (
    <div className="glh-global-reindex-wrap">
      <Alert
        type="warning"
        showIcon
        title={`向量索引维度不匹配（当前游戏 ${game.stats.embeddingDim ?? '?'} 维 / 全局配置 ${game.stats.globalEmbeddingDim ?? '?'} 维）`}
        description="切换 Embedding 模型或调整向量维度后，语义向量召回与实时同步已暂停（剧情检索自动降级为中文关键词）。点击右侧按钮一键重建当前游戏的剧情切片与视觉素材向量索引。"
        action={
          <Button
            size="small"
            type="primary"
            loading={triggering}
            icon={<DatabaseZap size={13.5} strokeWidth={1.75} />}
            onClick={() => void triggerGameReindex(game.id)}
          >
            一键重建向量索引
          </Button>
        }
      />
    </div>
  )
}
