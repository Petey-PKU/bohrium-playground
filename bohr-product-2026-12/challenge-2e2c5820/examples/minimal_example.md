# 光学读数复核 · 4.1 可执行示例

在包根目录运行 `python3 -B eval_kit/evaluate.py`。程序读取下方工单、论文算例和两个 JSON 块，在临时目录依次运行 inspect、finish 和 replay，逐字段对照输出，并另测双策略选版和评审合并。手动运行时将两个文本块依次保存为 `input/task.md`、`input/paper.md`，第一个 JSON 块保存为 `input/case.json`，按 README 操作。

```text
Check time and budget. Recommend the latest eligible version. Require PI review before release.
```

```text
Historical illustration only
| resource | unit_price |
| --- | --- |
| reader | 9 |
```

## 输入

```json
{
  "case_id": "demo-optics",
  "budget_cap": 200,
  "deadline_hours": 7,
  "resources": {
    "reader": {
      "status": "available",
      "hourly_rate": 40,
      "capacity_hours": 4
    }
  },
  "sample_supply": {
    "available": 6
  },
  "parameter_domains": {
    "gain": {
      "unit": "dB",
      "allowed_values": [
        2,
        4
      ]
    }
  },
  "plans": [
    {
      "plan_id": "optics",
      "hypothesis": "Reference drift differs across trays",
      "controls": "dark slide",
      "risks": "Pause on reference drift",
      "ethics": "inert slide set",
      "equipment": [
        "reader"
      ],
      "bookings": [
        {
          "equipment": "reader",
          "start": "2027-04-09T02:00Z",
          "end": "2027-04-09T06:00Z"
        }
      ],
      "cost_items": [
        {
          "name": "reader",
          "qty": 4
        }
      ],
      "steps": [
        {
          "id": "warm",
          "wait_hours": 2
        },
        {
          "id": "scan",
          "depends_on": [
            "warm"
          ],
          "equipment": "reader",
          "duration_hours": 4
        }
      ],
      "samples": {
        "groups": 2,
        "replicates": 3,
        "attrition_rate": 0
      },
      "parameters": {
        "gain": {
          "value": 3,
          "unit": "dB"
        }
      }
    }
  ],
  "output_contract": {
    "type": "object",
    "additionalProperties": false,
    "required": [
      "case_id",
      "status",
      "overall_verdict",
      "recommended_plan_id",
      "decisions"
    ],
    "properties": {
      "case_id": {},
      "status": {},
      "overall_verdict": {},
      "recommended_plan_id": {},
      "decisions": {
        "type": "array",
        "items": {
          "type": "object",
          "additionalProperties": false,
          "required": [
            "plan_id",
            "total_cost",
            "elapsed_hours",
            "blocker_codes",
            "revision"
          ],
          "properties": {
            "plan_id": {},
            "total_cost": {},
            "elapsed_hours": {},
            "blocker_codes": {},
            "revision": {
              "type": "object",
              "additionalProperties": false,
              "required": [
                "status",
                "changes",
                "remaining_blockers"
              ],
              "properties": {
                "status": {},
                "changes": {},
                "remaining_blockers": {}
              }
            }
          }
        }
      }
    }
  }
}
```

## 实际运行的示例输出

```json
{
  "decisions": [
    {
      "plan_id": "optics",
      "blocker_codes": [
        "PARAMETER_OUT_OF_DOMAIN"
      ],
      "total_cost": 160,
      "elapsed_hours": 6,
      "revision": {
        "status": "verified_minimal_revision",
        "changes": {
          "parameters.gain": {
            "value": 2,
            "unit": "dB"
          }
        },
        "remaining_blockers": []
      }
    }
  ],
  "case_id": "demo-optics",
  "status": "completed",
  "overall_verdict": "infeasible",
  "recommended_plan_id": null
}
```

## 如何复核

1. 账本 `conflict_evidence` 采用 `case.json#/resources/reader/hourly_rate` 的 40，舍弃 `paper.md#line:4` 的历史示例价 9。占机 4 h 共 160。预约从 2027 年 4 月 9 日 02:00 UTC 到 06:00 UTC，预热需 2 h，最晚 00:00 UTC 开始。
2. 在 `plan_audits[0].counterfactual.trials` 核对三个状态。原版增益 3 dB 超出离散集合。2 和 4 dB 均改一处且费用相同，故有两个并列最优解。`revision` 按修改记录字典序列出 2 dB。原版依旧不可行，推荐为空。
3. 按 `calculation_index` 中 `C1.2` 的指针查对照评审，`C1.4` 的 working 指向费用、时间和样本计算。技术修订尚需负责人核对读数有效性并签字。闭合结果未声明的内容保留在账本、报告和清单。
