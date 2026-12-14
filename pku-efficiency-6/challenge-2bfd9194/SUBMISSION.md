# 作品说明：`research-library-steward`（科研资料入库、版本管理与归档 Skill，v3.0）

## 一、好任务：解决什么真实问题，为什么值得做

科研课题在结题交接、数据归档和资料库修复时，最容易断链的环节往往不是“文件多”，而是“看似整理完了，实际不可信、不可复跑、找不到现行版”：

1. **纸面建议代替真实执行**：普通 Agent 往往只写“建议恢复某文件到某目录”，或把去重指针日志当成已完成恢复，目标文件根本未落地。
2. **目录与原生契约冲突**：不同课题有各自明确的 `output_contract` 字段结构、文件命名与目标路径要求；硬套私有目录前缀或篡改文件名大小写/空格会导致交接失败。
3. **同模板文档误并、现行版检索倒置与元数据串味**：多份共享实验模板的独立报告易被文本相似度强行合并成“版本冲突”；按旧文件名查现行版时，作废文件常因精确字面命中排在现行版前面；伴随表格中的项目号易按标题串味到旧版本。
4. **权限越界、机密泄露与静默跳过**：容器 root 环境下普通 `open()` 无法识别 `chmod 000` 文件；复制时易放宽 `0600` 权限或将禁止公开的机密正文泄入公开目录/元数据表；坏文件与越界软链易被静默忽略。

本 Skill（v3.0）以**“原生工单契约第一公民 + 2 命令轻量高杠杆执行 + 真实可核验恢复与防误并身份图 + 8 门禁独立回放”**为核心，让 Agent 既能保持高推理自由度，又能产出 100% 可复核、可交接的科研归档结果。

---

## 二、好作品：v3.0 架构、调用流程、输入输出与适用条件

### 1. 极简 2 命令架构（低轮次开销、安全早期检查点）
- **零强制三方依赖**：纯 Python 3.9+ 标准库即可离线运行；自动探测容器内 `fitz`/`pypdf`/`pdftotext`/`pdftoppm + tesseract`（受 120s 全局 OCR 预算保护），轻度缺少 `%%EOF` 的 PDF 允许只读抢救提取，不可恢复的损坏 PDF 隔离入 `quarantine/`。
- **Command 1（`scripts/steward_engine.py` — 只读盘点 + 身份建模 + 安全早期检查点）**：
  - 永不修改 `/input`；执行 `lstat` 4 元组权限核查、`/input` 软链沙箱隔离、魔数嗅探、SHA-256 缓存提取与带出处元数据抽取（动态融合 `templates/metadata_mapping.json` 列别名，版本专属字段仅按精确路径/唯一文件名/DOI 匹配，防跨版本串味）。
  - 构建证据驱动的身份与偏序行政版本 DAG：仅字节相同、标准化内容等价、显式行政指令或强标识才自动归并；中等文本相似度（如共享实验模板的多份独立报告）保留为独立文档并输出至 `similarity_candidates` 供审阅，支持 `separate_documents` 显式拆分。
  - 自动解析真实恢复指令（如 `Recover X to Y` / `case.json#/operations`）并与检索任务分离；执行**意图感知别名转发检索**（对现行版查询提及旧文件名时，自动将 `canonical_current` 置顶并记录 `forwarded_from_superseded`）。
  - 首轮即对无歧义授权文件执行安全早期物化并写出初始 `manifest.json`、`SHA256SUMS.txt` 与诚实 `partial` 的 `result.json`，保障中断容错；生成紧凑 `review_digest.md`。
- **语义审阅（按需写 `/app/work/reviewed_decisions.json`）**：
  - 支持直接声明可执行 `operations[]`（`restore`/`copy`/`place`）、`version_decisions[]`（兼容 `file_id` 或 `rel_path` 及 `separate_documents`）、精确 `/app/output` 相对 `custom_target_paths`（保留空格与原大小写，不强制加 `library/`）、有依据的 `metadata_decisions`（校验行号/页码边界）、以及任意原生 `contract_field_values` 或严格闭合 schema 的 `native_result`。
