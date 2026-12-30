import { useState } from 'react'
import { Button, Progress, Space, Tag, Tooltip, Typography } from 'antd'
import {
  Ban,
  ChevronDown,
  ChevronUp,
  DatabaseZap,
  RotateCw,
  ScanEye,
  X,
} from 'lucide-react'
import {
  isJobActive,
  JOB_STATUS_LABELS,
  JOB_TYPE_LABELS,
  type JobItem,
} from '../api/jobs'

const { Text } = Typography

interface AssetJobsBannerProps {
  job: JobItem
  cancelling?: boolean
  retrying?: boolean
  onCancel: (jobId: string) => void
  onRetryFailed?: (assetIds: string[]) => void
  onOpenAsset?: (assetId: string) => void
  onDismiss?: () => void
}

export function AssetJobsBanner({
  job,
  cancelling = false,
  retrying = false,
  onCancel,
  onRetryFailed,
  onOpenAsset,
  onDismiss,
}: AssetJobsBannerProps) {
  const [errorsExpanded, setErrorsExpanded] = useState(false)
  const active = isJobActive(job.status)
  const hasErrors = job.errors.length > 0
  const isPartialFail = job.status === 'done' && job.failed > 0

  const tagColor =
    job.status === 'error'
      ? 'error'
      : isPartialFail
        ? 'warning'
        : job.status === 'done'
          ? 'success'
          : job.status === 'cancelled'
            ? 'default'
            : 'processing'

  const progressStatus =
    job.status === 'error'
      ? 'exception'
      : job.status === 'done' && !isPartialFail
        ? 'success'
        : active
          ? 'active'
          : 'normal'

  const titleIcon =
    job.type === 'rebuild_vectors' ? (
      <DatabaseZap size={15} strokeWidth={1.75} />
    ) : (
      <ScanEye size={15} strokeWidth={1.75} />
    )

  return (
    <div className="glh-job-banner" role="status" aria-live="polite">
      <div className="glh-job-banner-top">
        <Space size={8} align="center" wrap>
          <span className="glh-inline-icon" style={{ color: 'var(--glh-text-secondary)' }}>
            {titleIcon}
          </span>
          <Text strong style={{ fontSize: 13.5 }}>
            {JOB_TYPE_LABELS[job.type]}
          </Text>
          <Tag color={tagColor} variant="outlined" style={{ marginInlineEnd: 0 }}>
            {isPartialFail ? '部分失败' : JOB_STATUS_LABELS[job.status]}
          </Tag>
          <Text type="secondary" style={{ fontSize: 12.5 }}>
            {job.total > 0
              ? `已处理 ${job.processed} / ${job.total}${job.failed > 0 ? `（失败 ${job.failed}）` : ''}`
              : job.message}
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
              失败明细（{job.errors.length}）
            </Button>
          ) : null}

          {!active &&
          job.type === 'vlm_batch' &&
          job.failedAssetIds.length > 0 &&
          onRetryFailed ? (
            <Button
              size="small"
              loading={retrying}
              icon={<RotateCw size={13} strokeWidth={1.75} />}
              onClick={() => onRetryFailed(job.failedAssetIds)}
            >
              重试失败项（{job.failedAssetIds.length}）
            </Button>
          ) : null}

          {active ? (
            <Button
              size="small"
              danger
              loading={cancelling}
              icon={<Ban size={13} strokeWidth={1.75} />}
              onClick={() => onCancel(job.id)}
            >
              取消任务
            </Button>
          ) : onDismiss ? (
            <Tooltip title="收起任务提示">
              <Button
                size="small"
                type="text"
                aria-label="收起任务提示"
                icon={<X size={14} strokeWidth={1.75} />}
                onClick={onDismiss}
              />
            </Tooltip>
          ) : null}
        </Space>
      </div>

      <div className="glh-job-banner-progress">
        <Progress
          percent={job.progress}
          size="small"
          status={progressStatus}
          showInfo={job.total > 0}
        />
        {job.message ? (
          <Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 2 }}>
            {job.message}
          </Text>
        ) : null}
      </div>

      {errorsExpanded && hasErrors ? (
        <div className="glh-job-error-list">
          {job.errors.map((err, idx) => (
            <div key={`${err.assetId ?? 'err'}-${idx}`} className="glh-job-error-row">
              {err.assetId && onOpenAsset ? (
                <button
                  type="button"
                  className="glh-job-error-link"
                  onClick={() => onOpenAsset(err.assetId!)}
                >
                  {err.label || err.assetId}
                </button>
              ) : (
                <Text strong style={{ fontSize: 12.5 }}>
                  {err.label || '任务异常'}
                </Text>
              )}
              <Text type="danger" style={{ fontSize: 12.5, wordBreak: 'break-word' }}>
                {err.error}
              </Text>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  )
}
