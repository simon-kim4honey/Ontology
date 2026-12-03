"""T4 실제 모델 계약 테스트(유료 호출). 기본으로 건너뛴다.

실행 조건: FOUNDRY_LIVE_PROVIDERS에 제공자 이름(claude, cloudflare; 쉼표 구분)을 넣고 해당 키가 있을 때만.
  FOUNDRY_LIVE_PROVIDERS=claude ANTHROPIC_API_KEY=... python -m pytest -q tests/live
입력은 승인된 합성 데모(방산 base 샘플)의 헤더·통계 요청뿐이며 개인정보·원본 행 값은 없다.
제공자당 최대 2회(재시도 1회) 호출한다. 계약: 결과는 엄격 스키마를 통과한 후보이거나 '수동 검토' 보류이며,
어느 경우에도 예외로 끝나지 않고 사용량만 기록되며 사실 그래프는 바뀌지 않는다(후보는 검토 상태로만 들어간다).
모델 품질(어떤 후보를 내는가)은 이 테스트의 합격 기준이 아니다.
"""
import json
import os

import pytest

from foundry.domain.packages import load_core, load_industry
from foundry.providers.models import ProviderConfig, make_provider
from foundry.releases.service import FoundryService

LIVE = {p.strip() for p in os.environ.get("FOUNDRY_LIVE_PROVIDERS", "").split(",") if p.strip()}
KEYS = {"claude": "ANTHROPIC_API_KEY", "cloudflare": "CLOUDFLARE_API_TOKEN"}


@pytest.mark.parametrize("provider", ["claude", "cloudflare"])
def test_live_provider_contract(provider, tmp_path):
    if provider not in LIVE:
        pytest.skip(f"FOUNDRY_LIVE_PROVIDERS에 {provider} 없음(유료 호출은 명시적으로만)")
    if not os.environ.get(KEYS[provider]):
        pytest.skip(f"{KEYS[provider]} 없음")
    core, pkg = load_core(), load_industry("defense-demo")
    assert pkg.manifest["origin"] == "synthetic" and pkg.manifest["project_mode"] == "demo"
    svc = FoundryService(tmp_path, core)
    p = svc.create_project("live-contract", "demo")["id"]
    ns = pkg.sample_key_namespace("base")
    ids = [svc.add_source(p, t, ns, path.read_bytes(), "synthetic")["id"]
           for t, path in sorted(pkg.sample_paths("base").items())]
    prov = make_provider(ProviderConfig(provider=provider, timeout_s=180, max_tokens=8000))
    out = svc.propose(p, ids, prov, base_mapping=pkg.mapping)
    meta = svc.get_run(p, out["run_id"])["meta"]
    print(json.dumps({"status": out["status"], "attempts": meta["attempts"], "errors": meta["provider_errors"],
                      "usage": meta["usage"], "proposals": len(out["proposal_ids"])}, ensure_ascii=False))
    assert out["status"] in {"validated", "failed"}
    assert 1 <= meta["attempts"] <= 2 and len(meta["usage"]) == meta["attempts"]
    assert out["needs_manual_review"] == (out["status"] == "failed")
    for pid in out["proposal_ids"]:  # 들어온 후보는 모두 엄격 검증을 통과했고 검토 상태로만 존재
        assert svc.get_proposal(p, pid)["state"] in {"proposed", "needs_answer", "rejected"}
    assert svc.list_releases(p) == []
