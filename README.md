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

## 快速开始

### 前置依赖

- Python 3.11+ 与 [`uv`](https://docs.astral.sh/uv/)
- Node.js 20+ 与 [`pnpm`](https://pnpm.io/)

### 1. 安装依赖与环境配置

```bash
# 可选：复制环境变量模板自定义端口或数据目录（默认后端 :8000，前端开发服 :5173）
cp .env.example .env

# 一次性安装前后端依赖
make install
```

### 2. 开发模式（一条命令前后端热更新联调）

```bash
make dev
# 等价于直接运行：python3 scripts/dev.py
```

- 前端开发地址：`http://127.0.0.1:5173`（Vite 自动代理 `/api` 与 `/mcp` 至后端 `:8000`）
- 后端健康检查：`http://127.0.0.1:8000/api/v1/health`

如需分终端单独启动：

```bash
# 终端 1：后端热重载
cd backend && uv run python -m app --reload

# 终端 2：前端开发服务
cd frontend && pnpm dev
```

### 3. 单进程生产构建与运行

```bash
# 构建前端静态产物至 frontend/dist/
make build

# 启动单进程 FastAPI（同时托管前端页面、SPA 路由回退与 /api/v1 接口）
make start
```

启动后直接访问 `http://127.0.0.1:8000` 即可打开完整界面，访问 `http://127.0.0.1:8000/api/v1/health` 可查看服务状态。

### 4. 代码检查与测试

```bash
make lint    # ruff + eslint
make test    # pytest + TypeScript 类型检查
make check   # lint + test + 前端生产构建
```

---

## 目录结构

```text
gameLoreHub/
├── AGENTS.md                   # AI 协作总入口
├── Makefile                    # 常用安装、开发、构建与检查入口
├── .env.example                # 运行时环境变量示例
├── scripts/
│   └── dev.py                  # 单命令前后端联调启动脚本
├── agents/                     # 架构、数据模型、UI 规范、接口契约与开发计划
│   ├── architecture.md
│   ├── dataModelAndRag.md
│   ├── uiDesignRules.md
│   ├── apiAndMcpContract.md
│   └── developmentPlan.md
├── backend/                    # FastAPI 服务、RAG 引擎、VLM 队列与 FastMCP
│   ├── pyproject.toml
│   ├── app/                    # main / config / logging / errors / routers / services / db / workers / mcp
│   └── tests/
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
