"""QuestionRunner: 질의 계약(JSON) + 고정 .rq + 타입 바인딩. 외부 SERVICE 호출이나 임의 질의는 없다."""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timezone

from rdflib import RDF, XSD, Graph, Literal, Variable
from rdflib.plugins.sparql import prepareQuery

from foundry.compiler.emit import vocab
from foundry.domain.packages import CorePackage
from foundry.mapping.apply import normalize_datetime


class QuestionInputError(ValueError):
    """잘못된 질의 입력(HTTP 경계에서는 422)."""


def format_datetime(value) -> str:
    py = value.toPython() if isinstance(value, Literal) else value
    if isinstance(py, datetime):
        py = py.astimezone(timezone.utc)
        frac = f".{py.microsecond:06d}" if py.microsecond else ""
        return py.strftime("%Y-%m-%dT%H:%M:%S") + frac + "Z"
    return str(value)


_VAR = re.compile(r"\?([A-Za-z_][A-Za-z0-9_]*)")


def bind_text(text: str, bindings: dict[str, Literal]) -> str:
    """입력값을 질의 안의 상수로 넣는다. 값은 타입 검증을 거친 Literal의 N3 표기(따옴표·역슬래시·줄바꿈 이스케이프)만 쓴다.
    initBindings는 큰 그래프에서 비효율적인 조인 순서를 만들어(사실 3만 건에서 45초) 이렇게 바꿨다."""
    return _VAR.sub(lambda m: bindings[m.group(1)].n3() if m.group(1) in bindings else m.group(0), text)


