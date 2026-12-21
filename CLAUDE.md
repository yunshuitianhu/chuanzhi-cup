# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目性质与当前目标

备赛**传智杯全国高校 AI Web 开发挑战赛**（AI 数据分析与可视化 / RAG 知识问答）。省赛已过，当前目标是为**国赛**准备可演示、可追问、可复现的系统与材料。

- **国赛作品提交截止：2026-12-27。**
- 国赛叙事计划：`docs/国赛叙事与演示计划_20261201.md`
- 溯源/预测增强计划：`docs/国赛溯源与预测增强计划_20261201.md`
- 对外系统说明：`docs/系统说明文档_20261114.md`、`docs/系统说明文档_20261114_精华版.pdf`

Python AI 内核沿用作者此前参加苗圃杯的作品《水质监测溯源助手》（作者本人独立开发，见 README 来源声明）；本次新增工作为 Vue 3 前端、FastAPI 后端、双模式、证据/版本机制、示例与交付能力。不要隐藏来源，也不要补造 Git 历史。

## 铁律

- **严禁造假。** 不编造测试结果、运行记录、奖项或 Git 历史；不把仿真/受控数据写成现场实测；不把候选排序写成概率或责任认定。
- **改代码前要有 90% 把握不引入新 bug 和不兼容。** 没把握的只提出并标注风险，不动代码。
- 每项改动单独提交，跑对应验证；能解释每一处输出差异，解释不了就是引入了 bug。
- 现有 `.rag_index/chroma.sqlite3`、旧 docx、`work/`、`output/` 和用户的未提交文档不是可随手提交的内容；不要 `git add .`。

## 常用命令

### 环境

本机验证环境：Windows 11、Python **3.14.0**、Node **24.15.0**。`water_quality_mcp/pyproject.toml` 声明 `requires-python >=3.11`；仓库根目录**没有** `pyproject.toml`，不要引用不存在的根文件。3.12 只是早期记录，不是当前验证环境。

```bash
python -m pip install -r requirements-lock.txt   # 完整运行：Streamlit/ChromaDB/嵌入模型
python -m pip install -r requirements-ci.txt     # 离线核心回归/示例/手工模型，不含 RAG 可选依赖
```

产品锁用 `opencv-python`，CI 用 `opencv-python-headless`；同一环境只装一种。

### 启动

```bash
python scripts/serve_web.py --port 5174          # 网页 + API 同端口
python scripts/serve_web.py --check --port 5199  # 只预检，不启动
uvicorn backend.main:app --reload --port 8002    # 仅 API 开发，/docs
streamlit run app.py                             # 原 Streamlit 对照版
python -m water_quality_mcp.server               # MCP Server（stdio）
```

Windows 入口 `start_web.cmd` 现在先调用 `scripts/bootstrap_web.py`：

- 首次启动会在仓库内创建 `.venv-web`，安装 `requirements-lock.txt`，需要联网；
- 之后按 requirements/路径/Python 版本指纹判断是否重装；
- 再用 `serve_web.py --auto-port --open-browser` 启动；
- 只想预检时用 `python scripts/serve_web.py --check`，不要用 `start_web.cmd --check` 触发首次依赖安装。

`.venv-web` 已被忽略，不随 Git 提交。`WQ_PYTHON` 可指定解释器。

### 前端

```bash
cd frontend
npm ci
BACKEND_PORT=8002 npm run dev    # :5173，/api 代理到 8002
npm run build                    # 构建到 frontend/dist
npm run check                    # typecheck + node --test + build（推荐门禁）
```

Vite 开发服务器只监听 IPv6 `[::1]:5173`，用 `http://localhost:5173/`；生产 `serve_web.py` 监听 `127.0.0.1`。`BACKEND_PORT` 必须显式给，默认值 8001 已废弃。

### 测试与门禁

2026-12-04 本机实测：**729 项 Python、422 项前端、22 份真实响应契约、`check_ci` 16 项接口 + 9 项密钥检查通过**。数字会变，以实际输出为准。

