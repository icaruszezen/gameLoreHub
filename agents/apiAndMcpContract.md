# REST API 与只读 MCP 契约

本平台面向未来下游（如 Toonflow）解耦设计：**所有实体、文档切片与图片资产均通过不可变 UUID 寻址，所有单游戏接口均显式携带 `gameId` 以确保物理隔离。**

## 1. REST API 契约（前缀 `/api/v1`）

### 全局与设置
- `GET /api/v1/health`：健康检查与版本信息
- `GET /api/v1/settings/models`、`PUT /api/v1/settings/models`：读写 Embedding / VLM / Rerank 配置（返回时 API Key 脱敏）
- `POST /api/v1/settings/models/test`：测试指定模型（Embedding / VLM / Rerank）连通性与向量维度探测

### 游戏项目管理
- `GET /api/v1/games`：列出所有游戏项目及基础统计（实体数、文档数、切片数、图片数、索引维度状态）
- `POST /api/v1/games`：新建游戏项目（初始化独立目录与 `knowledge.db`）
- `GET /api/v1/games/{gameId}`、`PATCH /api/v1/games/{gameId}`、`DELETE /api/v1/games/{gameId}`

### 实体与关系网
- `GET /api/v1/games/{gameId}/entities`（支持 `type`、`q`、`faction` 筛选，返回封面缩略图与绑定素材计数）
- `POST /api/v1/games/{gameId}/entities`
- `GET /api/v1/games/{gameId}/entities/{entityId}`（返回完整设定 + 关系网 + 关联图片列表）
- `PATCH /api/v1/games/{gameId}/entities/{entityId}`、`DELETE /api/v1/games/{gameId}/entities/{entityId}`
- `POST /api/v1/games/{gameId}/relations`、`DELETE /api/v1/games/{gameId}/relations/{relationId}`

### 文档与切片管理
- `POST /api/v1/games/{gameId}/documents/upload`（支持多文件上传与可选 JSON 字段映射，触发后台解析切片任务并返回 `jobId`）
- `GET /api/v1/games/{gameId}/documents`、`GET /api/v1/games/{gameId}/documents/{docId}`、`DELETE /api/v1/games/{gameId}/documents/{docId}`
- `POST /api/v1/games/{gameId}/documents/{docId}/reparse`（支持 `overwriteManual: boolean`，默认 `false`）
- `GET /api/v1/games/{gameId}/documents/{docId}/chunks`
- `POST /api/v1/games/{gameId}/documents/{docId}/chunks`（手动新增切片）
- `PATCH /api/v1/games/{gameId}/chunks/{chunkId}`、`DELETE /api/v1/games/{gameId}/chunks/{chunkId}`（单条增量更新 FTS5 与 `sqlite-vec`）

### 图片素材库（DAM + VLM）
- `POST /api/v1/games/{gameId}/assets/upload`（支持批量上传、SHA-256 去重、可选绑定 `entityId` + `assetRole`、可选 `autoVlm: boolean`）
- `GET /api/v1/games/{gameId}/assets`（支持 `entityId`、`assetRole`、`vlmStatus`、`tag`、`q` 筛选分页）
- `GET /api/v1/games/{gameId}/assets/{assetId}`、`PATCH /api/v1/games/{gameId}/assets/{assetId}`、`DELETE /api/v1/games/{gameId}/assets/{assetId}`
- `PUT /api/v1/games/{gameId}/assets/{assetId}/entities`（维护该图片的多对多实体绑定与用途标签）
- `GET /api/v1/games/{gameId}/assets/{assetId}/file`（返回原始无损图片二进制流，供画廊与未来下游插件拉取）
- `GET /api/v1/games/{gameId}/assets/{assetId}/thumb`（返回 WebP 缩略图）
- `POST /api/v1/games/{gameId}/assets/vlm-batch`（触发批量异步 VLM 打标任务，返回 `jobId`）

### 统一检索与异步任务
- `POST /api/v1/games/{gameId}/search`：
  - 请求：`{ query, mode: "all" | "lore" | "entities" | "assets", topK, category?, entityId?, assetRole?, useRerank? }`
  - 响应：`{ lore: [...], entities: [...], assets: [...], meta: { usedRerank, embeddingMismatch } }`
- `POST /api/v1/games/{gameId}/reindex`（模型或维度变更后一键重建向量索引，返回 `jobId`）
- `GET /api/v1/games/{gameId}/jobs`、`GET /api/v1/games/{gameId}/jobs/{jobId}`

## 2. 只读 MCP Server 契约（挂载于 `/mcp`）

使用 Python `FastMCP`（Streamable HTTP 传输）提供 **5 个高内聚只读工具**，所有单游戏查询必须显式传入 `gameId`：

1. `list_games()`
   - 列出所有游戏项目的 `gameId`、`name`、`description`、`artStyleAnchor` 及基础统计。
2. `search_lore(gameId, query, topK=8, category=None, useRerank=True)`
   - 对指定游戏执行中文 FTS5 + `sqlite-vec` 混合检索，返回高相关切片文本、出处文档、`heading_path` 与关联实体 ID。
3. `get_entities(gameId, query=None, type=None, entityIds=None)`
   - 查询角色/场景/道具/势力完整卡片、人物关系网以及绑定的图片清单（含 `assetId`、`assetRole`、`tags`、`vlmCaption` 与原图 API 相对路径）。
4. `search_assets(gameId, query, topK=8, entityId=None, assetRole=None)`
   - 以文搜图 + 实体/用途过滤，返回最匹配的 `assetId`、分辨率、用途标签、`vlmCaption`、关联实体及原图获取路径 `/api/v1/games/{gameId}/assets/{assetId}/file`。
5. `get_asset_preview(gameId, assetId)`
   - 返回对应素材的 WebP 缩略图 MCP `Image` 内容块，供支持多模态的外部 Agent 直接查看画面核对细节（避免传超大原图撑爆上下文）。
