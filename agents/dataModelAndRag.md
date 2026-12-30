# 数据模型、RAG 与图片 VLM 规范

## 1. 全局库（`data/global.db`）

仅保存跨游戏共享的配置与注册信息，不存放任何具体游戏内容：

- `settings`（`key`, `value_json`, `updated_at`）：
  - OpenAI 兼容模型配置：
    - **Embedding**（必填）：`baseUrl`、`apiKey`、`model`、`dimensions`（可选显式指定或首次探测获取）
    - **VLM**（必填）：`baseUrl`、`apiKey`、`model`、`concurrency`（默认 2）
    - **Rerank**（可选开关）：`enabled`、`baseUrl`、`apiKey`、`model`
  - 兼容云端 API（OpenAI、硅基流动、阿里云百炼等）以及本地 Ollama / vLLM 的 OpenAI 兼容端点。
  - 界面偏好（如默认主题模式 `light` / `dark`）。
- `games`（`id`, `slug`, `name`, `description`, `art_style_anchor`, `cover_asset_id`, `created_at`, `updated_at`）：游戏项目注册清单。

## 2. 单游戏独立库（`data/games/<gameId>/knowledge.db`）

### 2.1 SQLite 并发与健壮性硬约束

每次打开任意游戏的 `knowledge.db` 时，**必须**执行：
- `PRAGMA journal_mode = WAL;`
- `PRAGMA busy_timeout = 5000;`
- `PRAGMA foreign_keys = ON;`
- `PRAGMA synchronous = NORMAL;`

同时在后端内存中按 `gameId` 维护 `asyncio.Lock` 串行化写入操作，避免后台 VLM / 文档向量化任务与前端交互写入并发冲突导致 `database is locked`。

### 2.2 核心表结构

1. **`meta`**（`key` PRIMARY KEY, `value`）：
   - `schema_version`
   - `embedding_model`、`embedding_dim`（用于检测模型切换后的维度不匹配）
2. **`entities`**（结构化实体卡片）：
   - `id` (TEXT UUID PK)、`type` (`character` | `scene` | `prop` | `faction` | `concept`)、`name`、`aliases_json`（别名数组）、`faction`、`summary`、`personality_speech`（角色性格与口癖）、`visual_anchor`（稳定外貌/服饰/光影视觉描述）、`extra_json`、`cover_asset_id`、`created_at`、`updated_at`
3. **`entity_relations`**（实体关系网）：
   - `id` (TEXT UUID PK)、`source_entity_id` (FK)、`target_entity_id` (FK)、`relation_type`、`description`、`stage`（可选剧情阶段）、`created_at`
4. **`documents`**（知识文档）：
   - `id` (TEXT UUID PK)、`title`、`category` (`worldview` | `main_story` | `side_quest` | `dialogue` | `wiki` | `other`)、`source_filename`、`source_format` (`md` | `txt` | `pdf` | `docx` | `json`)、`raw_path`、`chunk_count`、`status` (`pending` | `indexing` | `ready` | `error`)、`error_message`、`created_at`、`updated_at`
5. **`chunks`**（可精修知识切片）：
   - `id` (TEXT UUID PK)、`document_id` (FK ON DELETE CASCADE)、`seq_index` (INT)、`heading_path`（标题层级路径）、`content`、`token_estimate`、`linked_entity_ids_json`、`is_manual_edited` (INT 0/1)、`embedding_status` (`pending` | `ready` | `error`)、`updated_at`
   - 配套索引：
     - `chunks_fts`（FTS5 虚表：`chunk_id` UNINDEXED、`segmented_text` —— 写入前经 `jieba.cut_for_search` 分词）
     - `chunks_vec`（`sqlite-vec` 虚表：`chunk_id`、`embedding float[embedding_dim]`）
6. **`assets`**（图片素材库）：
   - `id` (TEXT UUID PK)、`original_name`、`storage_name` (`<uuid>.<ext>`)、`thumb_name` (`<uuid>.webp`)、`mime_type`、`file_size`、`width`、`height`、`sha256` (UNIQUE，单游戏内去重)、`tags_json`、`vlm_caption`、`vlm_status` (`none` | `queued` | `running` | `done` | `error`)、`vlm_error`、`created_at`、`updated_at`
   - 配套索引：
     - `assets_vec`（`sqlite-vec` 虚表：`asset_id`、`embedding float[embedding_dim]`，向量化文本由 `关联实体名 + 用途标签 + tags + vlm_caption` 拼接构成）