```bash
# Python 全量（tests 不是 package，不能 python -m unittest tests.xxx）
python -m unittest discover -s tests -p "test_*.py"

# 单个 unittest
python -m unittest discover -s tests -p "test_sample_catalog_regressions.py" -v

# 受控反演接口（约 5 秒，跑真实 50 断面 fixture）
python -m unittest discover -s tests -p "test_river_inverse_api.py" -v

# 许可/排口候选 CSV 导入与排序
python -m unittest discover -s tests -p "test_trace_candidates_regressions.py" -v

# 前端
npm --prefix frontend run check
cd frontend && node --test tests/keyState.test.mjs
cd frontend && node --test tests/inverseExperiment.test.mjs

# 跨平台离线门禁
python scripts/check_ci.py

# 从真实 TestClient 响应生成 TS 契约（输出被 gitignore）
python scripts/export_frontend_contracts.py
```

旧脚本式检查按改动范围选跑：

```bash
python tests/泛化能力检查.py          # 换河泛化
python tests/前端字段名检查.py        # 前端键名 vs 接口
python tests/后端接口检查.py          # 会话、契约、参数
python tests/字段名一致性检查.py      # app.py
python tests/数据完整性检查.py        # 时间丢点/污染源不得编造
python tests/密钥泄漏检查.py          # 密钥与 .env 优先级
python tests/river_model_验收算例.py  # 含潮汐质量不守恒已知缺陷
```

`test_smoke.py:45` 有已知路径错误，黑臭检测与图表生成会被静默跳过；不要用“4 总计”当回归基线。

### 交付与浏览器验收

```bash
python scripts/package_delivery.py --output work/delivery_<日期>.zip
python scripts/verify_delivery.py --output-dir <新的空目录>

WQ_PROJECT_HOME=work/browser_projects python scripts/serve_web.py --port 5183
python tests/browser_sample_acceptance.py --url http://127.0.0.1:5183/chat
python tests/browser_readability_acceptance.py --url http://127.0.0.1:5183/chat \
  --out docs/validation/readability_<日期> --report browser_readability_<日期>.json
python tests/browser_river_guide_acceptance.py --url http://127.0.0.1:5183/river
python tests/browser_performance_acceptance.py --url http://127.0.0.1:5183/chat \
  --out work/q17_performance --report q17_performance.json
```

浏览器脚本需要 Playwright/Chromium；必须对隔离项目目录的临时服务运行，不要写进用户 `data/projects`。性能脚本只记录本机观察，不设跨设备 CI 门槛。

## 架构

```text
frontend/                  Vue 3 + Vite + Pinia + Vue Router + ECharts + Leaflet
   │  REST / SSE（X-Session-Id）
backend/                   FastAPI：会话、项目、数据/示例、Agent、报告、媒体
   │
   ├─→ water_quality_mcp/  水质分析内核：加载、质控、筛查、聚类、RAG、报告、MCP 工具
   └─→ river_model/        一维水动力-水质模型；含单源反演与受控 fixture
         ├─ inverse.py     反演核心（CLI + Web 受控实验共用）
         ├─ fixtures.py    均匀水动力、解析真值、固定 Web 场景
         └─ knowledge_base/ --(build_rag_index)--> .rag_index/  ChromaDB 索引
```

- `scripts/serve_web.py`：生产入口，静态前端 + `/api` 同端口；`backend/web.py` 用内存快照提供 `index/assets`，未知路径 404。
- `scripts/bootstrap_web.py`：Windows 首次启动依赖安装器（`.venv-web`）。
- `app.py`：原 Streamlit 版，保留对照；与 Vue 前端能力等价但不完全相同。

### 双模式与页面

- `/`：欢迎页，选择简易版/专业版。
- `/simple`：简易版四步：导入数据 → 异常检测 → AI 研判 → 复测建议；与专业版共用同一 store/会话/项目/证据。
- 专业版：`/chat` 智能对话、`/charts` 分析图表、`/river` 河道模型、`/tech` 工具页（国控、黑臭、多源、案例、正演、反演、统计七项入口）。

