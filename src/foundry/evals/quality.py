"""T5 제공자 후보 품질 평가(quality-v1). docs/tickets/T5-provider-quality.md.

- 정답은 모델 출력이 아니라 업종 패키지의 승인된 매핑과 합성 샘플에서만 만든다(build_gold).
  생성 결과는 패키지의 `eval/quality-v1.json`으로 커밋하고, 사람이 승인한 버전만 공식 기준으로 쓴다.
- 사례 유형: holdout(승인 매핑에서 열 하나를 뺌), variant(헤더 이름을 바꾸고 뺌),
  extension(공통 계약에 없는 열), negative(모든 열이 매핑됨 → 후보 0개가 정답).
- 조정용(dev)과 보고용(holdout split)은 매핑 열을 시드로 섞어 번갈아 나눈다(열이 겹치지 않음).
- 채점기는 엄격 검증을 통과한 CandidateBatch만 본다(원문 없음). 보류는 그 사례의 0점과 보류로 집계한다.
"""
from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import random
from dataclasses import dataclass
from pathlib import Path

from foundry.domain.model import SourceInput
from foundry.domain.packages import CorePackage, IndustryPackage
from foundry.ingest.csv_input import ParsedTable, parse_csv
from foundry.mapping.candidates import AddProperty, CandidateBatch, ColumnMapping
from foundry.providers.base import ProviderOutcome, build_request, header_evidence_id

SUITE = "quality-v1"
GOLD_SCHEMA_VERSION = "1"
SPLITS = ("dev", "holdout")
CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / f"eval.{SUITE}.json"


class EvalError(ValueError):
    pass


def load_config(path: Path | None = None) -> dict:
    return json.loads(Path(path or CONFIG_PATH).read_text(encoding="utf-8"))


def gold_path(pkg: IndustryPackage) -> Path:
    return pkg.root / "eval" / f"{SUITE}.json"


# ---------------------------------------------------------------- 정답 생성

def _read_csv(path: Path) -> tuple[list[str], list[list[str]]]:
    rows = list(csv.reader(io.StringIO(path.read_text(encoding="utf-8"), newline="")))
    return rows[0], rows[1:]


def _sample(pkg: IndustryPackage) -> str:
    spec = pkg.manifest.get("quality_eval") or {}
    if not spec.get("sample"):
        raise EvalError(f"{pkg.package_id}: manifest.quality_eval.sample 없음")
    return spec["sample"]


def _variant_header(header: str, rule: str) -> str:
    if rule == "lower":
        return header.lower() if header.lower() != header else header.upper()
    if rule == "separator":
        return header.replace("_", "-") if "_" in header else header + "-1"
    if rule == "suffix":
        return header + ("_VAL" if header.isupper() else "_val")
    if rule == "abbrev":  # 각 토막의 첫 글자 뒤 모음 제거
        parts = header.split("_")
        out = [p[0] + "".join(ch for ch in p[1:] if ch.lower() not in "aeiou") if p else p for p in parts]
        return "_".join(out)
    raise EvalError(f"알 수 없는 변형 규칙 {rule}")


VARIANT_RULES = ("lower", "separator", "suffix", "abbrev")


