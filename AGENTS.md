# GameLoreHub · Agent 协作入口

接手或开发本仓库任何功能前，**必须先阅读 `agents/` 目录下的规范文档**，严格遵守既定的架构边界、数据隔离规则、RAG/VLM 设计与 UI 视觉约束，不得擅自偏离核心设计或引入范围外功能。

## 必读文档索引

1. [架构定位与工程边界](agents/architecture.md)
   - 项目定位（纯上游知识库与素材管理后台，不做编剧/聊天界面，本次不写 Toonflow 侧对接代码）
   - 技术栈（Python FastAPI + React 19 + Ant Design 6 + Vite 单进程托管）
   - 一游戏一独立目录物理硬隔离与目录约定
2. [数据模型、RAG 与图片 VLM 规范](agents/dataModelAndRag.md)
   - `global.db` 与单游戏 `knowledge.db` 表结构
   - SQLite WAL / `busy_timeout` / 单库写锁并发防呆
   - 中文 `jieba` FTS5 + `sqlite-vec` RRF 混合检索与可选 Rerank
   - 文档切片与 `is_manual_edited` 手工修改保护
   - 图片 SHA-256 去重、WebP 缩略图、多对多实体关联与异步 VLM 队列
3. [前端 UI 与“去 AI 感”视觉守则](agents/uiDesignRules.md)
   - 直接使用 Ant Design 6 原生组件，不手搓基础控件
   - 柔和浅色编辑风色板（支持一键切深色）与 `lucide-react` 图标规范
   - 严禁紫蓝渐变、Emoji 图标、无意义 KPI 卡片和浮夸 AI 装饰
   - 左侧窄栏 + 宽 Drawer 抽屉布局与 5 个核心视图说明
4. [REST API 与只读 MCP 契约](agents/apiAndMcpContract.md)
   - `/api/v1` 路径规范与稳定 UUID 设计
   - `/mcp` 只读 FastMCP 5 个核心工具契约（强绑定 `gameId`）
5. [分阶段开发计划](agents/developmentPlan.md)
   - P0～P3 阶段拆分、任务依赖、验收标准（与 GitHub Issues 一一对应）
