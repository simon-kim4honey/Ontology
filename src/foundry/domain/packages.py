"""패키지 로더. 코어·업종 패키지를 스키마로 검증하고 내용 해시를 계산한다."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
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

    @property
    def package_id(self) -> str:
        return self.manifest["package_id"]

    @property
    def version(self) -> str:
        return self.manifest["version"]

    @property
    def namespace(self) -> str:
        return self.terms["namespace"]

    def table(self, name: str) -> dict | None:
        return next((t for t in self.constraints["tables"] if t["name"] == name), None)

    def binding(self, name: str) -> dict | None:
        return next((b for b in self.bindings["tables"] if b["table"] == name), None)

    def property_def(self, name: str) -> dict | None:
        for p in self.terms["object_properties"] + self.terms["datatype_properties"]:
            if p["name"] == name:
                return p
        return None


def load_core(root: Path | None = None) -> CorePackage:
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
    if errors:
        raise PackageError("; ".join(errors))
    core = CorePackage(
        root=root, manifest=manifest, terms=terms, constraints=constraints, bindings=bindings,
        questions=questions, query_texts=texts, precondition_texts=pre,
        content_sha256=content_hash(root, _all_files(root)),
        questions_sha256=content_hash(root, [p for p in _all_files(root) if p.startswith("questions/")]),
    )
    _check_bindings(core)
    return core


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