简易版不是第二套后端：复用 `runBlackSpots`、`TraceMap`、`EChart`、`ChatView compact`、`InvestigationBoard` 和同一 `X-Session-Id`。模式切换不清数据、消息或未发送草稿。

### 后端主干

- `backend/main.py`：注册 `/api` 路由；`session_middleware` 解析并回传 `X-Session-Id`。
- `backend/session.py`：`Session` 持有数据、分析结果、消息、项目状态、`operation_lock`、revision；`STORE` 是进程内会话字典，未做 TTL/容量。
- `backend/deps.py`：`get_exclusive_session` 用非阻塞锁防止并发覆盖。
- `backend/data_service.py`：上传与示例共用 `parse_monitoring` / `apply_monitoring`；候选数据先解析成功再应用。
- `backend/sample_catalog.py` + `data/samples/`：按 `manifest.json` 白名单读取 V2 六例；校验文件名、CSV 后缀、“仿真”、实际字节数/SHA-256/路径逃逸；`_read_bounded` 上限 2MB/20MB，权限/消失/超限统一 503。
- `backend/routers/data.py`：上传/视频/状态 + 示例列表/载入；载入先保存当前项目，再以候选方式创建演示项目；`detect=true` 筛查失败不回滚数据；`sample_meta` 随项目保存。
- `backend/projects.py` + `backend/project_codec.py`：SQLite 项目索引 + 版本化 `.wqproj`；当前 `schema_version=4`，含 `media_assets`；新项目发布走 `write(bind_session=False) → activate_new → prepare_snapshot/bind/publish_snapshot`，失败恢复旧绑定，`discard_candidate` 只删本次未绑定候选。
- `backend/media_assets.py`、`backend/vision.py`、`backend/vision_evidence.py`：图片解码/规范化/哈希/会话隔离；Q18 单图、单帧、2—8 帧短序列严格 JSON 观察；版本/哈希绑定；不写报告/排查板，不凭图推算浓度或责任。
- `backend/source_prediction.py` + 内核 `source_prediction.py`：企业/排口候选排序与直接来源问答；`65×距离 + 25×污染物匹配 + 10×多来源同名支持`；排序分不是概率，预测不等于确认排污/责任；仿真不关联真实企业。
- `backend/candidate_import.py` + `backend/routers/trace.py`：多源查询可选 `candidates_csv`（许可/排口记录）；校验、去重、合并后走原 `predict_sources`；`类型=排口` 才绕过“排口”名称过滤；不抓取外部平台，不确认排放。
- `backend/agent/loop.py`：DeepSeek Function Calling + SSE；每轮工具结果全部返回后才追加图片；报告前补齐前置步骤，失败标 `partial`；`error_text.py`/`response_style.py` 统一错误与表达。
- `backend/agent/tools.py`：工具定义与执行分发；与 `app.py` 同名清单是两份，改工具时两处都要改。
- `backend/side_chat.py` + `backend/routers/side.py`：侧边解释线程；不执行数据工具，不改主报告/任务。
- `backend/routers/rag.py`：状态返回 `stage`（依赖/索引读取/构建/模型加载/实际检索），不返回本机路径。
- `backend/routers/system.py`：`/api/config` 只说明 Key 是否填写，不返回值。
- `backend/river_inverse.py` + `backend/routers/river.py`：受控单源反演 Web 服务；`GET /api/river/inverse/scenarios`、`POST /api/river/inverse`；只读固定 fixture，不依赖会话锁，不写会话/项目/报告。

### 前端主干

