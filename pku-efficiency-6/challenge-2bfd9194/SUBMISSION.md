# 作品说明：`research-library-steward` v2.0.1（科研资料入库、版本管理与归档 Skill）

## 一、好任务：解决什么真实问题，为什么值得做

真实科研资料库修复与交接工单往往包含多格式文件（PDF、OOXML、Markdown、表格、压缩包）、改名副本与别名登记表、行政版本备注（administrative version notes）、有瑕疵的伴随元数据、需要恢复的搜索与索引操作，以及权限与损坏异常。基础 Agent 在此类场景中的典型短板包括：

1. **只靠文件名或 mtime 判版本**：误把名为 `FINAL_v3` 或修改时间较新的旧稿当现行版本，或将行政换名/同字节重新登记过度推断为论文出版修订；
2. **忽略工单真实要求与假完成**：对 `output_contract` 中必填字段敷衍占位、覆盖系统字段、或对无权限（`chmod 000`）、坏软链、越界软链、截断 PDF（保留 `endobj` 但缺 `%%EOF`）静默跳过；
3. **覆写后磁盘与清单脱节**：模型语义改判后仅改 JSON 不重构磁盘目录与校验和，或在三节点反转时在版本图中产生环或残余边；
4. **科学语义被粗暴归一化抹掉**：去标点归一化将 `+0.12 mV` 与 `-0.12 mV` 误判为内容等价，或用截断材料/归档目录清单做全文去重；
5. **无法独立复核**：缺少同权限边界的独立重扫输入盘点、别名指针双哈希校验与可复跑验证脚本。

---

## 二、好作品：v2.0.1 架构、核心流程与适用边界

### 1. 四阶段单一终态架构（工作流与代码事实严格一致）
1. **Stage 1（先读完整工单）**：完整阅读 `/input/case.json` 与 `/input/task.md`，识别全部 `output_contract` 必填字段与类型、必交文件、目录/命名/权限约束、全部搜索/提问任务（中英文问句与祈使指令去重避碰）与解压限制（`scripts/workorder.py`）。
2. **Stage 2（纯只读盘点、身份分析与增量检查点：`scripts/steward_engine.py`）**：
   - **不提前物化磁盘目录**；按 Checkpoint 0（工单）→ Checkpoint 1（盘点）→ Checkpoint 2（抽取与分析）原子写入诚实的早期 `partial` `result.json`；
   - 四元组权限审计（`posix_mode` / `declared_access_policy` / `effective_readability` / `authorized_for_disclosure`，在 `root` 环境下亦能拦截 `chmod 000` 文件与目录）、软链严格限制在 `/input` 内、ZIP-slip 防护、统一单调时钟 120s OCR 预算与按 `(sha256, detected_kind, is_corrupt, is_empty)` 隔离的抽取缓存；
   - **四实体身份与偏序版本模型（`scripts/library_identity.py`）**：拆分 `document_id`、`file_id`、`content_id`、`alias_id`；解析 Markdown 列表/表格、CSV/TSV（支持引号换行）、完整多数组 JSON（不回落散文误扫）、平衡花括号 BibTeX、XLSX 真实工作表与 `<row r>` + `c@r` 稀疏列；精确路径与唯一 basename 分离避免跨目录伴随表污染；保留行政偏序、显式 `mark_canonical` 优先于 P2、同字节行政替代优先选定行政现行存储代表、孤立作废与未决分叉置 `canonical_file_id = null`；保留科学符号（`+ - < > = % ±`）并由独立资格字段保护内容等价去重；
   - 输出逻辑文档信息卡 `/app/work/review_digest.md`（带显式截断与分页提示）、待裁决队列 `/app/work/review_queue.json`，并提供 `--read-doc --offset --max-chars` 与零假命中别名转发 `--query`。
3. **Stage 3（语义审查与裁决）**：Agent 审阅真实原文与行政备注，提交 `/app/work/reviewed_decisions.json`（显式声明 `review_completed: true`、支持三节点反转自动消环、歧义裁决、带真出处和值落盘校验的元数据裁决及工单定制字段）。
4. **Stage 4（单一终态同分区原子重建 + 8 门禁独立验收：`scripts/finalize_and_verify.py` & `scripts/replay_verify.py`）**：
   - 保护系统字段（`case_id`、`status`、`summary`、`artifacts` 等）不被定制字段覆写；严格校验元数据覆写来源文件存在、定位符有效且**拟写入值本身**落盘于原文引文；
   - 在 `/app/output/` 同文件系统内临时目录物化（避免 `EXDEV`；复制失败时不覆盖已有有效归档；绝不扩大 `0600` 权限），精确副本写入双哈希 `.alias.json`，先落盘全部业务产物与 `workorder_contract.json` 快照，再核算 `requirement_coverage.json` 并运行 **8 门禁独立验证**（含 root 一致权限边界重扫 `/input`、原件 SHA-256 抽核、完整 `SHA256SUMS.txt` / CSV / `version_lineage.json` 集合对账），全部通过且无未解阻塞后才将 `result.json["status"]` 锁定为 `"completed"`。

