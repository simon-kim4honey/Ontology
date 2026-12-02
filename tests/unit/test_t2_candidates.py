"""T2 단위: 엄격 후보 계약, 확장 의미 검사, 제공자 경계(원본 행 미전송·재시도)."""
import copy
import csv
import io
import json

import pytest

from foundry.domain.model import Project
from foundry.domain.packages import load_core, load_industry
from foundry.ingest.csv_input import parse_csv
from foundry.mapping.candidates import CandidateError, json_schema, parse_batch, parse_candidate, to_payload
from foundry.mapping.extension import assemble, extension_namespace
from foundry.providers.base import build_request, request_candidates
from foundry.providers.offline import OfflineFixtureProvider
from foundry.synth.generator import generate
from tests.conftest import APPAREL, SCHEMAS, load_json


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def pkg():
    return load_industry("apparel-demo")


def common(**kw):
    return {"schema_version": "1", "evidence_ids": ["ev-1"], "basis": "source_observed", "reason": "r",
            "blocking_question": None, **kw}


PROP = common(kind="add_property", name="sewingLine", label_ko="봉제 라인", domain=["ProductionLot"],
              datatype="xsd:string")
SHAPE = common(kind="add_shape", target_class="ProductionLot", property="sewingLine", min_count=0, max_count=1,
               datatype="xsd:string")
CLASS = common(kind="add_class", name="FabricRoll", label_ko="원단 롤")
COL = common(kind="column_mapping", target={"table": "lots", "extension_property": "sewingLine"},
             input={"asset_id": "lots-abc", "header": "sewing_line"}, transform="trim")


def test_committed_schema_matches_strict_model():
    assert load_json(SCHEMAS / "candidate.schema.json") == json.loads(json.dumps(json_schema()))


@pytest.mark.parametrize("payload", [PROP, SHAPE, CLASS, COL])
def test_valid_candidates_round_trip(payload):
    c = parse_candidate(payload)
    assert parse_candidate(to_payload(c)) == c


@pytest.mark.parametrize("mutate", [
    lambda c: c.update(extra=1),                                            # 미지 필드
    lambda c: c.update(schema_version="2"),
    lambda c: c.update(name="https://evil.example/x"),                      # 절대 IRI 금지
    lambda c: c.update(name="x } ; DROP"),                                  # SPARQL/코드 조각 금지
    lambda c: c.update(name="Sewing"),                                      # 속성 이름 패턴
    lambda c: c.update(datatype="xsd:int"),                                 # 허용 리터럴 타입만
    lambda c: c.update(range="Site"),                                       # range와 datatype 동시
    lambda c: c.update(domain=[]),
    lambda c: c.update(basis="model_guess"),
    lambda c: c.update(evidence_ids=["ev-1", "ev-1"]),
    lambda c: c.pop("blocking_question"),                                   # null이라도 명시
    lambda c: c.update(evidence_ids="ev-1"),                                # strict: 타입 강제 변환 없음
    lambda c: c.update(kind="run_sparql"),
])
def test_invalid_property_candidates_rejected(mutate):
    c = copy.deepcopy(PROP)
    mutate(c)
    with pytest.raises(CandidateError):
        parse_candidate(c)


@pytest.mark.parametrize("payload", [
    dict(SHAPE, min_count=2, max_count=1),                 # 불가능한 카디널리티
    dict(SHAPE, node_class="Site"),                        # 타입 제약 둘 다
    dict(COL, transform="python_eval"),                    # 변환 허용 목록
    dict(COL, transform="enum_lookup"),                    # enum_table 필수
    dict(COL, enum_table="yn"),                            # enum_lookup 아닐 때 금지
    dict(COL, target={"table": "lots", "field": "lot_id", "extension_property": "x"}),
    dict(CLASS, subclass_of="product"),
])
def test_invalid_shapes_and_mappings_rejected(payload):
    with pytest.raises(CandidateError):
        parse_candidate(payload)


def test_batch_rejects_unknown_top_level_fields():
    with pytest.raises(CandidateError):
        parse_batch({"schema_version": "1", "candidates": [PROP], "deploy": "now"})


def approved(*payloads):
    return [(f"prop-{i}", 1, p) for i, p in enumerate(payloads, start=1)]


def codes(issues):
    return {i.code for i in issues}