- `frontend/src/stores/session.js`：Pinia 中央状态；所有异步动作做 workspace/project/revision 检查，丢弃迟到响应。
- `frontend/src/api/client.js`：统一 REST 封装，带 `X-Session-Id`；SSE 单独处理。
- `frontend/src/types/contracts.ts`：后端真实响应类型；由 `scripts/export_frontend_contracts.py` 生成赋值检查。
- `frontend/src/views/`：`SimpleView`、`ChatView`、`ChartsView`、`RiverView`、`TechView`；`WorkspaceShell` 根据 route meta 切换简易/专业外壳。
- `SafeMarkdown.vue`、`EChart.vue`、`TraceMap.vue`、`PollutionPlayback.vue`、`VisualEvidence.vue` 等承载报告、图表、地图、扩散播放和视觉证据。
- `InverseExperiment.vue`：河道模型页下方的受控反演折叠面板；固定场景、识别/拒绝、下游折线图、JSON 导出。
- `MultiSourceTrace.vue`：多源溯源排查；可粘贴/选择补充许可/排口 CSV，结果显示“候选”和“类型”，不显示为责任认定。
- `utils/questionContext.js`、`agentStream.js`、`keyState.js`、`ragStage.js`：上下文、SSE 解码、配置/阶段文案。

### 数据与模型链路

- 上传/示例 → `load_data` → `Session.df`（观测/插值掩码、`data_identity`、`sample_meta`）。
- 分析 → `find_black_spots`/交叉印证 → `Session.black_spots` → 后端 JSON → 前端 ECharts/Leaflet。
- Agent → 工具结果 + 证据包 → SSE → `full_messages`/`messages`；报告事实由服务端构造，模型只写解释。
- 河道模型 → `RiverConfig`/手工参数 → `river_model` 一维恒定流 → 项目 `river_state`/结果；潮汐仍走纯 Python，质量不守恒，不作为正式 Web 结论。
- 单源反演 → `river_model/inverse.py`：固定排放时段/时长、恒定流、候选源、有界负荷；只有通过拒绝门槛才返回 `estimate`。Web 已开放**固定受控场景**（50 断面、保守氨氮、合成真值），见 `backend/river_inverse.py`；真实数据/Agent 反演仍未开放，不要写成已完成现场反演。
- RAG → 可选依赖 + `text2vec-base-chinese` + `.rag_index` → 片段 + 引用 ID；相似度不是结论概率。

## 关键领域概念

- **双标准黑臭检测**：GB3838-2002 内梅罗指数用于连续评分/排序；2015《城市黑臭水体整治工作指南》用于点级“是/否黑臭”判定；两者不能混用。
- **时空增强评分**：`增强评分 = 内梅罗 × 严重度因子 × (1+1.5×时间因子) × (1+1.5×空间因子)`；同时输出 `black_score` 与 `nemerow_raw`。热点/聚类数量不是污染源数量。
- **污染预测的两层**：源候选预测是可解释规则排序；扩散预测是给定源强/水动力条件的恒定流情景，不是实时预报；不能宣称现场准确率。
- **证据与版本**：分析、报告、卡片、引用、项目都绑定 revision；数据/项目变化后旧结果失效；迟到响应不得写入新项目。
- **仿真身份**：内置六例固定 `synthetic`，`sample_meta` 随项目保存，客户端不能改写；仿真不关联真实企业。
- **数据源权威性**：政府公示 > 商业地图；外部数据源独立降级，缺 Key/网络失败/API 改版不阻断整体流程。

## 必须知道的坑

1. **`X-Session-Id` 必须由后端响应回传**  
   前端在请求头带，后端 `session_middleware` 在中间件层回传（覆盖错误响应）。测试不要手动替客户端带 id 就把用例写完；`tests/后端接口检查.py` 保留“不带 id 查不到数据”的语义。

2. **导入必须用全路径**  
   本机存在指向 `%OTHER_PROJECT%\...` 的 editable 安装。新代码沿用 `backend/__init__.py` 的 sys.path 处理和 `water_quality_mcp.src.water_quality_mcp...` 全路径；短导入可能加载到另一份代码。

3. **端口/代理/Vite 监听**  
   Vite 只监听 IPv6 `[::1]:5173`；生产 `serve_web.py` 监听 `127.0.0.1`。curl/urllib 默认走系统代理，访问本地服务可能 502，需 `--noproxy '*'`。用过的端口可能残留无法回收的监听套接字；`Get-NetTCPConnection` + `Get-Process` 核对，换端口通常比杀进程快。验证修复要看新行为，不要只看 HTTP 200。

