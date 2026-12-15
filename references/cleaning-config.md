# `clean_table.py` 配置与接口

## 调用

```text
python /skills/weekly-skill/scripts/clean_table.py INPUT.csv RULES.json OUTPUT_DIR
```

`INPUT.csv` 和 `RULES.json` 必须可读，`OUTPUT_DIR` 必须不存在。成功返回 0 并在 stdout 输出运行摘要；配置、编码、单位、主键或文件错误返回 2，并在 stderr 给出具体原因。失败时不要复用同一输出目录，应新建运行目录以保留故障现场。

运行时仅使用 Python 标准库。输入与输出路径按案例实际位置调整；不要假定输入名一定是 `input.csv`。

## 最小结构

```json
{
  "version": 1,
  "csv": {"encoding": "utf-8-sig", "delimiter": ","},
  "missing_tokens": [""],
  "columns": [
    {"source": "sample", "target": "sample_id", "kind": "string", "trim": true}
  ],
  "duplicates": {"keys": ["sample_id"], "strategy": "error"}
}
```

所有 `source` 必须存在于原表，`target` 不得重复。默认不允许遗漏原字段；确实只交付部分字段时设置：

```json
"allow_unmapped_source_columns": true
```

被省略的字段会列入质量报告的 `unmapped_source_columns_dropped`。单位列虽可不进入结果表，也必须存在于输入表。

## 列规则

### 字符串

```json
{
  "source": "sample",
  "target": "sample_id",
  "kind": "string",
  "trim": true,
  "collapse_whitespace": true,
  "unicode_form": "NFC",
  "case": "upper"
}
```

- `trim`、`collapse_whitespace` 默认 `false`；仅在工单允许时启用。
- `unicode_form` 只支持 `NFC` 和 `NFKC`，默认不规范化。
- `case` 支持 `upper`、`lower`、`casefold`，默认保持大小写。
- 可选 `allowed_values` 限定合法值；`on_invalid` 为 `error`（默认）或 `blank`。置空仍保留原值和动作，不是填补。

### 数值与单位

```json
{
  "source": "concentration",
  "target": "concentration_mg_L",
  "kind": "number",
  "missing_tokens": ["-999", "NA"],
  "decimal_comma": false,
  "unit_column": "unit",
  "unit_factors": {
    "mg/L": "1",
    "μg/mL": "1",
    "µg/mL": "1",
    "ug/mL": "1",
    "g/L": "1000"
  },
  "min": "0",
  "max": "2000",
  "on_out_of_range": "flag",
  "on_invalid": "error"
}
```

- 数值用 `Decimal` 处理，支持科学计数法，不转二进制浮点；单位乘法按操作数位数提高运算精度，避免默认 28 位上下文截断高精度十进制输入。
- `decimal_comma` 只有在工单明确时设为 `true`；同时含逗号和句点的值会作为歧义停止。
- `unit_factors` 的键是原表单位写法，值是乘到目标单位的因子。上例中 `1 μg/mL = 1 mg/L`，`1 g/L = 1000 mg/L`。别名必须来自字典或已确认的等价关系，不能靠脚本猜测。
- `min`、`max` 使用**换算后的目标单位**。默认 `flag` 保留越界值并将状态设为 `needs_review`；`blank` 只在工单明确要求时使用。脚本不支持盖帽、删除越界行或插补。
- 默认将全局 `missing_tokens` 与列级 `missing_tokens` 取并集，按去首尾空白后的原 token 匹配。若某列中的 `NA` 等字符串是合法文本而非缺失，可设置 `"use_global_missing": false`，只使用该列自己的缺失表。未列出的字符串不会被擅自当成缺失。

### 日期

```json
{
  "source": "date",
  "target": "analysis_date",
  "kind": "date",
  "formats": ["%Y/%m/%d", "%Y-%m-%d"],
  "output_format": "%Y-%m-%d",
  "on_invalid": "error"
}
```

只接受 `formats` 明确列出的形式。日期时间不会自动换算或补造时区；含 `%z` 的输入若需要保留偏移，应明确配置输出格式并在报告中说明。无法匹配时默认停止，`blank` 只表示保留缺失，不表示猜出日期。

### 原样保留

```json
{"source": "note", "target": "note", "kind": "passthrough"}
```

`passthrough` 保留单元格内容，包括引号内的多行文本。输出 CSV 使用 UTF-8 和 LF 记录换行；单元格内部的换行按输入保留。

## 重复记录

```json
"duplicates": {
  "keys": ["sample_id", "analysis_date"],
  "strategy": "most_complete",
  "reason": "工单指定：同一标准化主键保留非空目标字段最多的记录。"
}
```

支持：

- `error`：发现同键即停止，默认且最安全；
- `keep_first`、`keep_last`：按输入顺序保留，必须写 `reason`；
- `most_complete`：保留目标字段非空数最多者；并列时停止，必须写 `reason`。

键使用清洗后的目标列。任一键为空的记录不参与相互去重，并记录 `missing_key`。原行号、保留行、删除行和理由均写入动作记录与质量报告。近似字符串是否属于同一键由显式字符串规范化决定，脚本不做模糊匹配。

## 产物与状态

每次成功运行生成六个文件：

| 文件 | 用途 |
|---|---|
| `input-snapshot.csv` | 原输入的逐字节副本 |
| `cleaning-rules.json` | 实际执行规则的逐字节副本 |
| `cleaned.csv` | 配置映射后的清洗表 |
| `cleaning-actions.csv` | 行号、原列、原值、新值、动作、依据 |
| `quality-report.json` | 状态、运行时、行列计数、逐字段缺失/缺失率/动作、重复组、未映射列及哈希 |
| `quality-report.md` | 由同一 report 对象生成的可读摘要，与 JSON 共享计数和证据 |

`completed` 表示规则执行完成且无待复核动作；`needs_review` 表示存在非法置空、越界或空主键等动作；`no_rows` 表示输入无数据行。三者都不等于通过领域专家验收。`imputation_performed` 固定为 `false`。

`runtime` 保存实际 Python 版本、平台及输入/规则/输出目录名。每个目标字段记录输入/输出缺失数、缺失率和直接针对该字段的动作计数；分母为 0 时缺失率为 `null`，Markdown 显示 `N/A`。复合主键动作保留在重复组中，不拆成普通字段计数。

质量报告中的输入快照、规则快照、清洗表、动作表和 Markdown 均带 SHA-256。若同一单元格同时发生单位换算和越界，其主动作记为 `out_of_range`，`detail` 同时包含原单位、换算因子和 QC 处置；该单元格不会再重复计为一条 `unit_converted` 动作。后续若修改任何结果，必须重跑或重新计算报告及哈希。

## 仅凭输出目录独立复跑

将原运行目录记为 `RUN`，另选一个不存在的新目录 `REPLAY`：

```text
python /skills/weekly-skill/scripts/clean_table.py RUN/input-snapshot.csv RUN/cleaning-rules.json REPLAY
```

在相同 Python 环境和相同脚本版本下，`cleaned.csv` 与动作表应逐字节一致；运行时的输入/规则文件名会按复跑参数如实变化。不要把复跑输出放回原目录。

## 明确限制

- 当前脚本只处理单表分隔文本，不直接读取 XLSX、数据库、PDF 或多表连接。
- 不执行统计填补、分布建模、模糊去重、自动单位识别、时区推断或异常值自动删除。
- 配置正确性仍须由数据字典、工单和 QC 文件支持；脚本能复算规则，不能证明规则本身科学正确。
- 大型表会先读入内存；若案例规模或资源限制不允许，应在工作记录中说明并采用经验证的流式适配，不得假装本脚本已完成。
