"""로컬 명령. 외부 API·MCP·인증 키 없이 동작한다.

  python -m foundry demo [--industry apparel-demo] [--scenario normal] [--seed 0] [--out out]
  python -m foundry generate --scenario scale --seed 1 --out DIR
  python -m foundry question RUN_DIR Q1 site_id=A lot_id=001
  python -m foundry evidence RUN_DIR EVIDENCE_ID
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from foundry.domain.packages import load_core, load_industry
from foundry.pipeline import DEFAULT_DATA_BASE, run_pipeline, write_run
from foundry.questions.runner import QuestionInputError, QuestionRunner
from foundry.releases.bundle import get_evidence, load_bundle
from foundry.synth.generator import generate


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def cmd_demo(args) -> int:
    core = load_core()
    pkg = load_industry(args.industry)
    sc = generate(pkg, core, args.scenario, args.seed, args.size)
    extra = [{"id": pkg.package_id, "version": pkg.manifest["version"], "content_sha256": pkg.content_sha256}]
    result = run_pipeline(sc.project, sc.sources(), sc.mapping, core, coverage=sc.coverage,
                          regression_dataset=sc.regression_dataset, data_base=args.data_base,
                          extra_packages=extra, tamper=sc.tamper)
    run_dir = write_run(result, Path(args.out), core, sc.coverage, extra)
    summary = {
        "scenario": sc.scenario_id, "notes": sc.notes, "status": result.status, "run_dir": str(run_dir),
        "layers": {k: ("skipped" if not v["ran"] else ("ok" if v["ok"] else f"{len(v['issues'])} issue(s)"))
                   for k, v in result.validation["layers"].items()},
        "questions": [{"case": r["case_id"], "passed": r["passed"]} for r in result.question_results],
    }
    _print(summary)
    return 0 if result.status == "validated" else 2


def cmd_generate(args) -> int:
    core = load_core()
    sc = generate(load_industry(args.industry), core, args.scenario, args.seed, args.size)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for t in sorted(sc.tables):
        (out / f"{t}.csv").write_bytes(sc.csv_bytes(t))
    _print({"scenario": sc.scenario_id, "out": str(out), "rows": {t: len(r) for t, r in sorted(sc.tables.items())},
            "notes": sc.notes})
    return 0


def cmd_question(args) -> int:
    core = load_core()
    bundle = load_bundle(Path(args.run_dir))
    if bundle["manifest"]["status"] != "validated":
        print("검증되지 않은 실행은 질의할 수 없습니다", file=sys.stderr)
        return 2
    cov_path = Path(args.run_dir) / "coverage.json"
    coverage = json.loads(cov_path.read_text(encoding="utf-8")) if cov_path.exists() else None
    runner = QuestionRunner(core, bundle["graphs"]["facts.ttl"], bundle["evidence"],
                            bundle["manifest"]["run_id"], coverage)
    params = dict(p.split("=", 1) for p in args.params)
    try:
        _print(runner.run(args.question_id, params))
    except QuestionInputError as e:
        print(f"입력 오류: {e}", file=sys.stderr)
        return 2
    return 0


def cmd_evidence(args) -> int:
    try:
        _print(get_evidence(Path(args.run_dir), args.evidence_id))
    except KeyError:
        print(f"근거 없음: {args.evidence_id}", file=sys.stderr)
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="foundry", description="온톨로지 파운드리 오프라인 명령")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("demo", cmd_demo), ("generate", cmd_generate)):
        p = sub.add_parser(name)
        p.add_argument("--industry", default="apparel-demo")
        p.add_argument("--scenario", default="normal" if name == "demo" else "scale")
        p.add_argument("--seed", type=int, default=0)
        p.add_argument("--size", type=int, default=200, help="scale 시나리오 로트 수")
        p.add_argument("--out", default="out" if name == "demo" else "out/generated")
        if name == "demo":
            p.add_argument("--data-base", default=DEFAULT_DATA_BASE)
        p.set_defaults(fn=fn)
    p = sub.add_parser("question")
    p.add_argument("run_dir")
    p.add_argument("question_id")
    p.add_argument("params", nargs="*", help="name=value")
    p.set_defaults(fn=cmd_question)
    p = sub.add_parser("evidence")
    p.add_argument("run_dir")
    p.add_argument("evidence_id")
    p.set_defaults(fn=cmd_evidence)
    args = ap.parse_args(argv)
    return args.fn(args)