4. **字段名检查器两个都别漏**  
   改 `app.py` 跑 `tests/字段名一致性检查.py`；改 `frontend/` 跑 `tests/前端字段名检查.py`；改后端返回字段两个都跑。检查器必须取组件依赖的全部接口键之并集，条件键/兜底键/本地常量要显式豁免并注明原因。

5. **示例 CSV 与 manifest 是字节级契约**  
   `data/samples/*.csv` 必须从工作簿监测表直接导出，不能先 `load_data` 再导出（会插值/清洗/补坐标，抹掉 S06 缺测）。manifest 记录实际 SHA-256/大小/行数；不要手改 CSV/manifest。当前是 V2 卫星水面定线，`test_sample_catalog_regressions.py` 守住坐标到 V2 路线 <10m；不要退回 V1 对角线。

6. **示例载入/项目发布不能提前改绑定**  
   先 `write(bind_session=False)` 创建候选，`activate_new` 回读/物化后才 `bind` + 发布；失败恢复旧绑定，只清理本次未绑定候选。不要改回“`write(new=True)` 直接绑定、之后读快照”。

7. **`.rag_index/chroma.sqlite3` 被 Git 跟踪但每次检索会写**  
   跑完 RAG 相关测试后先 `git checkout -- .rag_index/chroma.sqlite3`；后端占用时先停后端。不要擅自删除/改跟踪状态。

8. **交付打包只认已提交源码**  
   `scripts/package_delivery.py` 用 `git archive HEAD`，拒绝未提交源码/未跟踪文件/被跟踪本机配置；不包含 `.env`、用户项目、模型缓存、`.rag_index`、原始仿真数据。`work/` 被忽略，ZIP 需单独发送；包内 manifest 记录 revision。不要拿未提交工作区冒充某个 revision。

9. **密钥扫描只豁免声明的摘要字段**  
   `scripts/secret_scan.py` 只豁免示例 manifest 的 `sha256`、验证记录顶层 `*_sha256`、媒体证据的 `sha256`/`asset_revision`/`video_revision` 和 32 位 `asset_id`。不要把任意 64 位 hex 加进 allowlist。

10. **测试必须隔离项目与外部服务**  
    用 `WQ_PROJECT_HOME` 指向临时目录；浏览器脚本对隔离项目目录的临时服务运行；`check_ci.py` 设置临时目录并禁止外部请求。前端 fixture 测试新增导入时要在映射里补真实路径。

11. **接口不暴露本机绝对路径；资源读取有界**  
    RAG 状态不返回 `index_dir`；错误信息可操作但不泄露路径/凭证。示例清单 2MB、CSV 20MB 上限；先 `stat()` 再比较声明大小/SHA-256；`OSError` 统一 503，不泄漏成 500。

12. **已知缺陷不要“顺手”改**  
    - `pure_py_hydro.py` 连续性方程遗漏 `B_mid`，非恒定流质量不守恒（残差达蓄水率 103%）；补 `B_mid` 的实验已回滚，需重新推导 Preissmann。
    - HEC-RAS 代码已归档，不参与运行/主测试；非恒定流强制走纯 Python。断面几何是人工规则梯形，不是实测断面。
    - `analysis_config.py` 有两个独立单例；全库无人调用 `set_config`，改动零收益。
    - `TIDAL_AMPLITUDE_BY_REGION` 的 8 个河口键当前不可达（只取 default）。
    - 泛化依赖 `KNOWN_RIVERS_GD` 的 9 条广东河流；`classify_region` 绝大多数判 lowland，山区坡降误差大。根本瓶颈是断面几何，是数据问题。

13. **两份实现必须同步**  
    `app.py` 与 `backend/agent/tools.py` 的工具清单、`app.py` 与 `loaders.py` 的列名映射/时间解析都曾各有一份。发现同类重复实现先合并再改，否则必然漏改一边。

