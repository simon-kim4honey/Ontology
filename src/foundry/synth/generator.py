"""시드·시나리오 버전 기반 합성 입력 생성기.

- normal: 패키지의 T0 수기 샘플을 그대로 사용(회귀 데이터셋).
- scale: 시드로 정상 데이터를 대량 생성(구조 검증·재현성용, 질의 기대값 없음).
- variant:<name>: T0 샘플에 한 가지 결함을 주입. 어느 층에서 실패해야 하는지는 테스트가 별도로 정한다.
"""
from __future__ import annotations

import copy
import csv
import io
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from foundry.compiler.compile import CompileOutput
from foundry.domain.model import Project, SourceInput
from foundry.domain.packages import CorePackage, IndustryPackage

SCENARIO_VERSION = "1"
VARIANTS = (
    "missing_pk", "duplicate_pk", "invalid_time", "orphan_fk", "unknown_vocabulary", "relation_reversed",
    "site_cross", "inspection_kind_typo", "evidence_removed", "demo_in_customer_mode",
)


@dataclass
class Scenario:
    scenario_id: str
    seed: int
    project: Project
    tables: dict[str, list[dict[str, str]]]
    headers: dict[str, list[str]]
    origin: str
    key_namespace: str
    mapping: dict
    coverage: dict | None
    regression_dataset: str | None
    tamper: Callable[[CompileOutput], None] | None = None
    notes: list[str] = field(default_factory=list)

    def csv_bytes(self, table: str) -> bytes:
        buf = io.StringIO(newline="")
        w = csv.DictWriter(buf, fieldnames=self.headers[table], lineterminator="\n")
        w.writeheader()
        w.writerows(self.tables[table])
        return buf.getvalue().encode("utf-8")

    def sources(self) -> list[SourceInput]:
        return [SourceInput(t, self.csv_bytes(t), self.origin, self.key_namespace) for t in sorted(self.tables)]


def _read_sample(pkg: IndustryPackage, sample: str) -> tuple[dict, dict]:
    tables, headers = {}, {}
    for t, path in pkg.sample_paths(sample).items():
        rows = list(csv.DictReader(io.StringIO(path.read_bytes().decode("utf-8-sig"), newline="")))
        tables[t] = rows
        with path.open(encoding="utf-8-sig", newline="") as f:
            headers[t] = next(csv.reader(f))
    return tables, headers


def generate(pkg: IndustryPackage, core: CorePackage, scenario: str, seed: int = 0, size: int = 200) -> Scenario:
    rng = random.Random(f"{pkg.package_id}|{scenario}|{seed}|v{SCENARIO_VERSION}")
    project = Project(pkg.package_id, pkg.manifest["project_mode"])
    sid = f"{pkg.package_id}/{scenario}@{SCENARIO_VERSION}#seed={seed}"
    if scenario == "scale":
        tables, headers = _scale(pkg, core, rng, size)
        return Scenario(sid, seed, project, tables, headers, pkg.manifest["origin"], f"{pkg.package_id}-scale",
                        copy.deepcopy(pkg.mapping), None, None)
    tables, headers = _read_sample(pkg, "t0")
    sc = Scenario(sid, seed, project, tables, headers, pkg.manifest["origin"], pkg.sample_key_namespace("t0"),
                  copy.deepcopy(pkg.mapping), pkg.coverage("t0"), f"{pkg.package_id}/t0")
    if scenario == "normal":
        return sc
    if not scenario.startswith("variant:") or scenario[8:] not in VARIANTS:
        raise ValueError(f"알 수 없는 시나리오 {scenario}")
    _VARIANT_FNS[scenario[8:]](sc, rng)
    return sc


def _scale(pkg: IndustryPackage, core: CorePackage, rng: random.Random, size: int) -> tuple[dict, dict]:
    gen = pkg.generator
    start = datetime.fromisoformat(gen["start"]).astimezone(timezone.utc)
    iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    t = {name: [] for name in ("products", "sites", "lots", "steps", "inspections", "defects")}
    t["products"] = [dict(p) for p in gen["products"]]
    t["sites"] = [dict(s) for s in gen["sites"]]
    counters = {s["site_id"]: 0 for s in gen["sites"]}
    for i in range(size):
        site = rng.choice(gen["sites"])["site_id"]
        counters[site] += 1
        lot = f"{counters[site]:03d}"
        produced = start + timedelta(minutes=30 * i + rng.randint(0, 29))
        t["lots"].append({"site_id": site, "lot_id": lot, "product_id": rng.choice(gen["products"])["product_id"],
                          "produced_at": iso(produced),
                          "inspection_required": rng.choices(["true", "false", "unknown"], [6, 2, 1])[0]})
        n_steps = rng.randint(1, len(gen["step_codes"]))
        for s in range(n_steps):
            t["steps"].append({"site_id": site, "lot_id": lot, "step_id": f"S{s + 1}",
                               "step_code": gen["step_codes"][s],
                               "started_at": iso(produced - timedelta(hours=n_steps - s))})
        if rng.random() < 0.7:
            t["inspections"].append({"site_id": site, "lot_id": lot, "inspection_id": "I1",
                                     "kind": gen["inspection_kind"], "inspected_at": iso(produced + timedelta(minutes=30))})
            for d in range(rng.choice([0, 0, 1, 2])):
                t["defects"].append({"site_id": site, "lot_id": lot, "inspection_id": "I1",
                                     "observation_id": f"D{d + 1}", "defect_code": rng.choice(gen["defect_codes"])})
    headers = {tb["name"]: [f["name"] for f in tb["fields"]] for tb in core.constraints["tables"]}
    return t, headers


