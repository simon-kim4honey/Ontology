"""결정론적 컴파일러.

순서: (1) 승인 스냅샷 로드 (2) 마스터·키공간 등록 (3) PK 중복·FK·타입 검사
(4) 선언/셰이프/사실 분리 생성 (5) 사실별 근거 기록 (6) 리포트용 결과 반환.
차단 오류가 있으면 그래프를 만들지 않는다.
"""
from __future__ import annotations

import hashlib
from decimal import Decimal
from dataclasses import dataclass, field

from rdflib import RDF, XSD, Graph, Literal, URIRef

from foundry.compiler.emit import bind_vocab, build_ontology, build_shapes, ext_vocab, vocab
from foundry.compiler.iri import entity_iri
from foundry.domain.model import ALLOWED_ORIGIN, Issue, Project, SourceInput
from foundry.domain.packages import CorePackage
from foundry.ingest.csv_input import ParsedTable, parse_csv
from foundry.mapping.apply import (MappedRecord, apply_mapping, check_mapping, extension_headers, source_columns,
                                   source_headers)
from foundry.mapping.extension import check_extension, extension_property, is_empty


@dataclass
class CompileOutput:
    project: Project
    mapping: dict
    assets: list[ParsedTable]
    issues: list[Issue]
    ontology: Graph | None = None
    shapes: Graph | None = None
    facts: Graph | None = None
    evidence: list[dict] = field(default_factory=list)
    coverage_report: dict = field(default_factory=lambda: {"omitted_values": []})
    extension: dict | None = None

    @property
    def blocked(self) -> bool:
        return bool(self.issues)