14. **首次启动 bootstrap 会联网装依赖**  
    `start_web.cmd` 先跑 `bootstrap_web.py`，可能创建 `.venv-web` 并下载数百 MB；不要把它当成“秒开”。只做启动预检时用 `serve_web.py --check`。

15. **受控反演 Web 只能用 50 断面、保守氨氮**  
    `river_model/fixtures.py` 的 Web 场景固定 50 断面、`k_nitrification=0`、36+12 观测、4× 网格；本机约 2.5 秒。100 断面同样算例约 7.4 秒；`k_nitrification=0.15` 时 50 断面约 10 秒、100 断面会触发 5000 万节点预算。不要为了“更精确”把 Web 场景改成 100 断面或打开反应耦合；那需要后台任务/SSE，另立任务。

16. **反演 Web 路由必须保持无会话副作用**  
    `/api/river/inverse` 是纯 fixture 计算：不要改成 `get_exclusive_session`（1.5—3 秒会阻塞聊天并返回 409），不要把结果写进 `session.river_ui`（会被 `.wqproj` 序列化），不要调 `remember_prediction`（会让报告失效并推进 `results_revision`）。测试 `tests/test_river_inverse_api.py` 会检查 `results_revision`、`tool_evidence`、`river_ui` 不变。

17. **Web 50 断面和离线 100 断面不是同一口径**  
    Web 通过案例负荷误差约 3.5%，离线验证约 1.26%；文档、PPT、答辩必须分开说。不要把 Web 的 50 断面结果写成“1.26%”，也不要把离线验证写成“页面实时结果”。

18. **ML 代理预试验是不通过的**  
    `scripts/explore_ml_surrogate.py` 的 600 场景预试验：随机划分最好 15.64%，按河长留出最好 33.89%，按计划门槛不接入。不要把“速度提升几百倍”写成“预测准确率”，也不要绕过 Go/No-Go 把代理接进 `fit_single_source` 或 Web。

19. **补充许可/排口 CSV 只是候选筛查层**  
    `backend/candidate_import.py` 解析用户手工提供的记录，最多 200 条；`类型=排口` 才允许“排口/排污口”名称进入排序，未标类型仍按旧过滤。CSV 是用户输入，不核实许可真伪、入河连接或当期排放；不要写成普查全量数据或责任认定。仓库测试只用虚构名称，不提交真实许可/企业数据。

## 文档入口

- `README.md`：项目介绍、安装、启动、来源声明、团队信息。
- `docs/任务队列.md`：Q/N 任务状态、日期、限制。
- `docs/交付说明_20261028.md`：交付物、安装、验收、未验证项。
- `docs/系统说明文档_20261114.md` / `_精华版.pdf`：对外系统说明。
- `docs/国赛叙事与演示计划_20261201.md`：国赛故事、PPT、演示、Q&A。
- `docs/国赛溯源与预测增强计划_20261201.md`：A 物理反演接入 / B ML 代理 / 时间表。
- `docs/受控单源反演Web接入_20261201.md`：A1 实际接入、固定场景、实测耗时、浏览器验收和边界。
- `docs/ML代理可行性_20261201.md`：B 600 场景预试验、Go/No-Go 不通过、不接入。
- `docs/A2许可排口候选导入_20261202.md`：许可/排口 CSV 字段、接口、排序边界和测试记录。
- `docs/Q16协同研判工作台验收.md`、`docs/Q18视觉证据接入阶段A/B_20261029.md`：真实流程与视觉边界。
- `docs/RAG固定评测与融合检索验收.md`、`docs/企业候选预测与直接回答_20261029.md`：RAG 与企业候选边界。
- `docs/代码审计与修改方案.md`、`docs/代码审计-第二轮发现.md`：已确认缺陷与修复进展。
- `data/samples/README.md`：示例来源、字段、缺测规则和演示限制。
- 独立分支 `research/hydro-wq-model`（刻意不并入 main）：HEC-RAS 实测笔记；碰 HEC-RAS 前先读。
