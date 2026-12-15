"""패키지 로더. 코어·업종 패키지를 스키마로 검증하고 내용 해시를 계산한다."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from pathlib import Path

from foundry.domain.paths import PACKAGES_DIR
from foundry.domain.schemas import schema_errors


class PackageError(ValueError):
    pass


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def content_hash(root: Path, rel_paths: list[str]) -> str:
    h = hashlib.sha256()
    for rel in sorted(rel_paths):
        h.update(rel.encode("utf-8") + b"\0")
        h.update(hashlib.sha256((root / rel).read_bytes()).hexdigest().encode("ascii") + b"\n")
    return h.hexdigest()


@dataclass(frozen=True)
class CorePackage:
    root: Path
    manifest: dict
    terms: dict
    constraints: dict
    bindings: dict
    questions: dict[str, dict]
    query_texts: dict[str, str]
    precondition_texts: dict[str, str]
    content_sha256: str
    questions_sha256: str
    # D3 업종 어휘 계층: 업종 패키지가 선언한 이름 → 그 업종 네임스페이스. 없으면 공통 네임스페이스
    term_ns: dict = field(default_factory=dict)
    namespaces: dict = field(default_factory=dict)   # 접두어 → 네임스페이스(공통 포함)
    vocabularies: tuple = ()                          # (패키지 ID, 버전, 내용 해시)
    quality: dict = field(default_factory=dict)       # M1 품질 점수 설정(기준선·배점)
    owner: dict = field(default_factory=dict)         # 업종 표·질문 이름 → 업종 패키지 ID(공통은 없음)

    @property
    def package_id(self) -> str:
        return self.manifest["package_id"]

    @property
    def version(self) -> str:
        return self.manifest["version"]

    @property
    def namespace(self) -> str:
        return self.terms["namespace"]

    def ns_of(self, name: str) -> str:
        return self.term_ns.get(name, self.namespace)

    def table(self, name: str) -> dict | None:
        return next((t for t in self.constraints["tables"] if t["name"] == name), None)

    def binding(self, name: str) -> dict | None:
        return next((b for b in self.bindings["tables"] if b["table"] == name), None)

    def property_def(self, name: str) -> dict | None:
        for p in self.terms["object_properties"] + self.terms["datatype_properties"]:
            if p["name"] == name:
                return p
        return None


def load_core(root: Path | None = None, *, industry_vocabularies: bool | None = None) -> CorePackage:
    """공통 코어를 읽는다. 기본 위치에서 읽으면 index에 나열된 업종 패키지의 업종 어휘 계층(D3)을 합성한다.
    업종 어휘는 업종 네임스페이스에만 있고, 공통 어휘의 이름(클래스·속성·표·질문)을 다시 정의하면 거부한다."""
    compose = root is None if industry_vocabularies is None else industry_vocabularies
    root = root or PACKAGES_DIR / "manufacturing-core"
    manifest = _load(root / "manifest.json")
    files = manifest["files"]
    terms = _load(root / files["terms"])
    constraints = _load(root / files["constraints"])
    bindings = _load(root / files["bindings"])
    errors = (schema_errors(terms, "vocabulary.schema.json")
              + schema_errors(constraints, "input-contract.schema.json")
              + schema_errors(bindings, "bindings.schema.json"))
    questions, texts = {}, {}
    for rel in files["questions"]:
        contract = _load(root / rel)
        errors += [f"{rel}: {e}" for e in schema_errors(contract, "question-contract.schema.json")]
        questions[contract["id"]] = contract
        texts[contract["id"]] = (root / rel).parent.joinpath(contract["query_file"]).read_text(encoding="utf-8")
    pre = {name: (root / rel).read_text(encoding="utf-8")
           for name, rel in files.get("question_preconditions", {}).items()}
    quality = _load(root / files["quality"]) if "quality" in files else {}
    errors += [f"quality: {e}" for e in _quality_errors(quality)] if quality else []
    if errors:
        raise PackageError("; ".join(errors))
    core = CorePackage(
        root=root, manifest=manifest, terms=terms, constraints=constraints, bindings=bindings,
        questions=questions, query_texts=texts, precondition_texts=pre, quality=quality,
        content_sha256=content_hash(root, _all_files(root)),
        questions_sha256=content_hash(root, [p for p in _all_files(root) if p.startswith("questions/")]),
    )
    core = replace(core, namespaces={terms["prefix"]: terms["namespace"]})
    if compose:
        for pid in load_index()["industries"]:
            mroot = PACKAGES_DIR / pid
            manifest = _load(mroot / "manifest.json")
            if manifest.get("vocabulary"):
                core = compose_vocabulary(core, mroot, manifest)
    _check_bindings(core)
    return core


QUALITY_ITEMS = ("columns", "rows", "questions", "values", "vocabulary")


def _quality_errors(q: dict) -> list[str]:
    """M1 설정 검사. 기준선 미달 처리는 지금은 경고(warn)만 허용한다(차단 전환은 별도 승인)."""
    errs = []
    if q.get("schema_version") != "1":
        errs.append("schema_version은 '1'")
    w = q.get("weights", {})
    if set(w) != set(QUALITY_ITEMS) or not all(isinstance(v, int) and v > 0 for v in w.values()):
        errs.append(f"weights는 {QUALITY_ITEMS} 각각 양의 정수")
    t = q.get("threshold")
    if not isinstance(t, (int, float)) or not 0 <= t <= 100:
        errs.append("threshold는 0~100")
    if q.get("on_below") != "warn":
        errs.append("on_below는 지금은 'warn'만")
    for e in q.get("empty_ok", []):  # 비어 있어도 정상인 선택 필드(사유 필수)
        if set(e) != {"table", "field", "reason"} or not all(isinstance(v, str) and v for v in e.values()):
            errs.append("empty_ok 항목은 table·field·reason(빈 문자열 불가)")
    cq = q.get("conditional_questions", {})
    if not isinstance(cq, dict) or not all(isinstance(v, list) and v and all(isinstance(t, str) for t in v)
                                           for v in cq.values()):
        errs.append("conditional_questions는 질문 ID → 표 이름 목록(하나 이상)")
    extra = set(q) - {"schema_version", "weights", "threshold", "on_below", "note", "empty_ok", "conditional_questions"}
    if extra:
        errs.append(f"알 수 없는 키 {sorted(extra)}")
    return errs


def compose_vocabulary(core: CorePackage, root: Path, manifest: dict) -> CorePackage:
    """업종 어휘 계층을 공통 코어에 더한다. 공통 이름을 재정의하거나 같은 네임스페이스를 쓰면 PackageError."""
    files = manifest["vocabulary"]
    terms = _load(root / files["terms"])
    constraints = _load(root / files["constraints"])
    bindings = _load(root / files["bindings"])
    errors = (schema_errors(terms, "vocabulary.schema.json")
              + schema_errors(constraints, "input-contract.schema.json")
              + schema_errors(bindings, "bindings.schema.json"))
    pid = manifest["package_id"]
    if terms["namespace"] in core.namespaces.values() or terms["prefix"] in core.namespaces:
        errors.append(f"{pid}: 업종 어휘는 별도 네임스페이스·접두어를 써야 함")
    existing = {c["name"] for c in core.terms["classes"]} | {
        p["name"] for p in core.terms["object_properties"] + core.terms["datatype_properties"]}
    new_terms = [c["name"] for c in terms["classes"]] + [
        p["name"] for p in terms["object_properties"] + terms["datatype_properties"]]
    clash = sorted(set(new_terms) & existing)
    tables = {t["name"] for t in core.constraints["tables"]}
    clash += sorted({t["name"] for t in constraints["tables"]} & tables)
    questions, texts = dict(core.questions), dict(core.query_texts)
    for rel in files.get("questions", []):
        contract = _load(root / rel)
        errors += [f"{rel}: {e}" for e in schema_errors(contract, "question-contract.schema.json")]
        if contract["id"] in questions:
            clash.append(contract["id"])
        questions[contract["id"]] = contract
        texts[contract["id"]] = (root / rel).parent.joinpath(contract["query_file"]).read_text(encoding="utf-8")
    pre = dict(core.precondition_texts)
    for name, rel in files.get("question_preconditions", {}).items():
        if name in pre:
            clash.append(name)
        pre[name] = (root / rel).read_text(encoding="utf-8")
    if clash:
        errors.append(f"{pid}: 업종 어휘가 공통 어휘를 재정의함 {sorted(set(clash))}")
    core_classes = {c["name"] for c in core.terms["classes"]}
    forced = sorted(p["name"] for p in terms["object_properties"] + terms["datatype_properties"]
                    if set(p["domain"]) & core_classes and p["cardinality"]["min"] > 0)
    if forced:  # 공통 개체에 업종 속성을 필수로 걸면 다른 업종 데이터가 검증에 실패한다
        errors.append(f"{pid}: 공통 클래스에 더하는 업종 속성은 선택(min 0)이어야 함 {forced}")
    if errors:
        raise PackageError("; ".join(errors))
    merged_terms = dict(core.terms)
    for key in ("classes", "object_properties", "datatype_properties"):
        merged_terms[key] = core.terms[key] + terms[key]
    merged_constraints = dict(core.constraints, tables=core.constraints["tables"] + constraints["tables"])
    merged_bindings = dict(core.bindings, tables=core.bindings["tables"] + bindings["tables"],
                           links=core.bindings.get("links", []) + bindings.get("links", []))
    vocab_files = [p for p in _all_files(root) if p.startswith(files.get("root", "vocabulary/"))]
    vocab_hash = content_hash(root, vocab_files)
    h = hashlib.sha256((core.content_sha256 + pid + vocab_hash).encode()).hexdigest()
    return replace(core, terms=merged_terms, constraints=merged_constraints, bindings=merged_bindings,
                   questions=questions, query_texts=texts, precondition_texts=pre, content_sha256=h,
                   questions_sha256=hashlib.sha256((core.questions_sha256 + vocab_hash).encode()).hexdigest(),
                   term_ns={**core.term_ns, **{n: terms["namespace"] for n in new_terms}},
                   namespaces={**core.namespaces, terms["prefix"]: terms["namespace"]},
                   vocabularies=core.vocabularies + ((pid, manifest["version"], vocab_hash),),
                   owner={**core.owner, **{t["name"]: pid for t in constraints["tables"]},
                          **{q: pid for q in questions if q not in core.questions}})


def _all_files(root: Path) -> list[str]:
    return [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()]


def _check_bindings(core: CorePackage) -> None:
    """결합 규칙이 입력 계약·어휘와 맞는지 확인한다(패키지 결함은 실행 전에 거부)."""
    classes = {c["name"] for c in core.terms["classes"]}
    errs = []
    for b in core.bindings["tables"]:
        table = core.table(b["table"])
        if table is None:
            errs.append(f"binding table {b['table']} not in constraints")
            continue
        fields = {f["name"] for f in table["fields"]}
        if b["class"] not in classes:
            errs.append(f"{b['table']}: class {b['class']} undefined")
        if b["iri_key"] != table["primary_key"]:
            errs.append(f"{b['table']}: iri_key must equal primary key")
        if "describes" in b:  # 업종 속성 표: 대상 표의 개체와 같은 IRI, 대상 행이 반드시 있어야 함(외래키)
            target = core.binding(b["describes"])
            if target is None or "describes" in target or target["class"] != b["class"] or \
                    len(target["iri_key"]) != len(b["iri_key"]):
                errs.append(f"{b['table']}: describes {b['describes']} mismatch")
            elif not any(fk["ref_table"] == b["describes"] and fk["fields"] == b["iri_key"]
                         for fk in table["foreign_keys"]):
                errs.append(f"{b['table']}: describes needs a foreign key on iri_key to {b['describes']}")
        for d in b["datatype_fields"]:
            p = core.property_def(d["property"])
            if d["field"] not in fields or p is None or "datatype" not in p or b["class"] not in p["domain"]:
                errs.append(f"{b['table']}.{d['field']}: invalid datatype binding {d['property']}")
        for o in b["object_fields"]:
            p = core.property_def(o["property"])
            ref = core.binding(o["ref_table"])
            if p is None or "range" not in p or b["class"] not in p["domain"]:
                errs.append(f"{b['table']}: invalid object binding {o['property']}")
            elif ref is None or ref["class"] != p["range"] or len(o["fields"]) != len(ref["iri_key"]):
                errs.append(f"{b['table']}: {o['property']} ref mismatch")
            elif not set(o["fields"]) <= fields:
                errs.append(f"{b['table']}: {o['property']} fields undefined")
    for link in core.bindings.get("links", []):  # 연결 표: 클래스 없이 관계 하나만 만든다
        table, p = core.table(link["table"]), core.property_def(link["property"])
        subj, obj = core.binding(link["subject_table"]), core.binding(link["object_table"])
        name = f"link {link['table']}"
        if table is None or p is None or subj is None or obj is None or "range" not in p:
            errs.append(f"{name}: undefined table/property/binding")
            continue
        fields = {f["name"] for f in table["fields"]}
        if not (set(link["subject_fields"]) | set(link["object_fields"])) <= fields:
            errs.append(f"{name}: fields undefined")
        if len(link["subject_fields"]) != len(subj["iri_key"]) or len(link["object_fields"]) != len(obj["iri_key"]):
            errs.append(f"{name}: key length mismatch")
        if subj["class"] not in p["domain"] or obj["class"] != p["range"]:
            errs.append(f"{name}: {link['property']} domain/range mismatch")
        if core.binding(link["table"]) is not None:
            errs.append(f"{name}: a table is either a class binding or a link")
    if errs:
        raise PackageError("; ".join(errs))


@dataclass(frozen=True)
class IndustryPackage:
    root: Path
    manifest: dict
    mapping: dict
    generator: dict | None
    content_sha256: str

    @property
    def package_id(self) -> str:
        return self.manifest["package_id"]

    def sample_paths(self, sample: str) -> dict[str, Path]:
        return {t: self.root / rel for t, rel in self.manifest["samples"][sample]["tables"].items()}

    def sample_key_namespace(self, sample: str) -> str:
        return self.manifest["samples"][sample]["key_namespace"]

    def regression_datasets(self, sample: str) -> list[str]:
        s = self.manifest["samples"][sample]
        return s.get("regression_datasets") or [s.get("regression_dataset", f"{self.package_id}/{sample}")]

    def expectation_files(self, sample: str) -> list[Path]:
        """패키지 안에 둔 독립 정답(사람 작성) 파일. 코어 질문 계약이 나열한 정답과 함께 회귀에 쓴다."""
        rel = self.manifest["samples"][sample].get("expected_dir")
        return sorted((self.root / rel).glob("*.json")) if rel else []

    def coverage(self, sample: str) -> dict | None:
        rel = self.manifest["samples"][sample].get("coverage")
        return _load(self.root / rel) if rel else None


def load_index() -> dict:
    """packages/index.json: 기본 데모 업종과 업종 패키지 목록(코드는 업종 이름을 직접 쓰지 않는다)."""
    return _load(PACKAGES_DIR / "index.json")


def load_industry(package_id: str) -> IndustryPackage:
    root = PACKAGES_DIR / package_id
    if not (root / "manifest.json").is_file():
        raise PackageError(f"업종 패키지 없음: {package_id}")
    manifest = _load(root / "manifest.json")
    mapping = _load(root / manifest["mapping"])
    generator = _load(root / manifest["generator"]) if manifest.get("generator") else None
    return IndustryPackage(root=root, manifest=manifest, mapping=mapping, generator=generator,
                           content_sha256=content_hash(root, _all_files(root)))