### 2. 适用条件与明确边界
- 仅依赖 Python 3.9+ 标准库即可运行，自动探测容器内 `fitz`/`pypdf`/`pdftotext`/`pdftoppm+tesseract`；
- 无法解密带密码 PDF 或绕过操作系统权限拒绝；截断材料（>80 页或 >5 MiB）、纯 Python PDF 近似降级提取及归档目录列表均不参与全文等价去重；绝不修改 `/input` 或虚构出版修订。

---

## 三、好效果：自包含离线验证包（`eval_kit/`）实测结果（本地合成夹具，非官方隐藏案成绩）

> 说明：本地合成夹具用于验证确定性解析、检索、产物生成和指定门禁规则，未包含真实 Agent 推理过程。检索与验证指标由 `PYTHONDONTWRITEBYTECODE=1 python3 eval_kit/evaluate.py` 从运行产物实算，未在朴素基线中实现的能力单独标注为 `not_implemented_in_naive_baseline`。正式质量增益与效率增益以平台 Harbor 对照评测为准。

### 1. 同夹具局部指标对照（朴素文件名/mtime 脚本 vs. 本 Skill v2.0.1）

| 评估指标（本地合成多格式对抗资料库；本夹具含预期权限/损坏/冲突异常，最终业务状态诚实为 `partial` + `8/8` 门禁） | 朴素基线（文件名/mtime） | 本 Skill v2.0.1（从运行产物实算） |
|---|---:|---:|
| 跨目录同名文件覆盖次数 | 1 | **0**（哈希后缀消歧） |
| 不可读/坏链静默跳过数 | 2 | **0**（独立重扫 `/input` 100% 守恒） |
| `FINAL_v3`+新 mtime 陷阱现行版判定 | 错误 | **正确**（行政备注胜出） |
| 损坏/伪装/空文件隔离数（含 `endobj` 截断 PDF） | 0 | **3**（严格 `%%EOF` 检测） |
| 别名转发搜索命中数（2 条别名查询，均验证 `alias_matched` 非空） | `not_implemented_in_naive_baseline` | **2 / 2** |
| ZIP-slip 路径穿越阻断 / 偏序保持 / 科学正负号保持 | `not_implemented_in_naive_baseline` | **全部保持 (`true`)** |
| 8 门禁独立复核 & 3 次干净目录确定性校验 | 无校验 | **8/8 PASS · 3/3 核心事实一致**（本地确定性脚本链路耗时 ~0.98s，不含真实 LLM 推理） |

### 2. 16 项负对照与边界回归（`A01–A16`，16/16 全部 PASS）
- **核心架构回归（`A01–A10`）**：`A01` 缺必填 `answers` 拒过 G7；`A02` 孤立作废无 canonical；`A03` 偏序不造假边；`A04` 版本反转后零环且磁盘/清单全同步；`A05` 多目录同名备注报 `ERR_AMBIGUOUS_BASENAME_REF`；`A06` 科学符号（`+0.12 mV` vs `-0.12 mV`）不误等价；`A07` 别名指针篡改 `{}` 被 G3 捕获；`A08` 含 `endobj` 缺 `%%EOF` 截断 PDF 隔离；`A09` 无依据元数据覆写拒收；`A10` 修复后别名搜索命中现行目标。
- **发布前新增深度回归（`A11–A16`）**：`A11` 九文档精确 `F0009`/`DOC-009` 命中且不存在查询零假命中；`A12` 空答案 `{}`、manifest 指针、嵌套占位及篡改 `case_id` 全部拒收，同时放行合法文件名 `todo-list.csv` 与编号 `TBD-123`；`A13` 声明 `required_files` 时首次运行与二次重跑均一致获得 `completed + 8/8`；`A14` 同字节行政替代（`copy.txt supersedes a.txt`）与显式 `mark_canonical` 优先于 P2；`A15` 三节点反转自动消环且确认已有 `alias_of` 零重复边；`A16` 真实引文配虚构值（`Lin measured` 配 `Tube Furnace`）拒收，且伴随表 `x/a.txt` DOI 不跨目录污染 `y/a.txt`。