def compile_snapshot(project: Project, sources: list[SourceInput], mapping: dict, core: CorePackage,
                     data_base: str, extension: dict | None = None,
                     approval_issues: list[Issue] | tuple = ()) -> CompileOutput:
    """extension: 승인된 후보로 조립한 확장 어휘(foundry.mapping.extension.assemble).
    approval_issues: 호출자가 확인한 후보 승인 문제(미승인·무근거 등). 있으면 그래프를 만들지 않는다."""
    issues: list[Issue] = []
    extension = None if is_empty(extension) else extension
    # (1) 승인 상태와 프로젝트 유형
    approval_issues = list(approval_issues) + check_extension(core, extension) + check_mapping(mapping, core, extension)
    issues += approval_issues
    expected_origin = ALLOWED_ORIGIN[project.mode]
    assets: list[ParsedTable] = []
    limits = core.constraints["limits"]
    seen: set[tuple[str, str]] = set()
    for src in sources:
        if core.table(src.logical_table) is None:
            issues.append(Issue("input", "UNKNOWN_TABLE", f"논리 입력 아님 {src.logical_table}", table=src.logical_table))
            continue
        if src.origin != expected_origin:
            issues.append(Issue("input", "MODE_ORIGIN_MISMATCH",
                                f"{project.mode} 프로젝트에는 {expected_origin} 입력만 허용 (받은 값 {src.origin})",
                                table=src.logical_table))
        if (src.logical_table, src.key_namespace) in seen:
            issues.append(Issue("input", "DUPLICATE_TABLE", f"{src.logical_table}@{src.key_namespace} 중복",
                                table=src.logical_table))
        seen.add((src.logical_table, src.key_namespace))
        parsed, errs = parse_csv(src, limits["max_file_bytes"])
        issues += errs
        if parsed:
            assets.append(parsed)
    for t in core.constraints["tables"]:
        if t.get("optional"):  # 선택 표: 없으면 그 표에 의존하는 질문만 보류된다
            continue
        if not any(a.logical_table == t["name"] for a in assets):
            issues.append(Issue("input", "MISSING_TABLE", f"{t['name']} 입력 없음", table=t["name"]))
    total = sum(len(a.records) for a in assets)
    if total > limits["max_rows_per_run"]:
        issues.append(Issue("input", "ROW_LIMIT", f"{total} rows > {limits['max_rows_per_run']}"))
    out = CompileOutput(project, mapping, assets, issues, extension=extension)
    if approval_issues:
        return _finish(out)

    mapped_tables = {c["target"]["table"] for c in mapping["columns"]}
    for a in assets:  # 매핑 열이 하나도 없는 표는 사실로 옮길 수 없다(승인된 매핑 필요)
        if a.logical_table not in mapped_tables:
            issues.append(Issue("approval", "UNMAPPED_TABLE", f"{a.logical_table}: 승인된 매핑 열 없음",
                                table=a.logical_table, asset_id=a.asset_id))
    if any(i.code == "UNMAPPED_TABLE" for i in issues):
        return _finish(out)

    # (2)(3) 매핑 적용, 키 등록, PK·FK 검사
    mapped: dict[str, list[MappedRecord]] = {}
    keys: dict[tuple[str, str], dict[tuple, int]] = {}
    rows: dict[tuple[str, str], dict[tuple, dict]] = {}
    for a in assets:
        recs, errs = apply_mapping(a, mapping, core, extension)
        issues += errs
        mapped[a.asset_id] = recs
        pk = core.table(a.logical_table)["primary_key"]
        reg = keys.setdefault((a.key_namespace, a.logical_table), {})
        for r in recs:
            k = tuple(r.values[f] for f in pk)
            if k in reg:
                issues.append(Issue("input", "PK_DUPLICATE", f"{dict(zip(pk, k))} 중복 (첫 레코드 {reg[k]})",
                                    table=a.logical_table, asset_id=a.asset_id, record_index=r.record_index))
            else:
                reg[k] = r.record_index
                rows.setdefault((a.key_namespace, a.logical_table), {})[k] = r.values
    for a in assets:
        headers = source_headers(mapping, a.logical_table)
        for fk in core.table(a.logical_table)["foreign_keys"]:
            targets = keys.get((a.key_namespace, fk["ref_table"]), {})
            for r in mapped[a.asset_id]:
                k = tuple(r.values[f] for f in fk["fields"])
                if None not in k and k not in targets:
                    issues.append(Issue("input", "ORPHAN_FK",
                                        f"{fk['ref_table']}{dict(zip(fk['ref_fields'], k))} 없음",
                                        table=a.logical_table, asset_id=a.asset_id, record_index=r.record_index,
                                        column=",".join(headers[f] for f in fk["fields"])))
    if issues:
        return _finish(out)
    issues += _consistency_issues(assets, mapped, mapping, core, rows)
    if issues:
        return _finish(out)

    # (4)(5) 선언·셰이프·사실과 근거
    out.ontology = build_ontology(core, extension)
    out.shapes = build_shapes(core, extension)
    out.facts, out.evidence, out.coverage_report = _build_facts(project, assets, mapped, mapping, core, data_base,
                                                                extension)
    return _finish(out)


