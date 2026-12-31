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
- `GET /api/v1/games/{gameId}/entities`（支持 `type`、`q`、`faction`、`folderPath`、`recursive`、`sort`（`updated_desc` | `name_asc` | `assets_desc`）、`page`、`pageSize` 筛选排序分页，返回目录树 `folders`/`folderCounts`、封面缩略图、`refUri` 与绑定素材计数）
- `POST /api/v1/games/{gameId}/entities`
- `POST /api/v1/games/{gameId}/entities/batch-upsert`（单次最多 500 条实体批量幂等 Upsert，按 `id` 或 `(type, name)` 匹配，支持 `mergeAliases`/`mergeExtra`）
- `GET /api/v1/games/{gameId}/entities/{entityId}`（返回完整设定 + 关系网 + 关联图片列表）
- `PATCH /api/v1/games/{gameId}/entities/{entityId}`、`DELETE /api/v1/games/{gameId}/entities/{entityId}`
- `GET /api/v1/games/{gameId}/relations`（支持 `entityId`、`sourceEntityId`、`targetEntityId`、`relationType`、`stage`、`q` 筛选与分页）
- `POST /api/v1/games/{gameId}/relations`、`POST /api/v1/games/{gameId}/relations/batch-upsert`（支持按 UUID 或实体名称批量 Upsert，单次最多 500 条，可选 `skipInvalid`）、`DELETE /api/v1/games/{gameId}/relations/{relationId}`

### 文档与切片管理
- `POST /api/v1/games/{gameId}/documents/upload`（支持多文件上传、`content_sha256` 去重、目录层级 `folderPath`/`extractFolderFromPath`、单文件 `manifest`、YAML Frontmatter 剥离、短小节自动合并参数 `minChunkSize` 与可选 JSON 字段映射，触发后台解析切片任务并返回 `jobId`）
- `GET /api/v1/games/{gameId}/documents`（支持 `category`、`status`、`folderPath`、`recursive`、`q`、`page`、`pageSize`，返回目录树 `folders` 及 `searchScope`/`searchHint` 元数据检索范围提示）
- `GET /api/v1/games/{gameId}/documents/{docId}`、`PATCH /api/v1/games/{gameId}/documents/{docId}`、`DELETE /api/v1/games/{gameId}/documents/{docId}`
- `POST /api/v1/games/{gameId}/documents/{docId}/reparse`（支持 `overwriteManual: boolean`，默认 `false`，以及 `chunkSize`/`chunkOverlap`/`minChunkSize`）
- `GET /api/v1/games/{gameId}/documents/{docId}/chunks`
- `POST /api/v1/games/{gameId}/documents/{docId}/chunks`（手动新增切片）
- `PATCH /api/v1/games/{gameId}/chunks/{chunkId}`、`DELETE /api/v1/games/{gameId}/chunks/{chunkId}`（仅正文/标题变更时置 `is_manual_edited=1` 并增量同步 FTS5 与 `sqlite-vec`；仅改 `linkedEntityIds` 不误置手工标记）

### 图片素材库（DAM + VLM）
- `POST /api/v1/games/{gameId}/assets/upload`（支持批量上传与单批上限校验、SHA-256 去重、单文件 `manifest` 配置每张图的 `bindings`/`entityId`/`tags`/`vlmCaption`/`captionSource`/`setAsEntityCover`、可选全局绑定与 `autoVlm: boolean`）
- `GET /api/v1/games/{gameId}/assets`（支持 `entityId`、`assetRole`、`vlmStatus`、`tag`、`q` 筛选分页）
- `GET /api/v1/games/{gameId}/assets/{assetId}`、`PATCH /api/v1/games/{gameId}/assets/{assetId}`（区分 `vlmCaptionSource`: `none | vlm | manual | imported`，手工编辑默认标记 `manual` 防覆写）、`DELETE /api/v1/games/{gameId}/assets/{assetId}`
- `PUT /api/v1/games/{gameId}/assets/{assetId}/entities`（维护该图片的多对多实体绑定与用途标签）
- `GET /api/v1/games/{gameId}/assets/{assetId}/file`（返回原始无损图片二进制流，供画廊与未来下游插件拉取）
- `GET /api/v1/games/{gameId}/assets/{assetId}/thumb`（返回 WebP 缩略图）
- `POST /api/v1/games/{gameId}/assets/vlm-batch`（触发批量异步 VLM 打标任务，默认保护 `manual`/`imported` 描述，支持 `force` 与 `overwriteManual`）

### 统一检索、站内引用与异步任务
- `POST /api/v1/games/{gameId}/search`：
  - 请求：`{ query, mode: "all" | "lore" | "entities" | "assets", topK, category?, entityId?, assetRole?, useRerank? }`
  - 响应：`{ lore: [...], entities: [...], assets: [...], meta: { usedRerank, embeddingMismatch, degradedToFts, assetsDegradedToLexical, warning } }`（未配置 Embedding 或未建向量时，`mode="all"` 与 `mode="assets"` 均显式降级为词法匹配返回 HTTP 200；维度不匹配时 `mode="assets"` 返回 HTTP 409 `EMBEDDING_DIM_MISMATCH`）
- `POST /api/v1/games/{gameId}/references/resolve`：解析文本或 URI 列表中的 `gamelore://asset|entity|document/<uuid>` 站内图文引用（严格单游戏隔离）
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
