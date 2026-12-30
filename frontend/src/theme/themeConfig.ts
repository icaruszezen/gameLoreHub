import type { ThemeConfig } from 'antd'

/**
 * Editorial light theme tokens strictly aligned with agents/uiDesignRules.md.
 * Dark mode switching and full app shell will expand on this token foundation in Issue #3.
 */
export const lightEditorialTheme: ThemeConfig = {
  token: {
    colorPrimary: '#263238',
    colorInfo: '#2F4F4F',
    colorSuccess: '#2E6F40',
    colorWarning: '#9A6700',
    colorError: '#B42318',
    colorBgLayout: '#F7F7F5',
    colorBgContainer: '#FFFFFF',
    colorBgElevated: '#FFFFFF',
    colorText: '#1F2428',
    colorTextSecondary: '#57606A',
    colorTextTertiary: '#76808A',
    colorBorder: '#E6E6E2',
    colorBorderSecondary: '#E6E6E2',
    borderRadius: 8,
    fontSize: 14,
    lineHeight: 1.6,
    fontFamily:
      '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif',
    boxShadow: 'none',
    boxShadowSecondary: '0 2px 8px rgba(15, 23, 42, 0.06)',
  },
  components: {
    Layout: {
      headerBg: '#FFFFFF',
      bodyBg: '#F7F7F5',
      siderBg: '#FFFFFF',
      headerHeight: 56,
    },
    Card: {
      colorBorderSecondary: '#E6E6E2',
      paddingLG: 24,
    },
    Descriptions: {
      labelBg: '#F7F7F5',
    },
  },
}
