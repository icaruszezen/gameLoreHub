import { useMemo } from 'react'
import { useLocation, useNavigate } from 'react-router'
import { Button, Card, Empty, Space, Typography } from 'antd'
import { ArrowLeft } from 'lucide-react'
import { useHeaderActions } from '../context/headerActionsContext'

const { Text } = Typography

export function NotFoundPage() {
  const location = useLocation()
  const navigate = useNavigate()

  const headerActions = useMemo(
    () => (
      <Button
        icon={<ArrowLeft size={15} strokeWidth={1.75} />}
        onClick={() => navigate('/')}
      >
        返回大厅
      </Button>
    ),
    [navigate],
  )
  useHeaderActions(headerActions)

  return (
    <div className="glh-page-container--narrow">
      <Card className="glh-card">
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description={
            <Space orientation="vertical" size={4}>
              <Text strong>未找到该页面</Text>
              <Text type="secondary">
                请求路径 <Text code>{location.pathname}</Text> 不存在。
              </Text>
            </Space>
          }
        >
          <Button type="primary" onClick={() => navigate('/')}>
            返回游戏项目大厅
          </Button>
        </Empty>
      </Card>
    </div>
  )
}