def _consistency_issues(assets, mapped, mapping, core, rows) -> list[Issue]:
    """v0.3 표 사이 일관성(입력 층). PK·FK 검사를 통과한 뒤에만 본다.
    same_as_ref: 예) 일련번호 단위의 품목 = 그 단위가 나온 로트의 품목.
    acyclic: 예) 장착 연결이 자기 자신에 장착하거나 A→B→A처럼 순환하면 안 된다."""
    issues: list[Issue] = []
    for a in assets:
        headers = source_headers(mapping, a.logical_table)
        for rule in core.table(a.logical_table).get("consistency", []):
            if rule["kind"] == "same_as_ref":
                ref_pk = core.table(rule["ref_table"])["primary_key"]
                ref_rows = rows.get((a.key_namespace, rule["ref_table"]), {})
                for r in mapped[a.asset_id]:
                    ref = ref_rows.get(tuple(r.values[f] for f in rule["via_fields"]))
                    if ref is not None and len(ref_pk) == len(rule["via_fields"]) and \
                            ref.get(rule["ref_field"]) != r.values[rule["field"]]:
                        issues.append(Issue("input", "REF_VALUE_MISMATCH",
                                            f"{rule['field']}={r.values[rule['field']]!r}, {rule['ref_table']}의 "
                                            f"{rule['ref_field']}={ref.get(rule['ref_field'])!r}와 다름",
                                            table=a.logical_table, asset_id=a.asset_id,
                                            record_index=r.record_index, column=headers[rule["field"]]))
            elif rule["kind"] == "acyclic":
                edges = {}
                for r in mapped[a.asset_id]:
                    edges[tuple(r.values[f] for f in rule["from_fields"])] = (
                        tuple(r.values[f] for f in rule["to_fields"]), r.record_index)
                for start, (_, idx) in sorted(edges.items(), key=lambda kv: kv[1][1]):
                    seen, node = {start}, start
                    while node in edges:
                        node = edges[node][0]
                        if node in seen:
                            issues.append(Issue("input", "LINK_CYCLE",
                                                f"{dict(zip(rule['from_fields'], start))}에서 시작한 연결이 순환(자기 자신 포함)",
                                                table=a.logical_table, asset_id=a.asset_id, record_index=idx,
                                                column=",".join(headers[f] for f in rule["from_fields"])))
                            break
                        seen.add(node)
    return issues


def _finish(out: CompileOutput) -> CompileOutput:
    out.issues = sorted(set(out.issues), key=Issue.sort_key)
    return out


