"""E1(T5): 증빙 자동화 체인. 릴리스 하나가 '어떤 원천·매핑·승인 후보로 어떻게 만들어졌고, 누가 왜 배포를
승인했는지'를 W3C PROV-O로 연결해 내보내고, 필수 증빙 완비율을 계산한다.

- 새 사실을 만들지 않는다. 릴리스 묶음(해시 확인)·검증 결과·후보·결정·배포 기록에 이미 있는 것만 옮긴다.
- 증빙 IRI는 데이터 기본 IRI 아래 prov/ 공간에 둔다(공통 어휘 IRI와 섞지 않음). 해시·상태 같은 값은
  별도 보조 어휘(fpx:)로 붙인다.
- 필수 증빙 완비율 = 필수 증빙이 모두 남은 승인 건 ÷ 전체 승인 건. 승인 건 = 이 릴리스로의 배포·되돌리기 기록
  + 이 릴리스에 들어간 승인 후보. 빠진 항목을 숨기지 않고 이름으로 보고한다.
"""
from __future__ import annotations

from urllib.parse import quote

from rdflib import RDF, RDFS, XSD, Graph, Literal, Namespace, URIRef

PROV = Namespace("http://www.w3.org/ns/prov#")
FPX = Namespace("https://example.org/ontology-foundry/prov-ext#")
ARTIFACTS = ("ontology.ttl", "shapes.ttl", "facts.ttl", "evidence.jsonl", "validation.json", "quality.json",
             "coverage.json", "mapping.json", "extension.json", "report.md")


def _lit(v) -> Literal:
    return Literal(str(v))