7. **`asset_entities`**（图片与实体多对多绑定）：
   - `asset_id` (FK ON DELETE CASCADE)、`entity_id` (FK ON DELETE CASCADE)、`asset_role` (`default_portrait` | `three_view` | `battle_damaged` | `expression` | `scene_ref` | `prop_ref` | `cg_screenshot` | `other`)、`note`、`sort_order`、`created_at`
   - 复合主键 `(asset_id, entity_id, asset_role)`，支持一张多人 CG 同时关联多个角色和场景。
8. **`jobs`**（单游戏异步任务表）：
   - `id` (TEXT UUID PK)、`type` (`doc_ingest` | `vlm_batch` | `rebuild_vectors`)、`status` (`queued` | `running` | `done` | `error` | `cancelled`)、`total`、`done`、`failed`、`message`、`error_log`、`created_at`、`updated_at`

## 3. 文档解析、切片与精修规则

- **支持格式**：`MD`、`TXT`、`PDF`（`pymupdf4llm` 转 Markdown）、`DOCX`（`python-docx` 按标题层级提取）、`JSON`（支持对象数组与字段映射导入）。
- **切片策略**：优先按标题层级切分并记录 `heading_path`，超长段落按默认 600 字窗口 + 80 字重叠切分；绝不硬切在半句中间。
- **单条切片精修与保护**：
  - 用户在界面修改/新增/删除单条切片时，**仅增量更新该切片的 `chunks_fts` 与 `chunks_vec`**，并置 `is_manual_edited = 1`。
  - 若对已有文档重新解析，必须检测并提示是否存在 `is_manual_edited = 1` 的切片，默认保护人工精修内容，除非用户显式勾选覆盖。

## 4. 混合检索（Text RAG & Image Search）

- **文本 RAG**：
  1. 同时执行 `sqlite-vec` 向量 Top-K 检索与 `chunks_fts`（对 Query 做 `jieba` 分词）BM25 检索，支持按 `category` / `document_id` 过滤；
  2. 使用 RRF（`1 / (k + rank)`，`k = 60`）融合排序，并输出可解释的命中分数与出处（文档名 + `heading_path`）；
  3. 若全局开启 Rerank，将融合后的 Top-20 送入 Rerank 接口精排返回 Top-N。
- **以文搜图**：
  - 结合 `assets_vec` 语义向量检索与实体/标签结构化过滤（`entityId`、`assetRole`、`tags`），返回带 `vlm_caption` 和关联实体列表的素材结果。
- **Embedding 维度变更保护**：
  - 每次执行向量写入或检索前，核对全局配置的 `embedding_dim` 与单库 `meta.embedding_dim`。
  - 不一致时禁止静默失败或混写，返回明确错误码提示用户在界面触发「一键重建向量索引」（重建 `chunks_vec` 与 `assets_vec` 并更新 `meta`）。

## 5. 图片资产与异步 VLM 约束

- **去重与缩略图**：上传时先算 SHA-256；若该游戏库已存在相同文件，直接返回已有 `asset` 并提示“已存在相同素材”，避免磁盘冗余；新图立即用 Pillow 生成 `400px` 宽/高自适应 WebP 缩略图。
- **异步 VLM 打标**：
  - 上传界面提供可开关选项「上传后自动 VLM 打标」；画廊支持多选图片触发「批量 VLM 打标」。
  - 队列受并发数限制（默认 2），单张失败不影响批次中其他图片，并在卡片上清晰标记失败原因、支持重试。
  - VLM 提示词面向游戏二创场景，重点提取：画风、人物外观特征（发色/服饰/饰品/表情动作）、场景环境（建筑/天气/时间/光影）、构图景别、关键物件。
  - 人工修改 `vlm_caption`、增删 `tags` 或变更实体关联时，自动重算该图片的 `assets_vec` 向量。