# --- 변형 주입 -------------------------------------------------------------

def _missing_pk(sc: Scenario, rng: random.Random) -> None:
    row = rng.choice(sc.tables["lots"])
    row["lot_id"] = ""
    sc.notes.append(f"lots {row['site_id']}/<빈 lot_id>")


def _duplicate_pk(sc: Scenario, rng: random.Random) -> None:
    row = rng.choice(sc.tables["steps"])
    sc.tables["steps"].append(dict(row))
    sc.notes.append(f"steps {row['step_id']} 중복")


def _invalid_time(sc: Scenario, rng: random.Random) -> None:
    row = rng.choice(sc.tables["steps"])
    row["started_at"] = row["started_at"].replace("T", " ").rstrip("Z")  # 오프셋 없는 시각
    sc.notes.append(f"steps {row['step_id']} started_at={row['started_at']}")


def _orphan_fk(sc: Scenario, rng: random.Random) -> None:
    row = rng.choice(sc.tables["defects"])
    row["inspection_id"] = "I999"
    sc.notes.append("defects → 없는 검사 I999")


def _unknown_vocabulary(sc: Scenario, rng: random.Random) -> None:
    sc.mapping["columns"].append({"target": {"table": "lots", "field": "batch_color"},
                                  "input": {"header": "batch_color"}, "transform": "identity"})
    sc.headers["lots"].append("batch_color")
    for r in sc.tables["lots"]:
        r["batch_color"] = rng.choice(["RED", "BLUE"])
    sc.notes.append("계약에 없는 lots.batch_color 매핑")


def _relation_reversed(sc: Scenario, rng: random.Random) -> None:
    def tamper(out: CompileOutput) -> None:
        for_lot = next(p for p in sorted(set(out.facts.predicates())) if str(p).endswith("forLot"))
        pairs = sorted(out.facts.subject_objects(for_lot))
        s, o = pairs[rng.randrange(len(pairs))]
        out.facts.remove((s, for_lot, o))
        out.facts.add((o, for_lot, s))  # 방향 반전: 로트 → 공정/검사
        for e in out.evidence:  # 근거도 일관되게 옮겨 출처 층이 아닌 구조 층에서 잡히게 한다
            if e["subject"] == str(s) and e["predicate"] == str(for_lot) and e["object"] == o.n3():
                e["subject"], e["object"] = str(o), s.n3()
    sc.tamper = tamper
    sc.notes.append("forLot 방향 반전(그래프 변조)")


def _site_cross(sc: Scenario, rng: random.Random) -> None:
    for t in ("inspections", "defects"):
        for r in sc.tables[t]:
            if (r["site_id"], r["lot_id"]) == ("A", "001"):
                r["site_id"] = "B"
    sc.notes.append("A/001 검사·불량을 B/001로 교차")


def _inspection_kind_typo(sc: Scenario, rng: random.Random) -> None:
    row = rng.choice(sc.tables["inspections"])
    row["kind"] = "FINA1"
    sc.notes.append("검사 유형 FINAL → FINA1")


def _evidence_removed(sc: Scenario, rng: random.Random) -> None:
    def tamper(out: CompileOutput) -> None:
        out.evidence.pop(rng.randrange(len(out.evidence)))
    sc.tamper = tamper
    sc.notes.append("근거 1건 제거(산출 변조)")


def _demo_in_customer_mode(sc: Scenario, rng: random.Random) -> None:
    sc.project = Project(sc.project.project_id, "customer")
    sc.notes.append("합성 입력을 customer 프로젝트에 투입")


_VARIANT_FNS = {
    "missing_pk": _missing_pk, "duplicate_pk": _duplicate_pk, "invalid_time": _invalid_time,
    "orphan_fk": _orphan_fk, "unknown_vocabulary": _unknown_vocabulary, "relation_reversed": _relation_reversed,
    "site_cross": _site_cross, "inspection_kind_typo": _inspection_kind_typo,
    "evidence_removed": _evidence_removed, "demo_in_customer_mode": _demo_in_customer_mode,
}