def build(ctx: dict, data_base: str) -> tuple[Graph, dict]:
    """ctx: project{id,mode}, release{id,run_id,parent_id,approval_state}, manifest, validation, quality,
    integrity_ok, events[{id,actor,action,from_id,to_id,reason,at}], proposals[{id,revision,kind,basis,
    run_id, evidence_ids, evidence_ok, decisions[{id,actor,action,at,note}], propose_meta{provider,model,
    prompt_version}}]."""
    proj, rel, man = ctx["project"], ctx["release"], ctx["manifest"]
    root = f"{data_base}prov/{quote(proj['mode'], safe='')}/{quote(proj['id'], safe='')}/"
    iri = lambda *parts: URIRef(root + "/".join(quote(str(p), safe="") for p in parts))  # noqa: E731
    g = Graph()
    g.bind("prov", PROV)
    g.bind("fpx", FPX)

    release, compile_run = iri("release", rel["id"]), iri("run", rel["run_id"])
    g.add((release, RDF.type, PROV.Entity))
    g.add((release, RDF.type, PROV.Collection))
    g.add((release, RDFS.label, Literal(f"릴리스 {rel['id']}", lang="ko")))
    g.add((release, FPX.approvalState, _lit(rel["approval_state"])))
    g.add((release, FPX.dataMode, _lit(proj["mode"])))
    g.add((release, FPX.inputHash, _lit(man["input_hash"])))
    g.add((release, PROV.wasGeneratedBy, compile_run))
    if rel["parent_id"]:
        g.add((release, PROV.wasDerivedFrom, iri("release", rel["parent_id"])))
    g.add((compile_run, RDF.type, PROV.Activity))
    g.add((compile_run, RDFS.label, Literal(f"컴파일·검증 {rel['run_id']}", lang="ko")))
    g.add((compile_run, FPX.compilerVersion, _lit(man["compiler_version"])))
    g.add((compile_run, PROV.wasAssociatedWith, iri("agent", "foundry-compiler", man["compiler_version"])))
    g.add((iri("agent", "foundry-compiler", man["compiler_version"]), RDF.type, PROV.SoftwareAgent))

    for s in man["sources"]:  # 원천 CSV(해시)
        e = iri("source", s["asset_id"])
        g.add((e, RDF.type, PROV.Entity))
        g.add((e, FPX.sha256, _lit(s["sha256"])))
        g.add((e, FPX.logicalTable, _lit(s["logical_table"])))
        g.add((e, FPX.keyNamespace, _lit(s["key_namespace"])))
        g.add((e, FPX.origin, _lit(s["origin"])))
        g.add((e, FPX.records, Literal(s["records"], datatype=XSD.integer)))
        g.add((compile_run, PROV.used, e))
    m = man["mapping"]
    mapping = iri("mapping", m["id"], m["version"])
    g.add((mapping, RDF.type, PROV.Entity))
    g.add((mapping, FPX.sha256, _lit(m["sha256"])))
    g.add((compile_run, PROV.used, mapping))
    if man.get("mapping_derived_from"):
        d = man["mapping_derived_from"]
        g.add((mapping, PROV.wasDerivedFrom, iri("mapping", d["mapping_id"], d["version"])))
    for p in man["packages"]:
        pkg = iri("package", p["id"], p["version"])
        g.add((pkg, RDF.type, PROV.Entity))
        g.add((pkg, FPX.sha256, _lit(p["content_sha256"])))
        g.add((compile_run, PROV.used, pkg))
    for name, sha in sorted(man["artifacts"].items()):  # 산출물(해시)
        if name not in ARTIFACTS:
            continue
        a = iri("release", rel["id"], name)
        g.add((a, RDF.type, PROV.Entity))
        g.add((a, FPX.sha256, _lit(sha)))
        g.add((a, PROV.wasGeneratedBy, compile_run))
        g.add((release, PROV.hadMember, a))
    v = ctx["validation"]
    g.add((release, FPX.validationStatus, _lit(v["status"])))
    if v.get("replay"):
        g.add((release, FPX.replayAccuracy, Literal(v["replay"]["accuracy"], datatype=XSD.decimal)))
        g.add((release, FPX.replayCases, Literal(v["replay"]["cases"], datatype=XSD.integer)))
    if ctx.get("quality"):
        g.add((release, FPX.qualityScore, Literal(ctx["quality"]["score"], datatype=XSD.decimal)))

    items = []
    for p in ctx["proposals"]:  # 승인 후보: 제안 실행(소프트웨어) → 후보 리비전 → 사람의 승인 결정 → 컴파일이 사용
        cand = iri("proposal", p["id"], p["revision"])
        prop_run = iri("run", p["run_id"])
        g.add((cand, RDF.type, PROV.Entity))
        g.add((cand, FPX.kind, _lit(p["kind"])))
        g.add((cand, FPX.basis, _lit(p["basis"])))
        for eid in p["evidence_ids"]:
            g.add((cand, FPX.evidenceId, _lit(eid)))
        g.add((cand, PROV.wasGeneratedBy, prop_run))
        g.add((compile_run, PROV.used, cand))
        g.add((prop_run, RDF.type, PROV.Activity))
        meta = p.get("propose_meta") or {}
        if meta.get("provider"):
            agent = iri("agent", meta["provider"], meta.get("model") or "none")
            g.add((agent, RDF.type, PROV.SoftwareAgent))
            g.add((agent, FPX.promptVersion, _lit(meta.get("prompt_version") or "")))
            g.add((prop_run, PROV.wasAssociatedWith, agent))
        approvals = [d for d in p["decisions"] if d["action"] == "approve"]
        for d in approvals:
            act = iri("decision", d["id"])
            g.add((act, RDF.type, PROV.Activity))
            g.add((act, RDFS.label, Literal(f"후보 승인 {p['id']}@{p['revision']}", lang="ko")))
            g.add((act, PROV.used, cand))
            g.add((act, PROV.wasAssociatedWith, iri("person", d["actor"])))
            g.add((iri("person", d["actor"]), RDF.type, PROV.Agent))
            g.add((act, PROV.endedAtTime, Literal(d["at"], datatype=XSD.dateTime)))
            if d.get("note"):
                g.add((act, RDFS.comment, _lit(d["note"])))
            g.add((cand, FPX.approvedBy, act))
        missing = []
        if not approvals:
            missing.append("승인 결정 기록")
        elif not all(d["actor"] and d["at"] for d in approvals):
            missing.append("승인자·시각")
        if not p["evidence_ids"]:
            missing.append("후보 근거")
        elif not p["evidence_ok"]:
            missing.append("근거 원본 확인")
        if not all(meta.get(k) for k in ("provider", "model", "prompt_version")):
            missing.append("제안 출처(제공자·모델·프롬프트 버전)")
        items.append({"kind": "proposal_approval", "id": f"{p['id']}@{p['revision']}", "missing": missing})

    for ev in ctx["events"]:  # 배포·되돌리기 결정
        act = iri("release-event", ev["id"])
        g.add((act, RDF.type, PROV.Activity))
        g.add((act, RDFS.label, Literal(f"{'배포' if ev['action'] == 'activate' else '되돌리기'} → {ev['to_id']}", lang="ko")))
        g.add((act, PROV.used, release))
        if ev["from_id"]:
            g.add((act, PROV.used, iri("release", ev["from_id"])))
        g.add((act, PROV.wasAssociatedWith, iri("person", ev["actor"])))
        g.add((iri("person", ev["actor"]), RDF.type, PROV.Agent))
        g.add((act, PROV.endedAtTime, Literal(ev["at"], datatype=XSD.dateTime)))
        g.add((act, RDFS.comment, _lit(ev["reason"])))
        g.add((act, FPX.action, _lit(ev["action"])))
        missing = [n for n, ok in (("배포자", ev["actor"]), ("사유", (ev["reason"] or "").strip()), ("시각", ev["at"]),
                                   ("묶음 해시 확인", ctx["integrity_ok"]),
                                   ("검증 통과", v["status"] == "validated"),
                                   ("원천 해시", man["sources"] and all(s["sha256"] for s in man["sources"])),
                                   ("매핑 해시", m.get("sha256"))) if not ok]
        items.append({"kind": "release_" + ev["action"], "id": f"event-{ev['id']}", "missing": missing})

    complete = sum(not i["missing"] for i in items)
    summary = {"release_id": rel["id"], "approvals_total": len(items), "complete": complete,
               "rate": round(complete / len(items), 4) if items else None, "items": items,
               "extras": {"quality": bool(ctx.get("quality")), "replay": bool(v.get("replay"))},
               "note": "필수 증빙 완비율 = 필수 증빙이 모두 남은 승인 건 ÷ 전체 승인 건(배포·되돌리기 + 승인 후보)"}
    return g, summary