class QuestionRunner:
    def __init__(self, core: CorePackage, facts: Graph, evidence: list[dict], release_id: str | None,
                 coverage: dict | None, tables: set[str] | None = None):
        """tables: 릴리스에 입력된 논리 표. 생략하면 근거 기록의 표로 추정한다(행이 없는 표는 빠질 수 있음)."""
        self.core, self.facts, self.release_id, self.coverage = core, facts, release_id, coverage
        self.tables = set(tables) if tables is not None else {e["logical_table"] for e in evidence}
        self._ev_by_subject: dict[str, list[str]] = defaultdict(list)
        for e in evidence:
            self._ev_by_subject[e["subject"]].append(e["id"])
        self._texts = dict(core.query_texts)
        self._prepared = {qid: prepareQuery(text) for qid, text in core.query_texts.items()}  # 구문 검증용
        self._pre_texts = dict(core.precondition_texts)
        self._pre = {name: prepareQuery(text) for name, text in core.precondition_texts.items()}  # 구문 검증용

    def _bind(self, contract: dict, params: dict) -> dict[str, Literal]:
        names = {i["name"] for i in contract["inputs"]}
        unknown = set(params) - names
        if unknown:
            raise QuestionInputError(f"알 수 없는 입력 {sorted(unknown)}")
        bindings = {}
        for inp in contract["inputs"]:
            value = params.get(inp["name"])
            if value is None or not isinstance(value, str) or value == "":
                if inp["required"]:
                    raise QuestionInputError(f"{inp['name']} 필수")
                continue
            if inp["type"] == "date":
                try:
                    date.fromisoformat(value)
                except ValueError:
                    raise QuestionInputError(f"{inp['name']}: YYYY-MM-DD 날짜 필요") from None
                if len(value) != 10:
                    raise QuestionInputError(f"{inp['name']}: YYYY-MM-DD 날짜 필요")
                bindings[inp["sparql_var"]] = Literal(value, datatype=XSD.date)
            elif inp["type"] == "datetime_offset":
                norm = normalize_datetime(value)
                if norm is None:
                    raise QuestionInputError(f"{inp['name']}: 오프셋 포함 ISO 시각 필요")
                bindings[inp["sparql_var"]] = Literal(norm, datatype=XSD.dateTime)
            else:
                bindings[inp["sparql_var"]] = Literal(value)
        return bindings

    def run(self, qid: str, params: dict) -> dict:
        contract = self.core.questions.get(qid)
        if contract is None:
            raise QuestionInputError(f"알 수 없는 질문 {qid}")
        bindings = self._bind(contract, params)
        init = {Variable(k): v for k, v in bindings.items()}
        warnings: list[dict] = []
        missing = sorted(set(contract.get("requires_tables", [])) - self.tables)
        if missing:  # 선택 표가 입력되지 않았으면 '관측 없음'이 아니라 판단 보류
            return self._result("undetermined", [], [], [
                {"code": "tables_not_provided", "message": f"릴리스에 입력되지 않은 표: {', '.join(missing)}"}])
        for pre in contract.get("preconditions", []):
            problem = self._check_precondition(pre, init, bindings)
            if problem:
                return self._result("undetermined", [], [], [problem])
        res = self.facts.query(bind_text(self._texts[qid], bindings))
        columns = contract["returns"]["columns"]
        rows, seen, ev = [], set(), set()
        for r in res:
            row = {}
            for c in columns:
                v = r[c["name"]]
                row[c["name"]] = None if v is None else (format_datetime(v) if c["type"] == "datetime_utc" else str(v))
            key = tuple(row[c["name"]] for c in columns)
            if key not in seen:
                seen.add(key)
                rows.append(row)
            for var in contract.get("evidence_vars", []):
                node = r[var]
                if node is not None:
                    ev.update(self._ev_by_subject.get(str(node), []))
        if not contract["ordering"]["ordered"]:
            rk = contract["returns"]["row_key"]
            rows.sort(key=lambda x: tuple(x[k] or "" for k in rk))
        if not rows:
            warnings.append({"code": "empty_result", "message": contract["empty_result"]})
        for w in contract.get("null_warnings", []):
            if any(r[w["column"]] is None for r in rows):
                warnings.append({"code": w["code"], "message": w["message"]})
        return self._result("answered", rows, sorted(ev), warnings)

    def _result(self, status: str, rows: list, evidence_refs: list, warnings: list) -> dict:
        return {"status": status, "rows": rows, "evidence_refs": evidence_refs,
                "release_id": self.release_id, "warnings": warnings}

    def _check_precondition(self, name: str, init: dict, bindings: dict) -> dict | None:
        if name == "lot_exists":
            if not bool(self.facts.query(bind_text(self._pre_texts["lot_exists"], bindings)).askAnswer):
                return {"code": "unknown_lot", "message": "활성 릴리스에 없는 로트"}
            return None
        if name == "material_lot_exists":
            if not bool(self.facts.query(bind_text(self._pre_texts["material_lot_exists"], bindings)).askAnswer):
                return {"code": "unknown_material_lot", "message": "활성 릴리스에 없는 자재 로트"}
            return None
        if name == "unit_exists":
            if not bool(self.facts.query(bind_text(self._pre_texts["unit_exists"], bindings)).askAnswer):
                return {"code": "unknown_unit", "message": "활성 릴리스에 없는 일련번호 단위"}
            return None
        if name == "coverage_confirmed":
            return self._coverage_problem(bindings["as_of"].toPython())
        if name.endswith("_exists") and name in self._pre:  # 업종 어휘 계층의 존재 확인(ASK)
            if not bool(self.facts.query(bind_text(self._pre_texts[name], bindings)).askAnswer):
                return {"code": f"unknown_{name[:-len('_exists')]}", "message": "활성 릴리스에 없는 입력 대상"}
            return None
        raise QuestionInputError(f"알 수 없는 선행 조건 {name}")

    def _coverage_problem(self, as_of: datetime) -> dict | None:
        cov = self.coverage
        if not cov:
            return {"code": "coverage_unconfirmed", "message": "릴리스에 확인 범위 기록 없음"}
        start = datetime.fromisoformat(cov["coverage_confirmed_from"])
        until = datetime.fromisoformat(cov["coverage_confirmed_until"])
        if not start <= as_of <= until:
            return {"code": "outside_coverage", "message": f"as_of가 확인 범위 {start.isoformat()}~{until.isoformat()} 밖"}
        if "FINAL" not in cov.get("inspection_kinds", []):
            return {"code": "kind_not_covered", "message": "FINAL 검사 유형이 확인 범위에 없음"}
        ns = vocab(self.core)
        for lot in self.facts.subjects(RDF.type, ns.ProductionLot):
            produced = self.facts.value(lot, ns.producedAt)
            if produced is None or produced.toPython() > as_of:
                continue
            site_id = str(self.facts.value(self.facts.value(lot, ns.atSite), ns.siteId))
            if site_id not in cov.get("sites", []):
                return {"code": "site_not_covered", "message": f"공장 {site_id}가 확인 범위에 없음"}
            if produced.toPython() < start:
                return {"code": "lot_before_coverage", "message": "확인 범위 시작 전에 생산된 대상 로트 존재"}
        return None
