# 分阶段开发计划（Roadmap）

本计划按依赖关系划分为 **4 个阶段（P0～P3）、共 10 个核心任务**，与 GitHub 仓库的 Milestones 和 Issues 一一对应。

---

## P0：工程底座与多游戏硬隔离

### Task 1：初始化前后端工程脚手架与单进程开发/打包结构
- **内容**：初始化 Python FastAPI 后端（`pyproject.toml`、目录结构、统一异常与日志、`/api/v1/health`）与 React 19 + Vite + TypeScript + Ant Design 6 + `lucide-react` 前端；配置开发环境 Vite 代理以及生产模式 FastAPI 托管 `frontend/dist/` 静态文件与 SPA 回退。
- **验收**：一条开发命令前后端联调跑通；前端 build 后单进程启动 FastAPI 可完整访问页面和健康检查接口。

### Task 2：实现全局配置库（`global.db`）、OpenAI 兼容模型设置与多游戏物理隔离底座
- **内容**：实现 `global.db`、`GameContextManager`（严格 `gameId` 校验与防路径穿越）、单游戏目录创建/删除与 `knowledge.db` 初始化（含 WAL、`busy_timeout`、外键、按游戏写锁与 `sqlite-vec` 加载）；实现游戏 CRUD API 与 Embedding/VLM/Rerank 模型配置及连通性/维度探测接口。
- **验收**：新建多款游戏后在 `data/games/<gameId>/` 下生成完全独立的目录和 `knowledge.db`；删除游戏后目录零残留；模型配置测试能正确探测 Embedding 维度。

### Task 3：搭建去 AI 感前端应用壳层、游戏项目大厅与模型设置页
- **内容**：配置 Ant Design 6 `ConfigProvider` 柔和浅色编辑风主题与一键深色切换（严守 `agents/uiDesignRules.md`）；实现极简左侧窄栏（含游戏切换器与 4 个主视图入口）、游戏项目大厅画廊页（新建/编辑/删除游戏）及全局模型配置页（含连通性测试）。
- **验收**：无紫蓝渐变/Emoji/冗余统计卡；可流畅新建与切换游戏项目，浅/深色切换无视觉破损。

---

## P1：结构化实体库与视觉素材管理（DAM + VLM）

### Task 4：实现实体卡片与实体关系网（后端 API + 前端画廊与宽抽屉编辑）
- **内容**：实现 `entities` 与 `entity_relations` 完整 CRUD API；前端实现「实体库」页（`Segmented` 分类筛选、画廊/列表双视图切换、宽 `Drawer` 抽屉编辑性格/口癖/外貌视觉锚点与实体关系网）。
- **验收**：不同游戏间的实体完全隔离；可在宽抽屉内不跳页维护角色/场景/道具卡片与人物关系。

### Task 5：实现图片素材库 DAM（SHA-256 去重、WebP 缩略图、多对多实体绑定与画廊界面）
- **内容**：实现 `assets` 与 `asset_entities` CRUD、多文件上传、SHA-256 单库去重、Pillow 400px WebP 缩略图生成、原图/缩略图二进制流接口；前端实现「视觉素材画廊」（缩略图网格、筛选、多选批量绑定/加标签/删除、`Image.PreviewGroup` 高清灯箱）以及实体抽屉内的直接拖图上传绑定。
- **验收**：重复上传同一图片正确去重；一张多人 CG 可同时绑定多个角色与场景并分别标注用途；灯箱缩放清晰流畅。

### Task 6：实现图片异步 VLM 语义打标队列与“以文搜图”向量检索
- **内容**：实现 `jobs` 异步任务表与带并发控制的后台 VLM Worker；支持上传勾选自动打标与画廊批量触发打标；打标完成后自动写入 `assets_vec`；支持前端在图片抽屉内人工精修 `vlm_caption` 与标签并即时重算向量；单张失败可展示原因并重试。
- **验收**：批量上传未分类截图并完成异步打标后，能按画面语义描述搜出对应素材；修改描述后即时生效。

---

## P2：文本知识库导入、切片精修与混合 RAG

### Task 7：实现多格式文档导入解析（MD/TXT/PDF/DOCX/JSON）与标题段落切片引擎
- **内容**：实现 5 种格式的文档解析器（保留 `heading_path`）、按标题与段落的滑窗切片引擎、JSON 字段映射导入；实现 `documents` 与 `chunks` API；前端用 `Splitter` 实现「文档与切片库」双栏视图（分类列表、批量拖拽上传、原文预览与切片列表）。
- **验收**：导入 `MD/TXT/PDF/DOCX/JSON` 文档后均能正确切出带标题层级的干净切片，异常文件给出明确报错。

### Task 8：实现单条切片人工精修保护、中文 FTS5 + `sqlite-vec` 混合检索与可选 Rerank
- **内容**：接入 `jieba` 中文分词写入 `chunks_fts`，对接 Embedding 写入 `chunks_vec`，实现 RRF 混合融合与可选 Rerank；实现单条切片新增/编辑/删除的增量重算与 `is_manual_edited` 重新解析保护；实现 Embedding 维度不匹配检测与「一键重建向量索引」后台任务。
- **验收**：导入长篇游戏剧情后，中文关键词与语义问句均能准确命中；修改单条切片后检索结果即时更新；换用不同维度 Embedding 模型时有明确提示且可一键重建恢复。

---

## P3：综合检索测试台、只读 MCP Server 与交付打磨

### Task 9：实现「综合检索测试台」三栏实时验证界面与统一检索接口
- **内容**：实现 `POST /api/v1/games/{gameId}/search` 统一检索接口（支持按模式与筛选条件返回剧情切片、相关实体关系与语义命中图片）；前端实现「综合检索测试台」三栏并排结果页（分数、出处、关键词高亮、实体摘要、命中图片预览）。
- **验收**：输入典型二创构思问句，三栏同步准确返回对应游戏的剧情片段、角色设定和参考图片，绝不出现跨游戏串台。

### Task 10：实现只读 FastMCP Server（`/mcp`）与端到端联调验收
- **内容**：基于 `FastMCP` 在 `/mcp` 挂载 Streamable HTTP 只读 MCP 服务，完整实现 `list_games`、`search_lore`、`get_entities`、`search_assets`、`get_asset_preview` 5 个工具；补齐一键启动脚本与使用文档，使用真实 MCP 客户端完成端到端检索与缩略图预览联调。
- **验收**：单进程启动后前端界面、REST API 与 `/mcp` 全部可用；外部 MCP 客户端可按 `gameId` 隔离查询剧情、实体和参考图。
