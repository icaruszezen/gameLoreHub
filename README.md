# GameLoreHub

面向游戏二创与多 IP 创作场景的**本地多游戏世界观知识库与视觉素材管理平台**。

核心定位：专注做好**多游戏物理隔离的知识库（混合 RAG）与结构化图文资产库（DAM + VLM 以文搜图）**，通过规范的 REST API 与只读 MCP Server 对外提供检索与素材能力，供下游 AI 视频/分镜工具（如 Toonflow）后续无缝接入。

---

## 核心特性

- **一游戏一独立目录（物理硬隔离）**：每款游戏拥有独立的 SQLite 数据库（`knowledge.db`）和独立图片目录（`assets/` + `thumbs/`），零 Docker 依赖，备份、分享或删除单款游戏即一个文件夹。
- **三合一知识与资产模型**：
  - **结构化实体库**：角色、场景、道具、势力、专有名词及实体关系网（性格、口癖、外貌视觉锚点）。
  - **文本知识库（混合 RAG）**：支持 `MD / TXT / PDF / DOCX / JSON` 批量导入、按标题段落自动切片、单条切片人工精修、`jieba` FTS5 全文 + `sqlite-vec` 向量 RRF 混合检索及可选 Rerank。
  - **视觉素材库（DAM + VLM）**：图片多对多绑定实体与用途标签（立绘/三视图/战损/CG/场景图等）、SHA-256 去重、WebP 缩略图、异步批量 VLM 语义打标与人工精修，支持“以文搜图”。
- **统一模型接入**：兼容 OpenAI 协议的 Embedding、VLM 与可选 Rerank（云端 API 或本地 Ollama / vLLM 自由切换），单库记录 Embedding 模型与维度，切换维度时支持一键重建索引。
- **克制大方的编辑风 UI**：React 19 + Ant Design 6 + Lucide 图标，柔和浅色编辑风为主（支持一键切深色），去除花哨的 AI 模板装饰，内容优先。
- **开箱可验收与对外预留**：内置「综合检索测试台」（同屏验证剧情切片、实体卡片与以文搜图），提供 REST API（`/api/v1`）与只读 MCP Server（`/mcp`）。

---

## 技术栈

- **后端**：Python + FastAPI + SQLite（WAL / FTS5 / `sqlite-vec`）+ `jieba` + Pillow + `FastMCP`
- **前端**：React 19 + Vite + TypeScript + Ant Design 6（`antd@6`）+ `lucide-react`
- **部署运行**：开发期前后端分离热更新；生产打包后由 FastAPI 直接托管前端静态产物，本地单进程一键启动。

---

## 物理目录结构（规划）

```text
gameLoreHub/
├── AGENTS.md                   # AI 协作总入口
├── agents/                     # 架构、数据模型、UI 规范、接口契约与开发计划
│   ├── architecture.md
│   ├── dataModelAndRag.md
│   ├── uiDesignRules.md
│   ├── apiAndMcpContract.md
│   └── developmentPlan.md
├── backend/                    # FastAPI 服务、RAG 引擎、VLM 队列与 FastMCP
├── frontend/                   # React 19 + Vite + Ant Design 6 前端应用
└── data/                       # 运行时本地数据（已 gitignore）
    ├── global.db               # 全局设置、模型配置与游戏注册表
    └── games/
        └── <gameId>/
            ├── knowledge.db    # 单游戏独立 SQLite（实体 / 文档切片 / 向量 / 素材元数据）
            ├── assets/         # 原始图片（按 UUID 命名）
            ├── thumbs/         # 400px WebP 缩略图
            └── rawDocs/        # 原始导入文档
```

---

## 开发阶段规划

详细拆解见 [`agents/developmentPlan.md`](./agents/developmentPlan.md) 及仓库 Issues：

- **P0：工程底座与多游戏硬隔离**（脚手架、单进程托管、`global.db`、多游戏独立库、模型配置、前端壳层与游戏大厅）
- **P1：实体库与视觉素材管理（DAM + VLM）**（实体与关系网 CRUD、图片去重缩略图、多对多绑定、异步 VLM 队列与以文搜图）
- **P2：文档解析、切片精修与混合 RAG**（多格式解析切片、单条切片精修保护、`jieba` FTS5 + `sqlite-vec` RRF 混合检索、可选 Rerank 与重建索引）
- **P3：检索测试台与只读 MCP 出口**（三栏综合检索测试台、FastMCP `/mcp` 只读工具集、单进程打包与端到端验收）

---

## 许可证

[MIT License](./LICENSE)
