#!/usr/bin/env python3
"""Deterministic, audit-first cleaning for explicitly configured scientific tables.

Invocation:
    python clean_table.py INPUT.csv RULES.json OUTPUT_DIR

The output directory must not already exist. No source value is imputed.
"""

import argparse
import csv
import hashlib
import io
import json
import platform
import shutil
import sys
import unicodedata
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path


class CleaningError(Exception):
    pass


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def require(condition, message):
    if not condition:
        raise CleaningError(message)


def decimal_text(value):
    if value == 0:
        return "0"
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def parse_decimal(text, decimal_comma, context):
    value = text.strip()
    if decimal_comma:
        require(not ("." in value and "," in value),
                f"{context}: ambiguous mixed decimal separators")
        value = value.replace(",", ".")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise CleaningError(f"{context}: invalid decimal {text!r}") from exc
    require(parsed.is_finite(), f"{context}: non-finite numbers are not accepted")
    return parsed


def missing_rate(count, total):
    return count / total if total else None


def markdown_report(report):
    def rate_text(value):
        return "N/A" if value is None else str(value)

    lines = [
        "# 数据质量报告", "",
        f"- 状态：`{report['status']}`",
        f"- 输入行数：{report['rows_input']}",
        f"- 输出行数：{report['rows_output']}",
        f"- 重复删除行数：{report['rows_removed_as_duplicates']}",
        f"- 执行插补：{str(report['imputation_performed']).lower()}",
        f"- Python：{report['runtime']['python_version']}",
        f"- 平台：{report['runtime']['platform']}", "",
        "## 字段级问题与动作", "",
        "| 字段 | 输入缺失 | 输入缺失率 | 输出缺失 | 输出缺失率 | 动作计数 |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for target, column in report["columns"].items():
        actions = "; ".join(f"{key}={value}" for key, value in column["actions_by_type"].items()) or "无"
        lines.append(f"| {target} | {column['missing_input']} | {rate_text(column['missing_rate_input'])} | "
                     f"{column['missing_output']} | {rate_text(column['missing_rate_output'])} | {actions} |")
    lines.extend(["", "## 重复记录", ""])
    if report["duplicate_groups"]:
        for group in report["duplicate_groups"]:
            lines.append(f"- 键 `{json.dumps(group['key'], ensure_ascii=False)}`：输入行 {group['input_rows']}；"
                         f"保留 {group['kept_row']}；删除 {group['dropped_rows']}；理由：{group['reason']}")
    else:
        lines.append("无重复组。")
    dropped = report["unmapped_source_columns_dropped"]
    lines.extend(["", "## 未映射源字段", "",
                  "、".join(f"`{name}`" for name in dropped) if dropped else "无。",
                  "", "## 处理说明", ""])
    lines.extend(f"- {note}" for note in report["notes"])
    lines.extend(["", "## 源证据与哈希", "",
                  "| 产物 | 文件 | SHA-256 |", "|---|---|---|"])
    for name, artifact in report["artifacts"].items():
        lines.append(f"| {name} | {artifact['path']} | `{artifact['sha256']}` |")
    lines.extend(["", "JSON 报告保存同源的机器可读计数、运行时信息和产物哈希；Markdown 摘要不替代逐单元格动作记录。", ""])
    return "\n".join(lines)


def normalize_string(raw, rule):
    value = raw
    if rule.get("trim", False):
        value = value.strip()
    if rule.get("collapse_whitespace", False):
        value = " ".join(value.split())
    if rule.get("unicode_form"):
        form = rule["unicode_form"]
        require(form in {"NFC", "NFKC"}, f"unsupported unicode_form {form}")
        value = unicodedata.normalize(form, value)
    case = rule.get("case")
    require(case in {None, "upper", "lower", "casefold"}, f"unsupported case {case}")
    if case == "upper":
        value = value.upper()
    elif case == "lower":
        value = value.lower()
    elif case == "casefold":
        value = value.casefold()
    return value


def missing(raw, tokens):
    return raw.strip() in tokens


def invalid_value(rule, text, context):
    policy = rule.get("on_invalid", "error")
    require(policy in {"error", "blank"}, f"unsupported on_invalid {policy}")
    if policy == "error":
        raise CleaningError(f"{context}: invalid value {text!r}")
    return ""


def convert_cell(raw, rule, source_row, row_number, global_missing, unit_cache):
    source = rule["source"]
    target = rule["target"]
    context = f"row {row_number}, column {source!r}"
    tokens = set(rule.get("missing_tokens", []))
    if rule.get("use_global_missing", True):
        tokens |= set(global_missing)
    if missing(raw, tokens):
        return "", {"action": "missing", "detail": "explicit missing token; retained as missing"}

    kind = rule.get("kind", "string")
    if kind == "passthrough":
        return raw, None

    if kind == "string":
        value = normalize_string(raw, rule)
        allowed = rule.get("allowed_values")
        if allowed is not None and value not in allowed:
            value = invalid_value(rule, value, context)
            return value, {"action": "invalid", "detail": "value outside allowed_values"}
        action = None
        if value != raw:
            action = {"action": "format_normalized", "detail": "configured string normalization"}
        return value, action

    if kind == "number":
        text = raw.strip()
        try:
            value = parse_decimal(text, rule.get("decimal_comma", False), context)
        except CleaningError:
            value_text = invalid_value(rule, text, context)
            return value_text, {"action": "invalid", "detail": "numeric parsing failed; no imputation"}

        unit_detail = None
        unit_column = rule.get("unit_column")
        if unit_column:
            unit_raw = source_row.get(unit_column)
            require(unit_raw is not None, f"{context}: unit column {unit_column!r} is absent")
            unit_key = unit_raw.strip()
            factors = rule.get("unit_factors")
            require(isinstance(factors, dict) and factors,
                    f"{target}: unit_column requires nonempty unit_factors")
            require(unit_key in factors,
                    f"{context}: unrecognized unit {unit_raw!r}; add an explicit conversion or stop")
            factor_text = str(factors[unit_key])
            factor = unit_cache.get(factor_text)
            if factor is None:
                factor = parse_decimal(factor_text, False, f"unit factor {factor_text!r}")
                require(factor.is_finite(), f"unit factor {factor_text!r} is non-finite")
                require(factor > 0, f"unit factor {factor_text!r} must be positive")
                unit_cache[factor_text] = factor
            precision = len(value.as_tuple().digits) + len(factor.as_tuple().digits) + 2
            with localcontext() as context:
                context.prec = max(28, precision)
                value *= factor
            unit_detail = f"unit {unit_raw!r} converted with explicit factor {factor_text}"

        minimum = rule.get("min")
        maximum = rule.get("max")
        lower = unit_cache.get(f"min:{target}") if minimum is not None else None
        upper = unit_cache.get(f"max:{target}") if maximum is not None else None
        if minimum is not None and lower is None:
            lower = parse_decimal(str(minimum), False, f"minimum for {target}")
            unit_cache[f"min:{target}"] = lower
        if maximum is not None and upper is None:
            upper = parse_decimal(str(maximum), False, f"maximum for {target}")
            unit_cache[f"max:{target}"] = upper
        require(lower is None or upper is None or lower <= upper,
                f"{target}: QC minimum must not exceed maximum")
        outside = ((lower is not None and value < lower) or
                   (upper is not None and value > upper))
        if outside:
            policy = rule.get("on_out_of_range", "flag")
            require(policy in {"flag", "blank"}, f"unsupported on_out_of_range {policy}")
            qc_detail = "outside configured QC range"
            if unit_detail:
                qc_detail += f"; {unit_detail}"
            if policy == "blank":
                return "", {"action": "out_of_range", "detail": qc_detail + "; blanked without imputation"}
            return decimal_text(value), {"action": "out_of_range", "detail": qc_detail + "; original magnitude retained and flagged"}

        action = None
        if unit_detail:
            action = {"action": "unit_converted", "detail": unit_detail}
        elif decimal_text(value) != text:
            action = {"action": "format_normalized", "detail": "configured numeric normalization"}
        return decimal_text(value), action

    if kind == "date":
        formats = rule.get("formats")
        require(isinstance(formats, list) and formats, f"{target}: date requires formats")
        parsed = None
        for format_string in formats:
            try:
                parsed = datetime.strptime(raw.strip(), format_string)
                break
            except ValueError:
                pass
        if parsed is None:
            value = invalid_value(rule, raw, context)
            return value, {"action": "invalid", "detail": "date did not match explicit formats; no date guessed"}
        output_format = rule.get("output_format")
        value = parsed.strftime(output_format) if output_format else parsed.isoformat()
        action = None
        if value != raw:
            action = {"action": "format_normalized", "detail": "matched an explicit date format; timezone not invented"}
        return value, action

    raise CleaningError(f"{target}: unsupported kind {kind!r}")


def validate_config(config, fieldnames):
    require(isinstance(config, dict), "rules JSON must be an object")
    require(config.get("version") == 1, "rules version must be 1")
    columns = config.get("columns")
    require(isinstance(columns, list) and columns, "columns must be a nonempty list")
    require(all(isinstance(rule, dict) for rule in columns), "every column rule must be an object")
    sources = [rule.get("source") for rule in columns]
    targets = [rule.get("target") for rule in columns]
    require(all(isinstance(x, str) and x for x in sources), "every column needs a source")
    require(all(isinstance(x, str) and x for x in targets), "every column needs a target")
    require(len(set(sources)) == len(sources), "duplicate source mapping")
    require(len(set(targets)) == len(targets), "duplicate target name")
    missing_columns = [x for x in sources if x not in fieldnames]
    require(not missing_columns, f"source columns absent from CSV: {missing_columns}")
    for rule in columns:
        require(rule.get("kind", "string") in {"string", "number", "date", "passthrough"},
                f"{rule.get('target')}: unsupported kind {rule.get('kind')!r}")
        require(isinstance(rule.get("use_global_missing", True), bool),
                f"{rule.get('target')}: use_global_missing must be boolean")
        require(isinstance(rule.get("missing_tokens", []), list),
                f"{rule.get('target')}: missing_tokens must be a list")
        unit_column = rule.get("unit_column")
        if unit_column:
            require(unit_column in fieldnames, f"unit column absent: {unit_column}")
    duplicates = config.get("duplicates", {"keys": [], "strategy": "error"})
    require(isinstance(duplicates, dict), "duplicates must be an object")
    keys = duplicates.get("keys", [])
    require(isinstance(keys, list), "duplicates.keys must be a list")
    require(all(key in targets for key in keys), "duplicate keys must be target columns")
    strategy = duplicates.get("strategy", "error")
    require(strategy in {"error", "keep_first", "keep_last", "most_complete"},
            f"unsupported duplicate strategy {strategy}")
    if strategy != "error":
        require(bool(duplicates.get("reason")),
                "non-error duplicate resolution requires an explicit reason")
    return columns, duplicates


def resolve_duplicates(rows, actions, config, targets):
    keys = config.get("keys", [])
    strategy = config.get("strategy", "error")
    if not keys:
        return rows, []
    groups = {}
    for position, row in enumerate(rows):
        key = tuple(row[key] for key in keys)
        if keys and any(value == "" for value in key):
            actions.append({"row_number": row["_row_number"], "source_column": ",".join(keys),
                            "target_column": ",".join(keys), "action": "missing_key",
                            "raw_value": json.dumps(key, ensure_ascii=False), "new_value": "",
                            "detail": "blank key; rows are not deduplicated together"})
            continue
        groups.setdefault(key, []).append(position)
    duplicate_groups = []
    drop = set()
    for key, positions in groups.items():
        if len(positions) < 2:
            continue
        record = {"key": list(key), "input_rows": [rows[p]["_row_number"] for p in positions]}
        if strategy == "error":
            raise CleaningError(f"duplicate key {key!r} at rows {record['input_rows']}; no row was selected")
        if strategy == "keep_first":
            selected = positions[0]
        elif strategy == "keep_last":
            selected = positions[-1]
        else:
            completeness = [sum(rows[p][target] != "" for target in targets) for p in positions]
            best = max(completeness)
            winners = [p for p, count in zip(positions, completeness) if count == best]
            if len(winners) != 1:
                raise CleaningError(f"duplicate key {key!r} has tied completeness; manual selection required")
            selected = winners[0]
        record["kept_row"] = rows[selected]["_row_number"]
        record["dropped_rows"] = [rows[p]["_row_number"] for p in positions if p != selected]
        record["reason"] = config.get("reason")
        duplicate_groups.append(record)
        for p in positions:
            kept = p == selected
            actions.append({"row_number": rows[p]["_row_number"], "source_column": ",".join(keys),
                            "target_column": ",".join(keys),
                            "action": "duplicate_kept" if kept else "duplicate_removed",
                            "raw_value": json.dumps(key, ensure_ascii=False),
                            "new_value": "kept" if kept else "removed",
                            "detail": config.get("reason")})
            if not kept:
                drop.add(p)
    final_rows = [row for p, row in enumerate(rows) if p not in drop]
    return final_rows, duplicate_groups


def run(input_path, config_path, output_dir):
    input_bytes = input_path.read_bytes()
    config_bytes = config_path.read_bytes()
    try:
        config = json.loads(config_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CleaningError(f"invalid UTF-8 rules JSON: {exc}") from exc
    require(isinstance(config, dict), "rules JSON must be an object")
    csv_config = config.get("csv", {})
    require(isinstance(csv_config, dict), "csv must be an object")
    encoding = csv_config.get("encoding", "utf-8-sig")
    delimiter = csv_config.get("delimiter", ",")
    require(isinstance(delimiter, str) and len(delimiter) == 1, "delimiter must be one character")
    try:
        text = input_bytes.decode(encoding)
    except (UnicodeDecodeError, LookupError) as exc:
        raise CleaningError(f"input is not valid {encoding}: {exc}; inspect and set csv.encoding explicitly") from exc
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    fieldnames = reader.fieldnames
    require(fieldnames, "CSV has no header")
    require(len(fieldnames) == len(set(fieldnames)), "CSV has duplicate headers")
    require("" not in fieldnames, "CSV has an empty header")
    columns, duplicate_config = validate_config(config, fieldnames)
    mapped_sources = {rule["source"] for rule in columns}
    mapped_sources |= {rule["unit_column"] for rule in columns if rule.get("unit_column")}
    unmapped = [name for name in fieldnames if name not in mapped_sources]
    require(isinstance(config.get("allow_unmapped_source_columns", False), bool),
            "allow_unmapped_source_columns must be boolean")
    require(config.get("allow_unmapped_source_columns", False) or not unmapped,
            f"unmapped source columns would be dropped: {unmapped}; map them or explicitly allow the drop")

    global_missing = config.get("missing_tokens", [""])
    require(isinstance(global_missing, list), "missing_tokens must be a list")
    actions = []
    rows = []
    missing_input = Counter()
    unit_cache = {}
    targets = [rule["target"] for rule in columns]
    try:
        for row_number, source_row in enumerate(reader, start=1):
            require(None not in source_row, f"row {row_number}: more cells than headers")
            require(all(value is not None for value in source_row.values()),
                    f"row {row_number}: fewer cells than headers")
            output_row = {"_row_number": row_number}
            for rule in columns:
                raw = source_row[rule["source"]]
                value, action = convert_cell(raw, rule, source_row, row_number,
                                             global_missing, unit_cache)
                output_row[rule["target"]] = value
                if action:
                    if action["action"] == "missing":
                        missing_input[rule["target"]] += 1
                    actions.append({"row_number": row_number, "source_column": rule["source"],
                                    "target_column": rule["target"], "action": action["action"],
                                    "raw_value": raw, "new_value": value, "detail": action["detail"]})
            rows.append(output_row)
    except csv.Error as exc:
        raise CleaningError(f"malformed CSV: {exc}") from exc

    final_rows, duplicate_groups = resolve_duplicates(rows, actions, duplicate_config, targets)
    missing_output = {target: sum(row[target] == "" for row in final_rows) for target in targets}
    review_actions = {"invalid", "out_of_range", "missing_key"}
    status = "needs_review" if any(a["action"] in review_actions for a in actions) else "completed"
    if not final_rows:
        status = "no_rows"
    require(not output_dir.exists(), f"output directory already exists: {output_dir}")
    output_dir.mkdir(parents=True)
    snapshot_path = output_dir / "input-snapshot.csv"
    rules_snapshot_path = output_dir / "cleaning-rules.json"
    cleaned_path = output_dir / "cleaned.csv"
    actions_path = output_dir / "cleaning-actions.csv"
    report_path = output_dir / "quality-report.json"
    markdown_path = output_dir / "quality-report.md"
    shutil.copyfile(input_path, snapshot_path)
    shutil.copyfile(config_path, rules_snapshot_path)
    with cleaned_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=targets, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(final_rows)
    action_fields = ["row_number", "source_column", "target_column", "action", "raw_value", "new_value", "detail"]
    with actions_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=action_fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(actions)
    action_counts = Counter(a["action"] for a in actions)
    column_actions = {target: Counter() for target in targets}
    for action in actions:
        if action["target_column"] in column_actions:
            column_actions[action["target_column"]][action["action"]] += 1
    report = {
        "schema_version": "scientific-table-cleaning/v2",
        "status": status,
        "input": {"file_name": input_path.name, "sha256": sha256_bytes(input_bytes),
                  "encoding": encoding, "delimiter": delimiter},
        "rules": {"file_name": config_path.name, "sha256": sha256_bytes(config_bytes)},
        "runtime": {"python_version": platform.python_version(), "platform": platform.platform(),
                    "invocation": {"input": input_path.name, "rules": config_path.name,
                                   "output_dir": output_dir.name}},
        "rows_input": len(rows), "rows_output": len(final_rows),
        "rows_removed_as_duplicates": len(rows) - len(final_rows),
        "actions_by_type": dict(sorted(action_counts.items())),
        "columns": {target: {"missing_input": missing_input[target],
                             "missing_output": missing_output[target],
                             "missing_rate_input": missing_rate(missing_input[target], len(rows)),
                             "missing_rate_output": missing_rate(missing_output[target], len(final_rows)),
                             "actions_by_type": dict(sorted(column_actions[target].items()))}
                    for target in targets},
        "duplicate_groups": duplicate_groups,
        "unmapped_source_columns_dropped": unmapped,
        "imputation_performed": False,
        "notes": ["Missing and invalid values are not imputed.",
                  "Out-of-range values are flagged or blanked only as configured; never capped.",
                  "Duplicate resolution follows the explicit workorder and preserves row-level evidence."],
        "artifacts": {}
    }
    for key, path in [("input_snapshot", snapshot_path), ("rules_snapshot", rules_snapshot_path),
                      ("cleaned_table", cleaned_path), ("cell_actions", actions_path)]:
        report["artifacts"][key] = {"path": path.name, "sha256": sha256_file(path)}
    report["script"] = {"file_name": Path(__file__).name, "sha256": sha256_file(Path(__file__))}
    markdown_path.write_text(markdown_report(report), encoding="utf-8")
    report["artifacts"]["quality_report_markdown"] = {"path": markdown_path.name,
                                                      "sha256": sha256_file(markdown_path)}
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"status": status, "rows_input": len(rows), "rows_output": len(final_rows),
            "actions": len(actions), "output_dir": str(output_dir),
            "report": str(report_path), "cleaned_sha256": report["artifacts"]["cleaned_table"]["sha256"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_csv", type=Path)
    parser.add_argument("rules_json", type=Path)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    try:
        require(args.input_csv.is_file(), f"input is not a readable file: {args.input_csv}")
        require(args.rules_json.is_file(), f"rules are not a readable file: {args.rules_json}")
        result = run(args.input_csv.resolve(), args.rules_json.resolve(), args.output_dir.resolve())
    except (CleaningError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
