# 架构定位与工程边界

本文档沉淀项目启动前已确认的顶层架构决策与硬性约束。

## 1. 产品定位与范围边界

- **是什么**：面向个人或小团队本地/内网自用的**多游戏世界观知识库与视觉素材管理平台**，以不同项目区分不同游戏，提供结构化实体、文本混合 RAG 与图片 DAM/VLM 语义检索。
- **不是什么（严格不做的范围）**：
  - **不内置聊天界面、二创剧本编剧界面或分镜/视频生成界面**。剧本创作、分镜与视频生成交由下游工具（如 Toonflow）在后续阶段通过 API/MCP 调用本平台完成。
  - **本阶段不编写 Toonflow 侧的对接插件或修改 Toonflow 源码**；本平台只需提供干净稳定的 REST API 与只读 MCP Server，确保资产和实体均以不可变 UUID 寻址。
  - **不做复杂多租户商业计费、复杂 RBAC 组织架构或云端集群部署**；保持单机/内网轻量运行。
  - **零 Docker 强依赖**：不依赖外部 PostgreSQL、Elasticsearch、Redis 或 MinIO 服务，本地拉起单进程即可完整运行。

## 2. 技术栈与单进程运行形态

- **后端**：Python 3.11+、FastAPI、Uvicorn、SQLite（`sqlite-vec` + FTS5）、`jieba`、Pillow、`pymupdf4llm`、`python-docx`、`FastMCP`（挂载于 `/mcp`）。
- **前端**：React 19、TypeScript、Vite、Ant Design 6（`antd@6`）、`lucide-react`。
- **运行方式**：
  - 开发模式：Vite 开发服务器（代理 `/api` 与 `/mcp` 到 FastAPI）与 FastAPI 热重载并行运行。
  - 生产/日常本地运行：前端构建产物（`frontend/dist/`）直接由 FastAPI 静态托管并提供 SPA 路由回退，**平时仅需启动一个 Python 进程**。

## 3. 多游戏物理硬隔离约束

- 所有持久化数据统一存放在 `data/` 目录下（不写入仓库源码目录，不依赖系统临时目录）：

```text
data/
├── global.db                   # 全局配置（模型配置、界面偏好、游戏项目注册索引）
└── games/
    └── <gameId>/               # 单个游戏项目目录（合法 slug 或 UUID，禁止路径穿越）
        ├── knowledge.db        # 该游戏专属独立 SQLite（业务表 + FTS5 + sqlite-vec）
        ├── assets/             # 原始高清素材（<assetUuid>.<ext>）
        ├── thumbs/             # 400px WebP 缩略图（<assetUuid>.webp）
        └── rawDocs/            # 导入原始文档备份（<docUuid>.<ext>）
```

- **硬隔离铁律**：
  1. 严禁把不同游戏的实体、文档切片、图片记录或向量存入同一张表。
  2. 后端必须通过统一的 `GameContextManager(gameId)` 解析游戏目录并打开对应的 `knowledge.db`，所有 `gameId` 必须通过严格正则校验与 `realpath` 边界检查，防止路径穿越。
  3. 删除游戏项目时，先关闭并释放该游戏的 SQLite 连接句柄及队列任务，再删除整个 `data/games/<gameId>/` 目录，确保零残留。
  4. 备份或向队友共享某款游戏知识库时，拷贝对应的单个游戏文件夹即可完整迁移。

## 4. 通用工程约束

- **简洁直接**：避免过度抽象与无意义的多层样板代码，优先保持模块职责清晰（`routers/`、`services/`、`db/`、`workers/`、`mcp/`）。
- **禁止静默吞错**：文件写入失败、模型 API 报错、向量维度不匹配或文档解析异常必须向前端和日志返回清晰可读的错误信息。
- **异步任务不阻塞主接口**：文档解析向量化、批量 VLM 打标、整库向量重建均通过后台任务队列执行，接口立即返回 `jobId`，前端展示实时进度。