def test_extension_assembly_uses_separate_namespace(core, pkg):
    proj = Project("p1", "demo")
    mapping, ext, issues = assemble(core, proj, pkg.mapping, approved(PROP, SHAPE, COL), "2")
    assert not issues
    assert ext["namespace"] == extension_namespace(core, proj) != core.namespace
    assert not ext["namespace"].startswith(core.namespace)  # 공통 네임스페이스 안에 끼워 넣지 않는다
    assert mapping["version"] == "2" and mapping["derived_from"] == {"mapping_id": "apparel-demo", "version": "1"}
    assert {"target": {"table": "lots", "extension_property": "sewingLine"}, "input": {"header": "sewing_line"},
            "transform": "trim"} in mapping["columns"]
    assert extension_namespace(core, Project("p1", "customer")) != ext["namespace"]


@pytest.mark.parametrize("payloads,code", [
    ((dict(PROP, name="label"),), "EXTENSION_REDEFINES_CORE"),
    ((dict(CLASS, name="Product"),), "EXTENSION_REDEFINES_CORE"),
    ((PROP, PROP), "EXTENSION_DUPLICATE_NAME"),
    ((dict(CLASS, subclass_of="Missing"),), "EXTENSION_UNDEFINED_REFERENCE"),
    ((dict(CLASS, name="A1", subclass_of="B1"), dict(CLASS, name="B1", subclass_of="A1")), "EXTENSION_CLASS_CYCLE"),
    ((dict(PROP, domain=["Nowhere"]),), "EXTENSION_UNDEFINED_REFERENCE"),
    ((SHAPE,), "EXTENSION_UNDEFINED_REFERENCE"),                       # 속성 없이 셰이프만
    ((PROP, dict(SHAPE, target_class="Site")), "EXTENSION_SHAPE_DOMAIN"),
    ((PROP, dict(SHAPE, datatype="xsd:boolean")), "EXTENSION_SHAPE_TYPE"),
    ((PROP, SHAPE, SHAPE), "EXTENSION_SHAPE_CONFLICT"),
    ((dict(SHAPE, property="lotId"),), "EXTENSION_SHAPE_ON_CORE"),
])
def test_extension_semantic_rejections(core, pkg, payloads, code):
    _, _, issues = assemble(core, Project("p1", "demo"), pkg.mapping, approved(*payloads), "2")
    assert code in codes(issues), [i.to_dict() for i in issues]
    assert all(i.layer == "approval" for i in issues)


def test_request_carries_headers_and_stats_but_no_row_values(core, pkg):
    sc = generate(pkg, core, "normal")
    assets = [parse_csv(s, 10_000_000)[0] for s in sc.sources()]
    request, evidence = build_request(core, "demo", assets)
    text = json.dumps(request, ensure_ascii=False)
    cells = {v for a in assets for r in a.records for h, v in r.items() if v}
    leaked = {v for v in cells if f'"{v}"' in text and v not in {h for a in assets for h in a.headers}}
    assert not leaked, leaked
    assert {e["basis"] for e in evidence} == {"source_observed"}
    assert all("record_index" not in e["locator"] for e in evidence)  # 열 단위 근거


def test_offline_fixture_only_resolves_ids_present_in_request(core, pkg):
    rows = list(csv.reader(io.StringIO((APPAREL / "samples/t2/lots.csv").read_text(encoding="utf-8"))))
    assert rows[0][-1] == "sewing_line"
    prov = OfflineFixtureProvider(APPAREL / "proposals/offline-fixture.json")
    with pytest.raises(CandidateError):  # 요청에 없는 자산·근거 자리표시자는 남고, 엄격 스키마가 거절한다
        parse_batch(prov.propose({"assets": []}))


class Flaky:
    name, model, prompt_version = "flaky", "none", "t"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def propose(self, request):
        self.calls += 1
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_provider_retries_once_then_hands_off_to_manual_review():
    good = {"schema_version": "1", "candidates": [PROP]}
    ok = Flaky([TimeoutError("t"), good])
    out = request_candidates(ok, {})
    assert out.batch is not None and out.attempts == 2 and ok.calls == 2
    bad = Flaky([{"schema_version": "1", "candidates": [dict(PROP, extra=1)]}, RuntimeError("x"), good])
    out = request_candidates(bad, {})
    assert out.needs_manual_review and bad.calls == 2 and len(out.errors) == 2
