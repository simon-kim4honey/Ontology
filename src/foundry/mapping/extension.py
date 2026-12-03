"""승인된 후보 리비전 → 파생 매핑 버전 + 확장 어휘(별도 네임스페이스).

공통 어휘 IRI는 바꾸지 않는다. 확장은 프로젝트별 네임스페이스에만 선언하며, 공통 이름을 재정의하거나
이름이 비슷하다는 이유로 기존 항목과 합치지 않는다. 참조 미정의·클래스 순환·재정의·불가능한
카디널리티·타입 불일치는 approval 층 문제로 거절한다.
"""
from __future__ import annotations

import copy
from urllib.parse import quote

from foundry.domain.model import Issue, Project
from foundry.domain.packages import CorePackage
from foundry.mapping.candidates import AddClass, AddProperty, AddShape, ColumnMapping, CoreTarget, parse_candidate

EXTENSION_PREFIX = "ext"


def extension_namespace(core: CorePackage, project: Project) -> str:
    """임시 규칙(미확정): <코어 네임스페이스 기준>/ext/<mode>/<project>#. 릴리스 번호를 넣지 않는다."""
    return f"{core.namespace.rstrip('#/')}/ext/{quote(project.mode, safe='')}/{quote(project.project_id, safe='')}#"


def empty_extension(core: CorePackage, project: Project) -> dict:
    return {"schema_version": "1", "namespace": extension_namespace(core, project), "prefix": EXTENSION_PREFIX,
            "classes": [], "object_properties": [], "datatype_properties": [], "shapes": [], "proposals": []}


def _issue(code: str, msg: str, **kw) -> Issue:
    return Issue("approval", code, msg, **kw)


def assemble(core: CorePackage, project: Project, base_mapping: dict, approved: list[tuple[str, int, dict]],
             mapping_version: str) -> tuple[dict, dict, list[Issue]]:
    """approved: (proposal_id, revision, payload). 결과 매핑은 기반 매핑을 복사해 파생 버전으로 만든다."""
    mapping = copy.deepcopy(base_mapping)
    ext = empty_extension(core, project)
    issues: list[Issue] = []
    if approved:
        mapping["derived_from"] = {"mapping_id": base_mapping["mapping_id"], "version": base_mapping["version"]}
        mapping["version"] = mapping_version
        mapping["proposals"] = []
    for pid, rev, payload in sorted(approved, key=lambda x: (x[0], x[1])):
        ref = {"id": pid, "revision": rev}
        c = parse_candidate(payload)
        if isinstance(c, ColumnMapping):
            col = {"target": c.target.model_dump(), "input": {"header": c.input.header}, "transform": c.transform}
            if c.enum_table is not None:
                col["enum_table"] = c.enum_table
            if isinstance(c.target, CoreTarget):  # 같은 대상의 기존 열을 대체(매핑 변경)
                mapping["columns"] = [x for x in mapping["columns"] if x["target"] != col["target"]]
            elif any(x["target"] == col["target"] for x in mapping["columns"]):
                issues.append(_issue("EXTENSION_DUPLICATE_MAPPING", f"{pid}: 같은 확장 대상 매핑 중복",
                                     table=c.target.table))
                continue
            mapping["columns"].append(col)
            mapping["proposals"].append(ref)
        elif isinstance(c, AddClass):
            ext["classes"].append({"name": c.name, "label_ko": c.label_ko, "proposal": ref,
                                   **({"subclass_of": c.subclass_of} if c.subclass_of else {})})
        elif isinstance(c, AddProperty):
            entry = {"name": c.name, "label_ko": c.label_ko, "domain": list(c.domain), "proposal": ref}
            if c.range is not None:
                ext["object_properties"].append({**entry, "range": c.range})
            else:
                ext["datatype_properties"].append({**entry, "datatype": c.datatype})
        elif isinstance(c, AddShape):
            ext["shapes"].append({"target_class": c.target_class, "property": c.property, "min": c.min_count,
                                  "max": c.max_count, "proposal": ref,
                                  **({"datatype": c.datatype} if c.datatype else {}),
                                  **({"node_class": c.node_class} if c.node_class else {})})
        if not isinstance(c, ColumnMapping):
            ext["proposals"].append(ref)
    issues += check_extension(core, ext)
    return mapping, ext, issues


