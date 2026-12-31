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

- **后端**：Python 3.11+ + FastAPI + SQLite（WAL / FTS5 / `sqlite-vec`）+ `jieba` + Pillow + `pymupdf4llm` + `python-docx` + 官方 `mcp` SDK（`FastMCP`）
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
- 只读 MCP 端点：`http://127.0.0.1:8000/mcp`

如需分终端单独启动：

```bash
# 终端 1：后端热重载
cd backend && uv run python -m app --reload

# 终端 2：前端开发服务
cd frontend && pnpm dev
```

### 3. 一键打包与单进程运行（日常本地 / 内网模式）

```bash
# 方式 A：一键重新构建前端并启动单进程服务（推荐首次或前端改动后）
make run
# 等价于：python3 scripts/start.py --build

# 方式 B：直接启动单进程服务（若尚未构建 frontend/dist/ 会自动补构）
make start
# 等价于：python3 scripts/start.py
```

单进程启动后同时提供 3 个入口：

- **Web 管理后台**：`http://127.0.0.1:8000/`（托管 `frontend/dist/` 与 SPA 路由回退）
- **REST API**：`http://127.0.0.1:8000/api/v1/health`
- **只读 MCP Server**：`http://127.0.0.1:8000/mcp`（Streamable HTTP）

如需局域网内共享访问，可显式指定监听地址与端口：

```bash
python3 scripts/start.py --host 0.0.0.0 --port 8000
```

### 4. Docker 单容器部署（数据持久化）

如果不希望在宿主机配置 Python / Node 环境，可直接用 Docker Compose 运行单容器生产镜像（内置前端静态产物、FastAPI、`sqlite-vec` 与 `/mcp`）：

```bash
# 构建镜像并在后台启动（默认将宿主机 ./data 挂载到容器 /app/data，暴露 0.0.0.0:8000）
make docker-up
# 等价于：docker compose up -d --build

# 查看日志 / 优雅停机（自动触发 SQLite WAL 刷盘关闭）
make docker-logs
make docker-down
```

关键配置与持久化说明：

- **数据持久化目录**：默认将宿主机 `./data` 绑定挂载到容器 `/app/data`，保留完整的「一游戏一独立目录」结构，可直接备份、拷贝或迁移单个 `data/games/<gameId>/` 文件夹；也可在 `.env` 中设置 `GAMELORE_HOST_DATA_DIR=/your/path` 指定其他宿主机本地路径（SQLite WAL 需挂载在支持 POSIX 文件锁的本地磁盘上，避免 NFS/SMB）。若在 **OrbStack Linux 虚拟机**内调用共享 Docker 引擎，`make docker-up` 会自动转换为 `/mnt/machines/<虚拟机名>/.../data`；若直接运行 `docker compose up -d`，请在 `.env` 中显式将 `GAMELORE_HOST_DATA_DIR` 设为该路径。
- **权限自动对齐**：容器入口脚本（`docker/entrypoint.sh`）会自动探测挂载目录 `/app/data` 的宿主机 UID/GID 并降权以非 root 运行，零配置兼容 Linux / macOS / OrbStack 宿主机；如需显式指定，可在 `.env` 中配置 `PUID`、`PGID`。
- **端口与安全暴露**：默认映射 `0.0.0.0:8000` 便于局域网设备与外部 MCP 客户端接入；因当前管理后台与 `/mcp` 无鉴权，如仅本机使用，建议在 `.env` 中设置 `GAMELORE_DOCKER_BIND_HOST=127.0.0.1`（及可选 `GAMELORE_DOCKER_PORT=8000`）。
- **连接宿主机本地模型（Ollama / vLLM）**：Compose 默认注入 `host.docker.internal:host-gateway`，在 Web 设置页填写宿主机模型地址时，将 `127.0.0.1` 替换为 `host.docker.internal`（如 `http://host.docker.internal:11434/v1`）。
- **单进程单 Worker 与优雅停机**：后端单游戏 SQLite 写锁与异步任务队列位于进程内存中，请勿修改为多 worker；停服请使用 `docker compose down` / `docker stop`（默认 30 秒优雅停机窗口），确保完成 SQLite WAL checkpoint。大批量写入（批量实体/关系 Upsert、大批量图片上传/删除、文档解析/VLM/重建索引任务完成）后后端也会自动执行 WAL checkpoint。
- **反向代理与 90 秒读超时配置**：若前置 Nginx 反向代理，建议参考 [`docker/nginx.conf.example`](./docker/nginx.conf.example) 配置 `client_max_body_size 256m`、`proxy_read_timeout 90s`、`proxy_send_timeout 90s` 并为 `/mcp` 关闭 `proxy_buffering`，避免大批量上传或同步模型探活提前 504 超时。
- **站内图文引用协议（`gamelore://`）**：Markdown 文档与切片支持使用 `![说明](gamelore://asset/<uuid>)`、`[实体](gamelore://entity/<uuid>)` 与 `[文档](gamelore://document/<uuid>)` 引用同游戏内资产，解析入库时自动关联实体，并在检索与 MCP 返回中携带可解析的引用标识。