- **Command 2（`scripts/finalize_and_verify.py` — 真实执行操作 + 原子物化 + 原生投影 + 集成 8 门禁校验）**：
  - 真实执行所有工单与 Agent 声明的恢复操作，核验源/目标双 SHA-256 并登记入 `SHA256SUMS.txt` 与 `repair_actions.jsonl`。
  - 原子切换 `/app/output/library/` 时完整保留用户在 `library/` 下自建的额外产物；严守 `0600` 权限不放宽、严禁 `disclosure_prohibited` 机密正文落盘公开目录或泄露入 CSV/JSON。
  - 原生 `output_contract` 第一公民：彻底移除私有系统键覆盖死锁，兼容 `nullable` 字段与 `additionalProperties: false` 闭合投影；集成运行 8 门禁校验并输出简明 JSON 摘要（`replay_verify.py` 随包复制到 `/app/output/` 供第三方独立复跑）。

### 2. 适用条件与边界
- **适用**：多目录/多格式科研资料入库、重复与别名去重、行政版本备注裁决、元数据溯源、指定路径恢复与长期归档交接。
- **不适用 / 边界**：不修改 `/input` 原始数据；不读取无权限（`chmod 000`）或越界软链；不猜测损坏/加密文件正文；无依据的元数据覆写会被明确拒收并记入异常台账；若工单要求可编辑 Office/幻灯片/图表产物，按契约同时渲染真实 PDF/PNG 预览。

---

## 三、好效果：自包含离线验证（`eval_kit/evaluate.py`，`A01–A20`）

所有数值均由 [eval_kit/evaluate.py](eval_kit/evaluate.py) 在临时目录实时运行并从产物动态计算得出（合成夹具仅用于工程自测，不冒充平台正式案例成绩）：

| 实测维度（合成夹具实时动态计算） | 朴素基线（按文件名/mtime） | 本 Skill v3.0（`research-library-steward`） |
|---|---:|---:|
| 同名跨目录覆盖次数 | `1`（丢失文件） | **`0`**（哈希防冲突双保留） |
| 静默跳过文件数（文件守恒） | `2` | **`0`**（守恒 100% 成立） |
| 行政备注对抗 `FINAL_v3` 命中正确现行版 | `false` | **`true`** |
| 损坏/伪装文件隔离数 | `0` | **`3`**（含 ZIP-Slip 拦截） |
| 别名转发与意图感知现行版检索 | 未实现 | **`true`**（搜旧文件名求现行版，`canonical_current` 排第 1） |
| 真实 `restore` 恢复操作与精确原生路径（含空格/大写后缀） | 未实现 | **`true`**（`A17`，双 SHA-256 核验 + 保留自建产物） |
| 9 篇共享模板独立报告防误并 | 易误并 | **`9/9` 独立保留**（`A18`，零伪冲突） |
| 原生闭合契约（`summary:string` + `additionalProperties:false` + `nullable`） | 未实现 | **`true`**（`A19`，`completed 8/8`） |
| 机密文件防泄露 + 伴随元数据防跨版本串味 | 未实现 | **`true`**（`A20`，零正文泄露、零串味） |
| 8 门禁校验与 3 次干净目录确定性复现 | 未保证 | **`8/8 PASS` / `3/3 一致`**（本地确定性链路 ~0.76s） |

完整 20 项回归覆盖 `A01–A20`（含占位符拦截、孤立作废无 canonical、偏序分叉不伪造边、版本逆转无环、歧义基名告警、正负号保真、篡改别名指针拦截、坏 PDF 隔离、无依据元数据拒收、精确 ID 与零伪命中、同名不同目录伴随表隔离，以及 v3.0 新增 `A17–A20` 真实工单与闭合契约验证）。