def core_names(core: CorePackage) -> tuple[set[str], set[str]]:
    classes = {c["name"] for c in core.terms["classes"]}
    props = {p["name"] for p in core.terms["object_properties"] + core.terms["datatype_properties"]}
    return classes, props


def check_extension(core: CorePackage, ext: dict | None) -> list[Issue]:
    if not ext:
        return []
    issues: list[Issue] = []
    core_classes, core_props = core_names(core)
    ext_classes = [c["name"] for c in ext["classes"]]
    ext_props = [p["name"] for p in ext["object_properties"] + ext["datatype_properties"]]
    all_core = core_classes | core_props
    seen: set[str] = set()
    for name in ext_classes + ext_props:
        if name in all_core:
            issues.append(_issue("EXTENSION_REDEFINES_CORE", f"공통 어휘 {name} 재정의 금지"))
        elif name in seen:
            issues.append(_issue("EXTENSION_DUPLICATE_NAME", f"확장 이름 {name} 중복"))
        seen.add(name)
    classes = core_classes | set(ext_classes)
    parent = {c["name"]: c.get("subclass_of") for c in ext["classes"]}
    for name, sup in parent.items():
        if sup is not None and sup not in classes:
            issues.append(_issue("EXTENSION_UNDEFINED_REFERENCE", f"{name}: 상위 클래스 {sup} 미정의"))
    for name in parent:  # 순환: 확장 클래스 사이에서만 가능
        cur, path = name, set()
        while cur in parent and parent[cur] is not None:
            if cur in path:
                issues.append(_issue("EXTENSION_CLASS_CYCLE", f"{name}: 상위 클래스 순환"))
                break
            path.add(cur)
            cur = parent[cur]
    for p in ext["object_properties"] + ext["datatype_properties"]:
        for d in p["domain"]:
            if d not in classes:
                issues.append(_issue("EXTENSION_UNDEFINED_REFERENCE", f"{p['name']}: 적용 클래스 {d} 미정의"))
        if "range" in p and p["range"] not in classes:
            issues.append(_issue("EXTENSION_UNDEFINED_REFERENCE", f"{p['name']}: 객체 클래스 {p['range']} 미정의"))
    props = {p["name"]: p for p in ext["object_properties"] + ext["datatype_properties"]}
    shape_keys: set[tuple[str, str]] = set()
    for s in ext["shapes"]:
        label = f"{s['target_class']}.{s['property']}"
        p = props.get(s["property"])
        if s["property"] in core_props:
            issues.append(_issue("EXTENSION_SHAPE_ON_CORE", f"{label}: 공통 속성 제약은 확장에서 바꾸지 않음"))
            continue
        if p is None or s["target_class"] not in classes:
            issues.append(_issue("EXTENSION_UNDEFINED_REFERENCE", f"{label}: 셰이프 대상 미정의"))
            continue
        if s["target_class"] not in p["domain"]:
            issues.append(_issue("EXTENSION_SHAPE_DOMAIN", f"{label}: 속성 적용 클래스 밖"))
        if s.get("datatype") and s["datatype"] != p.get("datatype"):
            issues.append(_issue("EXTENSION_SHAPE_TYPE", f"{label}: datatype {s['datatype']} != {p.get('datatype')}"))
        if s.get("node_class") and s["node_class"] != p.get("range"):
            issues.append(_issue("EXTENSION_SHAPE_TYPE", f"{label}: node_class {s['node_class']} != {p.get('range')}"))
        if s["max"] is not None and s["min"] > s["max"]:
            issues.append(_issue("EXTENSION_IMPOSSIBLE_CARDINALITY", f"{label}: {s['min']} > {s['max']}"))
        if (s["target_class"], s["property"]) in shape_keys:
            issues.append(_issue("EXTENSION_SHAPE_CONFLICT", f"{label}: 셰이프 중복"))
        shape_keys.add((s["target_class"], s["property"]))
    return sorted(issues, key=Issue.sort_key)


def extension_property(ext: dict | None, name: str) -> dict | None:
    if not ext:
        return None
    return next((p for p in ext["object_properties"] + ext["datatype_properties"] if p["name"] == name), None)


def is_empty(ext: dict | None) -> bool:
    return not ext or not (ext["classes"] or ext["object_properties"] or ext["datatype_properties"] or ext["shapes"])
