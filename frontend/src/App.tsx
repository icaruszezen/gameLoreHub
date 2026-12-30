import { App as AntdApp, ConfigProvider } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { BrowserRouter, Route, Routes } from 'react-router'
import { RouteCheckPage } from './pages/RouteCheckPage'
import { WorkspaceReadyPage } from './pages/WorkspaceReadyPage'
import { lightEditorialTheme } from './theme/themeConfig'

export function App() {
  return (
    <ConfigProvider locale={zhCN} theme={lightEditorialTheme}>
      <AntdApp>
        <BrowserRouter>
          <Routes>
            <Route path="/" element={<WorkspaceReadyPage />} />
            <Route path="/system/status" element={<RouteCheckPage />} />
            <Route path="*" element={<RouteCheckPage />} />
          </Routes>
        </BrowserRouter>
      </AntdApp>
    </ConfigProvider>
  )
}

export default App
