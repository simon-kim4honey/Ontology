"""승인된 컬럼 매핑 검사와 적용. 변환은 허용 목록(identity|trim|parse_iso_datetime|enum_lookup)만 쓴다."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from datetime import date, datetime, timezone

from foundry.domain.model import Issue
from foundry.domain.packages import CorePackage
from foundry.domain.schemas import schema_errors
from foundry.ingest.csv_input import ParsedTable
from foundry.mapping.extension import extension_property


@dataclass
class MappedRecord:
    record_index: int
    values: dict[str, str | None]  # 논리 필드 → 변환 후 값(빈 값은 None)
    ext_values: dict[str, str | None] = field(default_factory=dict)  # 확장 속성 → 변환 후 값


def is_extension_column(col: dict) -> bool:
    return "extension_property" in col["target"]


def check_mapping(mapping: dict, core: CorePackage, extension: dict | None = None) -> list[Issue]:
    def issue(code: str, msg: str, **kw) -> Issue:
        return Issue("approval", code, msg, **kw)

    errs = schema_errors(mapping, "mapping.schema.json")
    if errs:
        return [issue("MAPPING_SCHEMA", e) for e in errs]
    issues: list[Issue] = []
    if mapping["approval"]["state"] != "approved":
        issues.append(issue("MAPPING_NOT_APPROVED", f"매핑 상태 {mapping['approval']['state']}"))
    want = mapping["package_versions"].get(core.package_id)
    if want != core.version:
        issues.append(issue("PACKAGE_VERSION_MISMATCH", f"매핑 기준 {want} != 코어 {core.version}"))
    targets: set[tuple[str, str]] = set()
    ext_targets: set[tuple[str, str]] = set()
    for col in mapping["columns"]:
        if is_extension_column(col):
            issues += _check_extension_column(col, mapping, core, extension, ext_targets)
            continue
        t, f = col["target"]["table"], col["target"]["field"]
        table = core.table(t)
        field = next((x for x in table["fields"] if x["name"] == f), None) if table else None
        if field is None:
            issues.append(issue("UNDEFINED_TARGET", f"계약에 없는 대상 {t}.{f}", table=t, column=f))
            continue
        if (t, f) in targets:
            issues.append(issue("DUPLICATE_TARGET", f"대상 중복 {t}.{f}", table=t, column=f))
        targets.add((t, f))
        is_dt = field["type"] == "datetime_offset"
        if is_dt != (col["transform"] == "parse_iso_datetime"):
            issues.append(issue("TRANSFORM_TYPE_MISMATCH", f"{t}.{f}: {col['transform']}", table=t, column=f))
        if col["transform"] == "enum_lookup" and col["enum_table"] not in mapping["enum_tables"]:
            issues.append(issue("UNDEFINED_ENUM_TABLE", col["enum_table"], table=t, column=f))
    qualifiers: dict[tuple[str, str], str] = {}  # (표, 필드) → 구분자
    for col in mapping["columns"]:
        if "qualifier" not in col:
            continue
        t, f = col["target"]["table"], col["target"].get("field")
        table = core.table(t)
        field = next((x for x in table["fields"] if x["name"] == f), None) if table and f else None
        if field is None or field["type"] not in ("code", "text") or col["transform"] not in ("identity", "trim"):
            issues.append(issue("QUALIFIER_NOT_ALLOWED", f"{t}.{f}: 키 한정자는 코드·문자 필드의 그대로/공백 제거 변환에만",
                                table=t, column=f or col["input"]["header"]))
            continue
        qualifiers[(t, f)] = col["qualifier"]["separator"]
    for t, f in sorted({(c["target"]["table"], c["target"]["field"]) for c in mapping["columns"]
                        if not is_extension_column(c)}):
        for fk in core.table(t)["foreign_keys"] if core.table(t) else []:  # 참조하는 쪽과 받는 쪽의 키 한정자가 같아야
            for cf, rf in zip(fk["fields"], fk["ref_fields"]):
                if cf == f and qualifiers.get((t, cf)) != qualifiers.get((fk["ref_table"], rf)) \
                        and any(c["target"]["table"] == fk["ref_table"] for c in mapping["columns"]):
                    issues.append(issue("QUALIFIER_FK_MISMATCH",
                                        f"{t}.{cf} → {fk['ref_table']}.{rf}: 키 한정자가 한쪽에만 있거나 구분자가 달라요",
                                        table=t, column=cf))
    mapped_headers = {(c["target"]["table"], c["input"]["header"]) for c in mapping["columns"]} | qualifier_headers(mapping)
    seen_excluded: set[tuple[str, str]] = set()
    for ex in mapping.get("excluded_columns", []):  # M1: 제외 열은 사유와 함께, 매핑한 열과 겹치면 안 됨
        key = (ex["table"], ex["header"])
        if core.table(ex["table"]) is None:
            issues.append(issue("UNDEFINED_TARGET", f"제외 열의 표가 계약에 없음 {ex['table']}", table=ex["table"]))
        if key in mapped_headers:
            issues.append(issue("EXCLUDED_COLUMN_MAPPED", f"매핑한 열을 제외 목록에도 넣음 {ex['table']}.{ex['header']}",
                                table=ex["table"], column=ex["header"]))
        if key in seen_excluded:
            issues.append(issue("DUPLICATE_EXCLUDED_COLUMN", f"제외 열 중복 {ex['table']}.{ex['header']}",
                                table=ex["table"], column=ex["header"]))
        seen_excluded.add(key)
    for t in sorted({t for t, _ in targets}):
        for f in core.table(t)["fields"]:
            if f["required"] and (t, f["name"]) not in targets:
                issues.append(issue("MISSING_REQUIRED_MAPPING", f"{t}.{f['name']} 매핑 없음", table=t, column=f["name"]))
    return issues


def _check_extension_column(col: dict, mapping: dict, core: CorePackage, extension: dict | None,
                            seen: set[tuple[str, str]]) -> list[Issue]:
    """확장 속성 값 매핑: 승인된 확장 데이터 속성이며 해당 표의 클래스에 적용되어야 한다."""
    t, name = col["target"]["table"], col["target"]["extension_property"]
    out: list[Issue] = []
    p = extension_property(extension, name)
    binding = core.binding(t)
    if p is None or binding is None:
        return [Issue("approval", "UNDEFINED_TARGET", f"승인된 확장에 없는 대상 {t}.{name}", table=t, column=name)]
    if "datatype" not in p:
        return [Issue("approval", "EXTENSION_OBJECT_VALUE_UNSUPPORTED",
                      f"{name}: 객체 확장 속성 값 매핑은 T2 범위 밖", table=t, column=name)]
    if binding["class"] not in p["domain"]:
        out.append(Issue("approval", "EXTENSION_DOMAIN_MISMATCH", f"{name} 적용 클래스에 {binding['class']} 없음",
                         table=t, column=name))
    if (t, name) in seen:
        out.append(Issue("approval", "DUPLICATE_TARGET", f"대상 중복 {t}.{name}", table=t, column=name))
    seen.add((t, name))
    if (p["datatype"] == "xsd:dateTime") != (col["transform"] == "parse_iso_datetime"):
        out.append(Issue("approval", "TRANSFORM_TYPE_MISMATCH", f"{t}.{name}: {col['transform']}", table=t, column=name))
    if col["transform"] == "enum_lookup" and col["enum_table"] not in mapping["enum_tables"]:
        out.append(Issue("approval", "UNDEFINED_ENUM_TABLE", col["enum_table"], table=t, column=name))
    return out


_INT = re.compile(r"-?[0-9]+")
_DEC = re.compile(r"-?[0-9]+(\.[0-9]+)?")


def _format_problem(ftype: str, value: str) -> str | None:
    """D3: 숫자·날짜 열 형식 검사(입력 층). 고치지 않고 막는다."""
    if ftype == "integer" and not _INT.fullmatch(value):
        return "INVALID_NUMBER"
    if ftype == "decimal" and not _DEC.fullmatch(value):
        return "INVALID_NUMBER"
    if ftype == "date":
        try:
            date.fromisoformat(value)
        except ValueError:
            return "INVALID_DATE"
        if len(value) != 10:
            return "INVALID_DATE"
    return None


def normalize_datetime(raw: str) -> str | None:
    """오프셋이 있는 ISO 시각만 받아 UTC 'Z' 표기로 정규화. 시간대를 추측하지 않는다."""
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None or "T" not in raw:
        return None
    dt = dt.astimezone(timezone.utc)
    frac = f".{dt.microsecond:06d}" if dt.microsecond else ""
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + frac + "Z"


def source_columns(mapping: dict, table: str) -> dict[str, list[str]]:
    """필드 → 값을 만든 원천 열(L1 키 한정자가 있으면 한정자 열 + 본 열). 근거 위치에 쓴다."""
    return {c["target"]["field"]: ([c["qualifier"]["header"]] if "qualifier" in c else []) + [c["input"]["header"]]
            for c in mapping["columns"] if c["target"]["table"] == table and not is_extension_column(c)}


def qualifier_headers(mapping: dict) -> set[tuple[str, str]]:
    return {(c["target"]["table"], c["qualifier"]["header"]) for c in mapping["columns"] if "qualifier" in c}


def source_headers(mapping: dict, table: str) -> dict[str, str]:
    return {c["target"]["field"]: c["input"]["header"] for c in mapping["columns"]
            if c["target"]["table"] == table and not is_extension_column(c)}


def extension_headers(mapping: dict, table: str) -> dict[str, str]:
    return {c["target"]["extension_property"]: c["input"]["header"] for c in mapping["columns"]
            if c["target"]["table"] == table and is_extension_column(c)}


def apply_mapping(parsed: ParsedTable, mapping: dict, core: CorePackage,
                  extension: dict | None = None) -> tuple[list[MappedRecord], list[Issue]]:
    contract = core.table(parsed.logical_table)
    all_cols = [c for c in mapping["columns"] if c["target"]["table"] == parsed.logical_table]
    cols = [c for c in all_cols if not is_extension_column(c)]
    ext_cols = [c for c in all_cols if is_extension_column(c)]
    issues: list[Issue] = []

    def issue(code: str, msg: str, **kw) -> Issue:
        return Issue("input", code, msg, table=parsed.logical_table, asset_id=parsed.asset_id, **kw)

    for c in all_cols:
        for h in [c["input"]["header"]] + ([c["qualifier"]["header"]] if "qualifier" in c else []):
            if h not in parsed.headers:
                issues.append(issue("MISSING_SOURCE_COLUMN", f"원천 헤더 없음 {h!r}", column=h))
    if issues:
        return [], issues
    fields = {f["name"]: f for f in contract["fields"]}
    pk = set(contract["primary_key"])
    out: list[MappedRecord] = []
    for i, rec in enumerate(parsed.records, start=1):
        values: dict[str, str | None] = {}
        ok = True
        for c in cols:
            fname, header = c["target"]["field"], c["input"]["header"]
            raw = rec[header]
            fdef = fields[fname]
            value: str | None = raw
            if c["transform"] == "trim":
                value = raw.strip()
            elif c["transform"] == "enum_lookup":
                value = mapping["enum_tables"][c["enum_table"]].get(raw)
                if value is None and raw != "":
                    issues.append(issue("ENUM_LOOKUP_MISS", f"{raw!r}", record_index=i, column=header))
                    ok = False
                    continue
            if value == "":
                value = None
            if value is not None and "qualifier" in c:  # L1: 한정자 열 값을 앞에 붙인다(예: 3/LOT-101)
                qh, sep = c["qualifier"]["header"], c["qualifier"]["separator"]
                q = rec[qh].strip()
                if not q:
                    code = "PK_MISSING" if fname in pk else "MISSING_VALUE"
                    issues.append(issue(code, f"{fname} 키 한정자 빈 값", record_index=i, column=qh))
                    ok = False
                    continue
                if sep in q:  # 구분자가 값 안에 있으면 키가 모호해진다
                    issues.append(issue("QUALIFIER_AMBIGUOUS", f"{q!r}에 구분자 {sep!r}가 있어요", record_index=i, column=qh))
                    ok = False
                    continue
                value = f"{q}{sep}{value}"
            if value is None:
                if fdef["required"]:
                    code = "PK_MISSING" if fname in pk else "MISSING_VALUE"
                    issues.append(issue(code, f"{fname} 빈 값", record_index=i, column=header))
                    ok = False
                values[fname] = None
                continue
            if c["transform"] == "parse_iso_datetime":
                norm = normalize_datetime(value)
                if norm is None:
                    issues.append(issue("INVALID_DATETIME", f"오프셋 포함 ISO 시각 아님 {value!r}",
                                        record_index=i, column=header))
                    ok = False
                    continue
                value = norm
            problem = _format_problem(fdef["type"], value)
            if problem:
                issues.append(issue(problem, f"{fdef['type']} 형식 아님 {value!r}", record_index=i, column=header))
                ok = False
                continue
            if fdef["type"] == "enum" and value not in fdef["enum_values"]:
                issues.append(issue("INVALID_ENUM", f"{value!r} not in {fdef['enum_values']}",
                                    record_index=i, column=header))
                ok = False
                continue
            values[fname] = value
        ext_values: dict[str, str | None] = {}
        for c in ext_cols:  # 확장 값은 선택적: 빈 값은 생략, 형식 오류는 차단
            name, header = c["target"]["extension_property"], c["input"]["header"]
            raw = rec[header]
            value = raw.strip() if c["transform"] == "trim" else raw
            if c["transform"] == "enum_lookup":
                value = mapping["enum_tables"][c["enum_table"]].get(raw)
                if value is None and raw != "":
                    issues.append(issue("ENUM_LOOKUP_MISS", f"{raw!r}", record_index=i, column=header))
                    ok = False
                    continue
            if value in ("", None):
                ext_values[name] = None
                continue
            dtype = extension_property(extension, name)["datatype"]
            if c["transform"] == "parse_iso_datetime":
                value = normalize_datetime(value)
                if value is None:
                    issues.append(issue("INVALID_DATETIME", f"오프셋 포함 ISO 시각 아님 {raw!r}",
                                        record_index=i, column=header))
                    ok = False
                    continue
            elif dtype == "xsd:boolean" and value not in ("true", "false"):
                issues.append(issue("INVALID_BOOLEAN", f"{value!r}", record_index=i, column=header))
                ok = False
                continue
            ext_values[name] = value
        if ok:
            out.append(MappedRecord(i, values, ext_values))
    return out, issues
