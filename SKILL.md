---
name: scientific-data-cleaning
description: Clean scientific tabular data from an explicit data dictionary and cleaning workorder, including missing sentinels, unit and encoding conversion, duplicate records, format normalization, QC range flags, and auditable data-quality reports. Use when source values and every cleaning action must remain reproducible. Do not use for hypothesis testing, population inference from published aggregates, visualization-only requests, database administration, or academic PPT creation.
---

# 科研数据清洗与处理

## 目标与边界

按案例的数据字典、单位/QC 规则和清洗工单处理**实际提供的表格**，交付可使用的清洗结果、逐单元格动作记录、由最终结果计算的质量报告及符合动态契约的 `result.json`。

当前题集可能提供已发表汇总表的转录副本及明确注入的存储/编码故障，不应把它们描述成原始实验。不得根据领域标签补造数据，不得对缺失或无效源值做均值填补、模型预测或总体统计推断。真值 0、未检测、低于检出限和录入缺失必须保持语义区别。

本 Skill 不负责假设检验、从汇总值反推个体数据、图表美化、数据库权限治理或论文/PPT 写作。

## 1. 先读案例与契约

1. 读取 `/input/case.json`、运行时 `task.md`、`environment/resources.yaml`，以及实际存在的数据字典、工单和 QC 规则。列出文件名、格式、大小、可读性和 SHA-256；不要假定存在 `quality-gold.md`、参考答案或未声明的工具。
2. 原样复制 `case_id`，逐项登记 `output_contract` 的字段、文件名、格式和必填条件。先建立诚实的状态记录；部分完成时说明已完成和受阻部分。
3. 读取实际表头、样例行和全部相关规则，不根据文件名猜字段。确认哪些列是标识符、时间、数值、单位、分组或仅保留字段，以及工单要求的输出范围。
4. 在 `/app/work` 工作，在 `/app/output` 交付。原始输入只读；不得覆盖源文件或把既往运行目录当作新结果。

## 2. 先建立字段级规则台账

处理前逐列写清：

| 项目 | 必须确定的内容 |
|---|---|
| 映射 | 原字段名、目标字段名、数据类型、是否保留原字段 |
| 缺失 | 全局与列级哨兵、原始写法、语义；不得把 `-999`、`NA` 或空白当成 0 |
| 数值 | 小数点约定、科学计数法、精度、有效位及非法值处理 |
| 单位 | 原单位列、逐个别名、目标单位、显式换算因子、来源位置 |
| QC | 转换到目标单位后的上下限；越界时按工单标记、置空或停止，不擅自盖帽 |
| 重复 | 真实主键、允许的键规范化、保留规则、选择理由及冲突处理 |
| 日期 | 允许的输入格式、输出格式、时区是否已给；不猜时区或补齐日期 |
| 证据 | 每条规则在数据字典、工单或 QC 文件中的位置 |

规则不明、相互冲突或字段缺失时，不自行选择方便解释。保留未处理值并标记 `needs_review`，或在无法保证结果正确时停止相关转换。

## 3. 对分隔文本运行确定性清洗器

CSV、TSV、分号或单字符分隔文本，且规则属于支持范围时，按 `references/cleaning-config.md` 编写案例专属 JSON。规则文件是执行依据，不是通用默认答案。

在本赛题中调用：

```text
python /skills/weekly-skill/scripts/clean_table.py /app/work/input.csv /app/work/cleaning-rules.json /app/work/cleaning-run
```

`OUTPUT_DIR` 必须不存在，脚本会生成：

- `input-snapshot.csv`：与输入逐字节相同的快照；
- `cleaning-rules.json`：与实际执行规则逐字节相同的快照，避免只留哈希却无法复跑；
- `cleaned.csv`：仅含明确映射的目标列；
- `cleaning-actions.csv`：行号、原字段、原值、新值、动作和依据；
- `quality-report.json`：输入/输出/规则/脚本哈希、Python 与平台信息、行列计数、逐字段缺失数/缺失率/动作、重复组和状态；
- `quality-report.md`：由同一个 report 对象生成的可读报告，不另写一套数字。

脚本不填补任何值，不自动猜编码、单位、主键或日期。默认重复冲突报错；越界默认保留并标记。只有工单明确要求时才配置其他动作。

若为 XLSX、数据库或复杂嵌套格式，先按 `resources.yaml` 检查实际可用工具。不得声称该 CSV 脚本已经处理这些格式；沿用同一字段台账和审计原则编写案例适配步骤，并保留等价证据。

## 4. 缺失、异常和重复不得静默消失

- **缺失**：识别的哨兵在清洗表中保持为空，动作记录保留原 token。全列缺失仍可交付，但报告须给出输入和输出缺失数。
- **异常**：单位换算后再比较 QC 范围。未知单位、非有限数和混合小数分隔符停止；不得为通过检查而删除真实高值。标记为 `needs_review` 的结果不是已确认正确的数据。
- **重复**：空主键不合并。仅使用工单指定的真实键和保留策略；冲突未解决时停止。保留、删除及选择理由都进入动作记录，不能因整行不完全相同就忽略同键记录。
- **格式**：字符串大小写、空白和 Unicode 规范化只作用于明确配置的列。不得对全表做 NFKC，以免改变化学式或科学符号。

## 5. 报告必须由最终结果重算

1. 重新打开保存后的 `cleaned.csv`、`cleaning-actions.csv`、`quality-report.json` 和 `quality-report.md`，确认可解析、列名完整、行数一致，JSON 与 Markdown 的共享数字一致。
2. 核对 `rows_input = rows_output + rows_removed_as_duplicates`；逐列核对缺失计数、缺失率、直接字段动作、重复组与输出是否一致。0 行分母的缺失率必须为 `null`。
3. 核对输入快照和原输入、规则快照和实际规则的 SHA-256 相同，其他输出哈希与报告相同；抽查至少一个缺失、一个单位换算、一个真值 0 和每个重复组。仅凭输出目录中的输入与规则快照另选新目录复跑，清洗表和动作表应保持一致。
4. 若案例要求后续统计、图表或查询，只使用确认可用的清洗值，保存实际代码/查询及来源定位。汇总表不支持时就明确不计算，不能用插补值制造统计结果。
5. 报告数字不得凭自然语言另写。若人工或另一脚本继续修改清洗表，必须重新生成动作、计数和哈希。

## 6. 按动态契约交付

把案例要求的真实文件放入 `/app/output`，文件名与字段以当前 `output_contract` 为准；不要用本 Skill 的默认文件名替代合同指定名称。`result.json` 至少包含准确的 `case_id` 和全部必填字段，引用实际存在的最终产物，并写明：

- `completed`、`no_rows`、`needs_review`、`partial` 或失败状态；
- 实际读取的输入和规则来源；
- 完成的主要处理、未解决问题和需要人工确认的范围；
- 输出路径、行数及哈希等可核验信息（若合同要求）。

只声明脚本真实支持和本次实际运行的检查。未取得正式案例、未完成基础 Agent 对照或未验证的格式，不得写成已通过。

## 7. 失败与最小交付

空表生成带表头的结果和 `no_rows` 报告；全缺失列保留并报告。编码错误、损坏行、未知单位、主键冲突、非法配置、权限不足或已有输出目录均须给出具体错误，不能静默覆盖或输出假成功。

若无法完成全部案例，保留可复核的部分结果和规则台账，在 `result.json` 标明阻塞字段与原因。不要临时下载未声明依赖，也不要为了得到完整表面结果而猜值。