### 5. 代码检查、测试与 MCP 端到端自检

```bash
make lint        # ruff + eslint
make test        # pytest（含真实 MCP Client 集成测试）+ TypeScript 类型检查
make verify-mcp  # 启动单进程生产服务并用真实 MCP Client 对 2 个隔离游戏完成端到端验收
make check       # lint + test + 前端生产构建
```

---

## 只读 MCP Server 接入指南（`/mcp`）

GameLoreHub 通过官方 Python `mcp` SDK（`FastMCP`）在 `/mcp` 挂载 **无状态（stateless）Streamable HTTP 只读 MCP 服务**，供外部 Agent 或下游工具（如 Cursor、Claude Code、Toonflow）按 `gameId` 隔离查询剧情、实体与视觉参考图。

### 客户端配置示例（Streamable HTTP）

在支持 Streamable HTTP 的 MCP 客户端中添加如下配置（也可在 Web 界面「模型与系统设置 -> 系统运行状态」中一键复制当前地址与 JSON）：

```json
{
  "mcpServers": {
    "gamelorehub": {
      "type": "streamable-http",
      "url": "http://127.0.0.1:8000/mcp"
    }
  }
}
```

> 若目标客户端字段为 `transport: "http"` 或直接配置 URL，将服务地址指向 `http://127.0.0.1:8000/mcp`（内网模式替换为实际 IP 与端口）即可。

### 5 个只读 MCP 工具说明

所有工具均声明 `readOnlyHint: true`，不会写入或修改知识库数据；所有单游戏工具强制校验标准小写 UUID 格式的 `gameId`，严格遵守一游戏一独立库物理隔离：

| 工具名 | 参数 | 说明 |
| --- | --- | --- |
| `list_games` | 无 | 列出所有游戏项目的不可变 `gameId`、`slug`、`name`、`description`、`artStyleAnchor` 及实体/文档/切片/素材统计与索引状态 |
| `search_lore` | `gameId`, `query`, `topK=8`, `category=None`, `useRerank=True` | 执行中文 `jieba` FTS5 + `sqlite-vec` RRF 混合检索；默认 `useRerank=True` 遵循全局 Rerank 开关；未建向量或维度不匹配时显式降级为 FTS5 并在 `meta` 中返回告警 |
| `get_entities` | `gameId`, `query=None`, `type=None`, `entityIds=None`, `limit=20` | 查询完整实体设定卡片（性格口癖、外貌视觉锚点、扩展属性）、完整人物关系网及绑定素材清单（含原图相对路径 `filePath`）；传入不存在于当前游戏的 `entityIds` 时归入 `missingEntityIds`，零跨游戏泄露 |
| `search_assets` | `gameId`, `query`, `topK=8`, `entityId=None`, `assetRole=None` | 以文搜图 + 实体/用途过滤，返回 `assetId`、分辨率、`tags`、`vlmCaption`、关联实体及原图下载路径 `/api/v1/games/{gameId}/assets/{assetId}/file`；向量不可用时显式降级为文本匹配并标明 `matchMode` 与 `meta.warning` |
| `get_asset_preview` | `gameId`, `assetId` | 返回对应素材的 400px WebP 缩略图 MCP `ImageContent` 块，并附带紧凑元数据 JSON（含原图 `filePath`、尺寸、`vlmCaption` 与关联实体），便于多模态 Agent 直接核对画面细节 |

### 典型外部 Agent 调用链路

1. 调用 `list_games()` 获取目标游戏的 `gameId` 与整体画风锚点 `artStyleAnchor`。
2. 并行调用 `search_lore(gameId, query)`、`get_entities(gameId, query)` 与 `search_assets(gameId, query)` 获取剧情切片、人物关系与候选参考图。
3. 对需要核对服装/构图细节的候选素材调用 `get_asset_preview(gameId, assetId)` 查看 WebP 缩略图，确认后再通过返回的 `filePath`（`/api/v1/games/{gameId}/assets/{assetId}/file`）拉取无损原图。

---

## 目录结构

```text
gameLoreHub/
├── AGENTS.md                   # AI 协作总入口
├── Dockerfile                  # 多阶段单容器生产镜像构建文件
├── docker-compose.yml          # 单容器编排与 ./data 持久化挂载配置
├── docker/
│   ├── entrypoint.sh           # 容器启动权限自动对齐与非 root 降权入口
│   └── nginx.conf.example      # 反向代理参考配置（90s 读超时、256MB 上传与 /mcp 流式透传）
├── Makefile                    # 常用安装、开发、构建、单进程与 Docker 启停入口
├── .env.example                # 运行时环境变量示例
├── scripts/
│   ├── dev.py                  # 单命令前后端热更新联调启动脚本
│   ├── start.py                # 一键构建并启动单进程生产服务脚本
│   └── verify_mcp.py           # 真实 MCP Client 双游戏端到端验收脚本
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