def canonical_decimal(value: str) -> str:
    """XSD decimal 표준 표기: 소수점 아래 최소 한 자리, 뒤쪽 0 제거(예: 159000 → 159000.0, 1.50 → 1.5, -0 → 0.0)."""
    d = Decimal(value)
    text = format(d, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("-0", ""):
        text = "0"
    return text + ".0" if "." not in text else text


def _literal(value: str, datatype: str) -> Literal:
    if datatype == "xsd:dateTime":
        return Literal(value, datatype=XSD.dateTime)
    if datatype == "xsd:boolean":
        if value not in ("true", "false"):
            raise ValueError(f"boolean 값 아님 {value!r}")
        return Literal(value == "true")
    if datatype == "xsd:decimal":  # 표준 표기로 고정해야 TTL 저장·재읽기 후에도 그래프 해시가 같다
        return Literal(canonical_decimal(value), datatype=XSD.decimal)
    if datatype in ("xsd:integer", "xsd:date"):  # 형식은 입력 층에서 이미 검사함
        return Literal(value, datatype=XSD[datatype.split(":")[1]])
    return Literal(value)


def evidence_id(s: URIRef, p: URIRef, o, asset_sha: str, record_index: int) -> str:
    raw = f"{s.n3()} {p.n3()} {o.n3()}|{asset_sha}|{record_index}"
    return "ev-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _build_facts(project: Project, assets: list[ParsedTable], mapped: dict[str, list[MappedRecord]],
                 mapping: dict, core: CorePackage, data_base: str,
                 extension: dict | None = None) -> tuple[Graph, list[dict], dict]:
    ns = vocab(core)
    g = Graph()
    bind_vocab(g, core)
    ens = ext_vocab(extension) if extension else None
    if ens is not None:
        g.bind(extension["prefix"], ens)
    evidence: list[dict] = []
    omitted: list[dict] = []
    mapping_ref = {"id": mapping["mapping_id"], "version": mapping["version"]}

    links = {link["table"]: link for link in core.bindings.get("links", [])}
    for a in sorted(assets, key=lambda x: (x.logical_table, x.key_namespace, x.asset_id)):
        b = core.binding(a.logical_table)
        if b is None:
            if a.logical_table in links:
                _link_facts(g, ns, evidence, project, a, mapped[a.asset_id], links[a.logical_table], mapping_ref,
                            source_columns(mapping, a.logical_table), data_base)
            continue
        cols = source_columns(mapping, a.logical_table)
        ext_headers = extension_headers(mapping, a.logical_table)

        def iri(table: str, key: list[str]) -> URIRef:
            return entity_iri(data_base, project.mode, project.project_id, a.key_namespace, table, key)

        subject_table = b.get("describes", a.logical_table)  # 업종 속성 표는 대상 개체에 속성만 더한다
        for r in mapped[a.asset_id]:
            subj = iri(subject_table, [r.values[k] for k in b["iri_key"]])

            def add(p: URIRef, o, fields: list[str], columns: list[str] | None = None) -> None:
                g.add((subj, p, o))
                evidence.append({
                    "id": evidence_id(subj, p, o, a.sha256, r.record_index),
                    "subject": str(subj), "predicate": str(p), "object": o.n3(),
                    "asset_id": a.asset_id, "content_sha256": a.sha256, "logical_table": a.logical_table,
                    "locator": {"record_index": r.record_index,
                                "columns": columns if columns is not None
                                else list(dict.fromkeys(h for f in fields for h in cols[f]))},
                    "basis": "source_observed", "mapping": mapping_ref,
                })

            if "describes" not in b:
                add(RDF.type, ns[b["class"]], b["iri_key"])
            for d in b["datatype_fields"]:
                value = r.values.get(d["field"])
                if value is None:
                    continue
                pdef = core.property_def(d["property"])
                if value in pdef.get("omit_values", []):
                    omitted.append({"subject": str(subj), "property": d["property"], "value": value,
                                    "asset_id": a.asset_id, "record_index": r.record_index,
                                    "column": cols[d["field"]][-1]})
                    continue
                add(ns[d["property"]], _literal(value, pdef["datatype"]), [d["field"]])
            for o in b["object_fields"]:
                if any(r.values.get(f) is None for f in o["fields"]):  # 선택 관계: 값이 없으면 사실 없음
                    continue
                obj = iri(o["ref_table"], [r.values[f] for f in o["fields"]])
                add(ns[o["property"]], obj, o["fields"])
            for name, value in sorted(r.ext_values.items()):  # 승인된 확장 값 매핑과 원천 열에서만
                if value is None:
                    continue
                pdef = extension_property(extension, name)
                add(ens[name], _literal(value, pdef["datatype"]), [], [ext_headers[name]])
    evidence.sort(key=lambda e: (e["subject"], e["predicate"], e["object"], e["id"]))
    omitted.sort(key=lambda x: (x["subject"], x["property"]))
    return g, evidence, {"omitted_values": omitted}


def _link_facts(g: Graph, ns, evidence: list[dict], project: Project, a: ParsedTable, records: list[MappedRecord],
                link: dict, mapping_ref: dict, cols: dict[str, list[str]], data_base: str) -> None:
    """연결 표: 클래스를 만들지 않고 (주어 표의 개체) —속성→ (목적 표의 개체) 관계 하나만 만든다.
    두 끝점은 같은 키 공간의 기존 개체이며(FK 검사 통과), 근거는 연결 표의 레코드다."""
    p = ns[link["property"]]
    for r in records:
        s = entity_iri(data_base, project.mode, project.project_id, a.key_namespace, link["subject_table"],
                       [r.values[f] for f in link["subject_fields"]])
        o = entity_iri(data_base, project.mode, project.project_id, a.key_namespace, link["object_table"],
                       [r.values[f] for f in link["object_fields"]])
        g.add((s, p, o))
        evidence.append({
            "id": evidence_id(s, p, o, a.sha256, r.record_index),
            "subject": str(s), "predicate": str(p), "object": o.n3(),
            "asset_id": a.asset_id, "content_sha256": a.sha256, "logical_table": a.logical_table,
            "locator": {"record_index": r.record_index,
                        "columns": list(dict.fromkeys(h for f in link["subject_fields"] + link["object_fields"]
                                                      for h in cols[f]))},
            "basis": "source_observed", "mapping": mapping_ref,
        })
