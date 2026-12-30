import { theme, type ThemeConfig } from 'antd'
import type { ThemeMode } from '../api/settings'

const BASE_FONT_FAMILY =
  '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'

/**
 * Editorial light theme strictly aligned with agents/uiDesignRules.md:
 * #F7F7F5 warm paper canvas, #FFFFFF surface, 1px #E6E6E2 borders, muted slate primary.
 */
export const lightEditorialTheme: ThemeConfig = {
  algorithm: theme.defaultAlgorithm,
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
    fontFamily: BASE_FONT_FAMILY,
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
    Menu: {
      itemBg: 'transparent',
      itemColor: '#57606A',
      itemHoverColor: '#1F2428',
      itemHoverBg: '#F4F4F0',
      itemSelectedColor: '#1F2428',
      itemSelectedBg: '#ECECE6',
      itemActiveBg: '#E6E6DF',
      activeBarBorderWidth: 0,
    },
    Card: {
      colorBorderSecondary: '#E6E6E2',
      paddingLG: 20,
    },
    Descriptions: {
      labelBg: '#F7F7F5',
    },
    Input: {
      activeShadow: '0 0 0 2px rgba(38, 50, 56, 0.1)',
    },
    Select: {
      optionSelectedBg: '#EFEFEA',
    },
  },
}

/**
 * Neutral charcoal dark theme strictly aligned with agents/uiDesignRules.md:
 * #141517 canvas, #1C1E21 surface, #2D3035 border, zero neon or cyber gradients.
 */
export const darkEditorialTheme: ThemeConfig = {
  algorithm: theme.darkAlgorithm,
  token: {
    colorPrimary: '#4C6B70',
    colorInfo: '#607D8B',
    colorSuccess: '#4F9A66',
    colorWarning: '#C8922A',
    colorError: '#D65A52',
    colorBgLayout: '#141517',
    colorBgContainer: '#1C1E21',
    colorBgElevated: '#23262A',
    colorText: '#E6E8EB',
    colorTextSecondary: '#9AA1A9',
    colorTextTertiary: '#737A82',
    colorBorder: '#2D3035',
    colorBorderSecondary: '#2D3035',
    borderRadius: 8,
    fontSize: 14,
    lineHeight: 1.6,
    fontFamily: BASE_FONT_FAMILY,
    boxShadow: 'none',
    boxShadowSecondary: '0 4px 14px rgba(0, 0, 0, 0.36)',
  },
  components: {
    Layout: {
      headerBg: '#1C1E21',
      bodyBg: '#141517',
      siderBg: '#1C1E21',
      headerHeight: 56,
    },
    Menu: {
      itemBg: 'transparent',
      itemColor: '#9AA1A9',
      itemHoverColor: '#E6E8EB',
      itemHoverBg: '#25282D',
      itemSelectedColor: '#F0F2F4',
      itemSelectedBg: '#2A2E34',
      itemActiveBg: '#30353C',
      activeBarBorderWidth: 0,
    },
    Card: {
      colorBorderSecondary: '#2D3035',
      paddingLG: 20,
    },
    Descriptions: {
      labelBg: '#23262A',
    },
    Input: {
      activeShadow: '0 0 0 2px rgba(76, 107, 112, 0.28)',
    },
    Select: {
      optionSelectedBg: '#2A2E34',
    },
  },
}

export function getEditorialTheme(mode: ThemeMode): ThemeConfig {
  return mode === 'dark' ? darkEditorialTheme : lightEditorialTheme
}
