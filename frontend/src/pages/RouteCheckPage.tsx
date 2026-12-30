import { Link, useLocation } from 'react-router'
import { Button, Card, Descriptions, Layout, Space, Typography } from 'antd'
import { ArrowLeft, BookOpen } from 'lucide-react'

const { Header, Content } = Layout
const { Title, Paragraph, Text } = Typography

export function RouteCheckPage() {
  const location = useLocation()

  return (
    <Layout className="glh-page-shell">
      <Header className="glh-header">
        <Link to="/" className="glh-brand">
          <BookOpen size={18} strokeWidth={1.75} />
          <span>GameLoreHub</span>
        </Link>
        <Link to="/">
          <Button icon={<ArrowLeft size={16} strokeWidth={1.75} />}>返回首页</Button>
        </Link>
      </Header>

      <Content className="glh-content">
        <Card className="glh-card" title="SPA 客户端路由与刷新回退验证">
          <Space orientation="vertical" size={16} style={{ width: '100%' }}>
            <Title level={4} style={{ margin: 0 }}>
              前端路由命中正常
            </Title>
            <Paragraph className="glh-prose" style={{ margin: 0 }}>
              在单进程生产模式下，直接刷新此深层路径将由 FastAPI 回退返回前端入口页，并由 React Router 接管渲染。
            </Paragraph>
            <Descriptions
              bordered
              size="small"
              column={1}
              items={[
                {
                  key: 'pathname',
                  label: '当前路径',
                  children: <Text code>{location.pathname}</Text>,
                },
              ]}
            />
          </Space>
        </Card>
      </Content>
    </Layout>
  )
}
