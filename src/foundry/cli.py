"""로컬 명령. 외부 API·MCP·인증 키 없이 동작한다.

  python -m foundry demo [--industry <패키지>] [--scenario normal] [--seed 0] [--out out]
  python -m foundry generate --scenario scale --seed 1 --out DIR
  python -m foundry question RUN_DIR Q1 site_id=A lot_id=001
  python -m foundry evidence RUN_DIR EVIDENCE_ID
  python -m foundry review-demo [--store out/store]   (T2: 후보 검토→확장 컴파일→영향→활성화·복구)
  python -m foundry serve [--store out/store] [--port 8765] [--provider-config cfg.json]   (T3·T4)
  python -m foundry mcp [--store out/store]   (T4: 읽기 전용 제품 MCP, stdio)
  python -m foundry eval-gold [--industry <패키지>] [--check]   (T5: 품질 평가 정답 생성·확인)
  python -m foundry eval-providers [--split holdout] [--provider-config cfg.json] [--out report.json]   (T5)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from foundry.domain.packages import load_core, load_index, load_industry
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
                          extra_packages=extra, tamper=sc.tamper, expectation_files=sc.expectation_files)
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
                            bundle["manifest"]["run_id"], coverage,
                            tables={s["logical_table"] for s in bundle["manifest"]["sources"]})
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


def cmd_review_demo(args) -> int:
    """T2 관통 시연. 승인자는 개발 설정의 로컬 사용자이며, 승인 대상은 근거 있는 source_observed 후보뿐이다."""
    from foundry.providers.offline import OfflineFixtureProvider
    from foundry.releases.service import DEV_ACTOR, FoundryService

    core, pkg = load_core(), load_industry(args.industry)
    svc = FoundryService(Path(args.store), core)
    pid = svc.create_project(f"{pkg.package_id} review demo", pkg.manifest["project_mode"])["id"]

    def sources(sample: str) -> list[str]:
        return [svc.add_source(pid, t, pkg.sample_key_namespace(sample), p.read_bytes(), pkg.manifest["origin"])["id"]
                for t, p in sorted(pkg.sample_paths(sample).items())]

    def compile_(sample: str, revs: list) -> dict:
        return svc.compile(pid, sources(sample), pkg.mapping, revs, coverage=pkg.coverage(sample),
                           regression_dataset=pkg.regression_datasets(sample),
                           expectation_files=pkg.expectation_files(sample))

    plan = pkg.manifest["review_demo"]
    base = compile_(plan["base_sample"], [])
    svc.activate(pid, base["release_id"], None, DEV_ACTOR, "기준 릴리스")
    prov = OfflineFixtureProvider(pkg.root / pkg.manifest["proposal_fixture"])
    proposed = svc.propose(pid, sources(plan["extension_sample"]), prov)
    review, revs = [], []
    for prop_id in proposed["proposal_ids"]:
        p = svc.get_proposal(pid, prop_id)
        if p["state"] == "proposed" and p["basis"] == "source_observed" and p["payload"]["evidence_ids"]:
            svc.decide(pid, prop_id, p["revision"], "approve", DEV_ACTOR, "review-demo 데모 승인")
            revs.append((prop_id, p["revision"]))
        review.append({"id": prop_id, "kind": p["kind"], "basis": p["basis"],
                       "state": svc.get_proposal(pid, prop_id)["state"]})
    ext = compile_(plan["extension_sample"], revs)
    release = svc.get_release(pid, ext["release_id"]) if ext["release_id"] else None
    if ext["release_id"]:
        svc.activate(pid, ext["release_id"], base["release_id"], DEV_ACTOR, "확장 배포")
    _print({"store": str(svc.root), "project": pid, "base_release": base["release_id"], "proposals": review,
            "extension_run": {k: ext[k] for k in ("run_id", "status", "release_id")},
            "impact": release["impact"] if release else None,
            "active_release": svc.get_project(pid)["active_release_id"],
            "release_dir": str((svc.root / svc._release(pid, ext["release_id"])["manifest_ref"]).parent)
            if ext["release_id"] else None})
    return 0 if ext["status"] == "validated" else 2


def cmd_serve(args) -> int:
    from foundry.web.server import make_server

    from foundry.providers.models import ProviderConfig

    provider = ProviderConfig.load(Path(args.provider_config) if args.provider_config else None)
    server = make_server(Path(args.store), load_core(), args.host, args.port, provider)
    host, port = server.server_address[:2]
    print(f"http://{host}:{port}/  (루프백 전용 개발 인스턴스, Ctrl+C로 종료)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def cmd_mcp(args) -> int:
    from foundry.mcp_server import run_stdio  # mcp는 선택 의존성: 이 명령에서만 불러온다

    run_stdio(Path(args.store), load_core())
    return 0


def cmd_eval_gold(args) -> int:
    """정답 파일을 패키지 매핑·샘플에서 다시 만든다. 내용이 같으면 승인 상태를 유지하고, 바뀌면 draft로 돌린다."""
    from foundry.evals.quality import build_gold, gold_path

    stale = 0
    for pid in ([args.industry] if args.industry else load_index()["industries"]):
        pkg = load_industry(pid)
        gold, path = build_gold(pkg), gold_path(pkg)
        old = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
        same = old is not None and {k: v for k, v in old.items() if k != "approval"} == \
            {k: v for k, v in gold.items() if k != "approval"}
        if same:
            print(f"{pid}: 최신(승인 상태 {old['approval']['status']})")
            continue
        stale += 1
        if args.check:
            print(f"{pid}: 정답 파일이 없거나 낡음")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(gold, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"{pid}: {path} 생성(draft, 사람 검토·승인 필요)")
    return 1 if (args.check and stale) else 0


def cmd_eval_providers(args) -> int:
    import os

    from foundry.evals.quality import EvalError, load_config, load_gold, max_calls, run_suite
    from foundry.providers.base import MAX_ATTEMPTS
    from foundry.providers.models import ProviderConfig, make_provider

    config = load_config()
    cfg = ProviderConfig.load(Path(args.provider_config) if args.provider_config else None)
    pkgs = [load_industry(p) for p in ([args.industry] if args.industry else load_index()["industries"])]
    try:
        n = sum(1 for p in pkgs for c in load_gold(p, config)["cases"] if c["split"] == args.split)
    except EvalError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 2
    if cfg.provider != "offline":
        live = {s.strip() for s in os.environ.get("FOUNDRY_LIVE_PROVIDERS", "").split(",") if s.strip()}
        print(f"외부 제공자 {cfg.provider}({cfg.model or '기본 모델'}): 사례 {n}개, 최대 호출 {max_calls(n, MAX_ATTEMPTS)}회(유료)")
        if cfg.provider not in live:
            print(f"FOUNDRY_LIVE_PROVIDERS에 {cfg.provider}가 없어 호출하지 않습니다.", file=sys.stderr)
            return 3
        shared = make_provider(cfg)

        def provider_for(pkg):
            return shared
    else:
        def provider_for(pkg):
            return make_provider(cfg, pkg.root / "proposals" / "offline-fixture.json")
    try:
        report = run_suite(provider_for, pkgs, load_core(), args.split, config)
    except EvalError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 2
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    o = report["overall"]
    print(f"{report['provider']} {report['model']} [{args.split}] 재현율 {o['detection_recall']} 정밀도 "
          f"{o['mapping_precision']} 확장 {o['extension_detection']} 오탐 {o['negative_fp_rate']} 보류 {o['hold_rate']} "
          f"빈응답 {o['empty_rate']} 호출 {o['calls']} 기준충족 {o['meets_thresholds']}"
          + ("" if report["gold_approved"] else " (정답 미승인: 참고용)"))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="foundry", description="온톨로지 파운드리 오프라인 명령")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("demo", cmd_demo), ("generate", cmd_generate)):
        p = sub.add_parser(name)
        p.add_argument("--industry", default=None, help="업종 패키지 ID(기본: packages/index.json default_demo)")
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
    p = sub.add_parser("review-demo")
    p.add_argument("--industry", default=None, help="업종 패키지 ID(기본: packages/index.json default_demo)")
    p.add_argument("--store", default="out/store")
    p.set_defaults(fn=cmd_review_demo)
    p = sub.add_parser("serve")
    p.add_argument("--store", default="out/store")
    p.add_argument("--host", default="127.0.0.1", help="루프백만 허용")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--provider-config", default=None,
                   help="후보 제공자 설정 JSON(provider: offline|claude|cloudflare). 기본은 오프라인 픽스처")
    p.set_defaults(fn=cmd_serve)
    p = sub.add_parser("mcp", help="읽기 전용 제품 MCP 서버(stdio). mcp 패키지 필요")
    p.add_argument("--store", default="out/store")
    p.set_defaults(fn=cmd_mcp)
    p = sub.add_parser("eval-gold", help="T5 품질 평가 정답 생성(모델 호출 없음)")
    p.add_argument("--industry", default="", help="업종 패키지 ID(기본: 전체)")
    p.add_argument("--check", action="store_true", help="쓰지 않고 낡았는지만 확인")
    p.set_defaults(fn=cmd_eval_gold)
    p = sub.add_parser("eval-providers", help="T5 제공자 후보 품질 채점(기본 오프라인)")
    p.add_argument("--industry", default="", help="업종 패키지 ID(기본: 전체)")
    p.add_argument("--split", default="holdout", choices=["dev", "holdout"])
    p.add_argument("--provider-config", default=None)
    p.add_argument("--out", default=None)
    p.set_defaults(fn=cmd_eval_providers)
    args = ap.parse_args(argv)
    if getattr(args, "industry", "unset") is None:
        args.industry = load_index()["default_demo"]
    return args.fn(args)