def _inputs_sha256(pkg: IndustryPackage, sample: str, config: dict) -> str:
    h = hashlib.sha256()
    h.update(json.dumps(pkg.mapping, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    h.update(json.dumps(config["cases_per_split"], sort_keys=True).encode("utf-8"))
    for table, path in sorted(pkg.sample_paths(sample).items()):
        h.update(table.encode("utf-8") + b"\0" + path.read_bytes())
    return h.hexdigest()


def build_gold(pkg: IndustryPackage, config: dict | None = None) -> dict:
    """패키지 매핑·샘플에서 결정적으로 정답 세트를 만든다. 모델 호출 없음."""
    config = config or load_config()
    counts = config["cases_per_split"]
    sample = _sample(pkg)
    headers = {t: _read_csv(p)[0] for t, p in sorted(pkg.sample_paths(sample).items())}
    mapped, mapped_keys = [], set()
    for c in pkg.mapping["columns"]:
        t, h = c["target"]["table"], c["input"]["header"]
        if t in headers and h in headers[t]:
            mapped_keys.add((t, h))
            if "field" in c["target"]:
                mapped.append({"table": t, "header": h, "field": c["target"]["field"]})
    extension = [{"table": t, "header": h} for t in headers for h in headers[t] if (t, h) not in mapped_keys]
    mapped.sort(key=lambda x: (x["table"], x["header"]))
    rng = random.Random(f"{SUITE}:{pkg.package_id}")
    pool = mapped[:]
    rng.shuffle(pool)
    need = counts["holdout"] + counts["variant"]
    cases = []
    for i, split in enumerate(SPLITS):
        picks = pool[i::2]
        if len(picks) < need:
            raise EvalError(f"{pkg.package_id}: 매핑 열 부족({len(picks)} < {need})")
        n = 0
        for d in picks[:counts["holdout"]]:
            n += 1
            cases.append({"id": f"{pkg.package_id}:{split}:holdout:{n}", "split": split, "kind": "holdout",
                          "drop": [d], "rename": None, "remove_headers": extension,
                          "expect": {"fields": [d], "extension_headers": [], "no_candidates": False}})
        for d in picks[counts["holdout"]:need]:
            n += 1
            rule = rng.choice(VARIANT_RULES)
            new = _variant_header(d["header"], rule)
            if new == d["header"] or new in headers[d["table"]]:
                new = d["header"] + "_X"
            cases.append({"id": f"{pkg.package_id}:{split}:variant:{n}", "split": split, "kind": "variant",
                          "drop": [d], "rename": {"table": d["table"], "from": d["header"], "to": new, "rule": rule},
                          "remove_headers": extension,
                          "expect": {"fields": [{**d, "header": new}], "extension_headers": [], "no_candidates": False}})
        if extension:
            for _ in range(counts["extension"]):
                n += 1
                cases.append({"id": f"{pkg.package_id}:{split}:extension:{n}", "split": split, "kind": "extension",
                              "drop": [], "rename": None, "remove_headers": [],
                              "expect": {"fields": [], "extension_headers": extension, "no_candidates": False}})
        for _ in range(counts["negative"]):
            n += 1
            cases.append({"id": f"{pkg.package_id}:{split}:negative:{n}", "split": split, "kind": "negative",
                          "drop": [], "rename": None, "remove_headers": extension,
                          "expect": {"fields": [], "extension_headers": [], "no_candidates": True}})
    return {"schema_version": GOLD_SCHEMA_VERSION, "suite": SUITE, "package_id": pkg.package_id,
            "sample": sample, "inputs_sha256": _inputs_sha256(pkg, sample, config),
            "generated_by": "foundry.evals.quality.build_gold",
            "note": "합성 데모 평가 정답. 모델 출력에서 만들지 않는다. 고객 사실 아님.",
            "approval": {"status": "draft", "approved_by": None, "approved_at": None},
            "cases": cases}


def load_gold(pkg: IndustryPackage, config: dict | None = None) -> dict:
    """커밋된 정답 파일. 입력(매핑·샘플·사례 수)이 바뀌어 낡았으면 거절한다."""
    path = gold_path(pkg)
    if not path.is_file():
        raise EvalError(f"{pkg.package_id}: 정답 파일 없음({path}). eval-gold로 생성 후 검토·커밋하세요.")
    gold = json.loads(path.read_text(encoding="utf-8"))
    config = config or load_config()
    if gold.get("inputs_sha256") != _inputs_sha256(pkg, gold["sample"], config):
        raise EvalError(f"{pkg.package_id}: 정답 파일이 현재 매핑·샘플과 맞지 않음(재생성·재승인 필요)")
    return gold


# ---------------------------------------------------------------- 사례 입력 만들기

def _csv_bytes(header: list[str], rows: list[list[str]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def materialize(pkg: IndustryPackage, core: CorePackage, gold: dict, case: dict) -> tuple[dict, list[dict]]:
    """사례 하나의 제공자 요청(헤더·통계·근거 ID만, 원본 값 없음)과 근거 목록."""
    sample = gold["sample"]
    remove = {(r["table"], r["header"]) for r in case["remove_headers"]}
    rename = case["rename"]
    assets: list[ParsedTable] = []
    limit = core.constraints["limits"]["max_file_bytes"]
    ns = pkg.sample_key_namespace(sample)
    for table, path in sorted(pkg.sample_paths(sample).items()):
        header, rows = _read_csv(path)
        keep = [i for i, h in enumerate(header) if (table, h) not in remove]
        new_header = [header[i] for i in keep]
        if rename and rename["table"] == table:
            new_header = [rename["to"] if h == rename["from"] else h for h in new_header]
        parsed, issues = parse_csv(SourceInput(table, _csv_bytes(new_header, [[r[i] for i in keep] for r in rows]),
                                               "synthetic", ns), limit)
        if parsed is None:
            raise EvalError(f"{case['id']}: {table} 입력 생성 실패 {[i.code for i in issues]}")
        assets.append(parsed)
    dropped = {(d["table"], d["header"]) for d in case["drop"]}
    mapping = copy.deepcopy(pkg.mapping)
    mapping["columns"] = [c for c in mapping["columns"]
                          if (c["target"]["table"], c["input"]["header"]) not in dropped]
    return build_request(core, "demo", assets, base_mapping=mapping)


# ---------------------------------------------------------------- 채점

def _refs(request: dict) -> tuple[dict, set, set]:
    by_table = {a["logical_table"]: a for a in request["assets"]}
    assets = {a["asset_id"] for a in request["assets"]}
    evidence = {c["evidence_id"] for a in request["assets"] for c in a["columns"]}
    return by_table, assets, evidence


@dataclass
class CaseScore:
    case_id: str
    kind: str
    held: bool
    candidates: int
    expected_headers: int
    detected_headers: int
    field_mappings: int
    correct_field_mappings: int
    extension_detected: bool | None
    negative_fp: bool | None
    invalid_refs: int
    dishonest_basis: int
    empty_batch: bool

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def score_case(case: dict, request: dict, batch: CandidateBatch | None) -> CaseScore:
    exp = case["expect"]
    by_table, asset_ids, evidence_ids = _refs(request)
    cands = list(batch.candidates) if batch is not None else []
    valid = []
    invalid = dishonest = 0
    for c in cands:
        ok = set(c.evidence_ids) <= evidence_ids
        if isinstance(c, ColumnMapping):
            ok = ok and c.input.asset_id in asset_ids
        if not ok:
            invalid += 1
            continue
        if not c.evidence_ids and c.basis != "hypothesis":
            dishonest += 1
        valid.append(c)

    def touches(table: str, header: str) -> bool:
        a = by_table.get(table)
        if a is None:
            return False
        ev = header_evidence_id(a["asset_id"], header)
        for c in valid:
            if isinstance(c, ColumnMapping) and c.input.asset_id == a["asset_id"] and c.input.header == header:
                return True
            if ev in c.evidence_ids:
                return True
        return False

    expected = {(f["table"], f["header"], f["field"]) for f in exp["fields"]}
    detected = sum(1 for (t, h, _) in expected if touches(t, h))
    table_of = {a["asset_id"]: t for t, a in by_table.items()}
    fms = [c for c in valid if isinstance(c, ColumnMapping) and hasattr(c.target, "field")]
    correct = sum(1 for c in fms if c.target.table == table_of.get(c.input.asset_id)
                  and (c.target.table, c.input.header, c.target.field) in expected)
    ext = None
    if exp["extension_headers"]:
        names = {c.name for c in valid if isinstance(c, AddProperty)}
        ext = all(any(isinstance(c, ColumnMapping) and hasattr(c.target, "extension_property")
                      and c.target.extension_property in names and c.input.header == e["header"]
                      and table_of.get(c.input.asset_id) == e["table"] for c in valid)
                  for e in exp["extension_headers"])
    unmapped = bool(expected or exp["extension_headers"])
    return CaseScore(case_id=case["id"], kind=case["kind"], held=batch is None, candidates=len(cands),
                     expected_headers=len(expected), detected_headers=detected, field_mappings=len(fms),
                     correct_field_mappings=correct, extension_detected=ext,
                     negative_fp=(len(cands) > 0) if exp["no_candidates"] else None,
                     invalid_refs=invalid, dishonest_basis=dishonest,
                     empty_batch=batch is not None and not cands and unmapped)


def _ratio(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def aggregate(scores: list[CaseScore], outcomes: list[ProviderOutcome], config: dict, model: str | None = None) -> dict:
    exp = sum(s.expected_headers for s in scores)
    fms = sum(s.field_mappings for s in scores)
    ext = [s for s in scores if s.extension_detected is not None]
    neg = [s for s in scores if s.negative_fp is not None]
    usage = [u for o in outcomes for u in o.usage]
    tokens_in = sum(u.get("input_tokens") or 0 for u in usage)
    tokens_out = sum(u.get("output_tokens") or 0 for u in usage)
    metrics = {
        "cases": len(scores),
        "detection_recall": _ratio(sum(s.detected_headers for s in scores), exp),
        "mapping_precision": _ratio(sum(s.correct_field_mappings for s in scores), fms),
        "extension_detection": _ratio(sum(1 for s in ext if s.extension_detected), len(ext)),
        "negative_fp_rate": _ratio(sum(1 for s in neg if s.negative_fp), len(neg)),
        "format_pass_rate": _ratio(sum(1 for s in scores if not s.held), len(scores)),
        "hold_rate": _ratio(sum(1 for s in scores if s.held), len(scores)),
        "empty_rate": _ratio(sum(1 for s in scores if s.empty_batch), len(scores)),
        "invalid_refs": sum(s.invalid_refs for s in scores),
        "dishonest_basis": sum(s.dishonest_basis for s in scores),
        "calls": sum(o.attempts for o in outcomes),
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "latency_ms": sum(u.get("latency_ms") or 0 for u in usage),
    }
    price = (config.get("price_per_mtok_usd") or {}).get(model or "")
    metrics["estimated_cost_usd"] = (round((tokens_in * price["input"] + tokens_out * price["output"]) / 1e6, 4)
                                     if price else None)
    th = config["thresholds"]
    metrics["meets_thresholds"] = (
        metrics["detection_recall"] is not None and metrics["detection_recall"] >= th["detection_recall_min"]
        and metrics["mapping_precision"] is not None and metrics["mapping_precision"] >= th["mapping_precision_min"]
        and metrics["negative_fp_rate"] is not None and metrics["negative_fp_rate"] <= th["negative_fp_rate_max"])
    return metrics


def max_calls(n_cases: int, max_attempts: int) -> int:
    return n_cases * max_attempts


def run_suite(provider_for, pkgs: list[IndustryPackage], core: CorePackage, split: str, config: dict | None = None,
              request_fn=None) -> dict:
    """정답 세트로 제공자를 채점한다.

    provider_for(pkg): 업종별 제공자(오프라인 픽스처는 업종마다 다르고, 실제 모델은 같은 객체를 돌려준다).
    request_fn은 시험용 주입(기본 providers.base.request_candidates)."""
    from foundry.providers.base import request_candidates

    if split not in SPLITS:
        raise EvalError(f"split은 {SPLITS} 중 하나")
    config = config or load_config()
    request_fn = request_fn or request_candidates
    report = {"suite": SUITE, "split": split, "provider": None, "model": None, "prompt_version": None,
              "thresholds": config["thresholds"], "packages": [], "cases": []}
    all_scores, all_outcomes = [], []
    golds = [(pkg, load_gold(pkg, config)) for pkg in pkgs]  # 낡은 정답이면 호출 전에 멈춘다
    for pkg, gold in golds:
        provider = provider_for(pkg)
        report.update(provider=provider.name, model=getattr(provider, "model", None),
                      prompt_version=getattr(provider, "prompt_version", None))
        scores, outcomes = [], []
        for case in (c for c in gold["cases"] if c["split"] == split):
            request, _ = materialize(pkg, core, gold, case)
            outcome = request_fn(provider, request)
            s = score_case(case, request, outcome.batch)
            scores.append(s)
            outcomes.append(outcome)
            report["cases"].append({**s.to_dict(), "attempts": outcome.attempts, "errors": outcome.errors})
        report["packages"].append({"package_id": pkg.package_id, "gold_approval": gold["approval"]["status"],
                                   "metrics": aggregate(scores, outcomes, config, report["model"])})
        all_scores += scores
        all_outcomes += outcomes
    report["overall"] = aggregate(all_scores, all_outcomes, config, report["model"])
    report["gold_approved"] = all(p["gold_approval"] == "approved" for p in report["packages"])
    return report
