"""실행 산출물 묶음. 임시 디렉터리에 쓴 뒤 원자적으로 이동하며 기존 결과를 덮어쓰지 않는다.

T1 범위: 로컬 파일 산출물만. SQLite·활성 포인터·승인은 T2 이후.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path

from rdflib import Graph

from foundry.ingest.csv_input import read_record

GRAPH_FILES = ("ontology.ttl", "shapes.ttl", "facts.ttl")


class BundleIntegrityError(RuntimeError):
    pass


def canonical_nt(graph: Graph) -> bytes:
    """정렬된 N-Triples. 직렬화 순서·생성 시각과 무관한 정규 표현(빈 노드 없음 전제)."""
    lines = {ln.strip() for ln in graph.serialize(format="nt").splitlines() if ln.strip()}
    if any("_:" in ln for ln in lines):
        raise ValueError("빈 노드가 있는 그래프는 정규 해시 대상이 아님")
    return ("\n".join(sorted(lines)) + "\n").encode("utf-8")


def graph_sha256(graph: Graph) -> str:
    return hashlib.sha256(canonical_nt(graph)).hexdigest()


def dumps(obj) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def write_bundle(out_root: Path, project_id: str, run_id: str, files: dict[str, bytes], graphs: dict[str, Graph],
                 sources: dict[str, bytes], build_manifest) -> Path:
    runs = out_root / project_id / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    tmp = runs / f".tmp-{uuid.uuid4().hex}"
    tmp.mkdir()
    try:
        artifacts = {}
        for name, g in sorted(graphs.items()):
            (tmp / name).write_bytes(g.serialize(format="turtle").encode("utf-8"))
            artifacts[name] = {"graph_sha256": graph_sha256(g), "triples": len(g)}
        for name, data in sorted(files.items()):
            (tmp / name).write_bytes(data)
            artifacts[name] = {"sha256": hashlib.sha256(data).hexdigest()}
        (tmp / "sources").mkdir()
        for asset_id, data in sorted(sources.items()):
            (tmp / "sources" / f"{asset_id}.csv").write_bytes(data)
        (tmp / "manifest.json").write_bytes(dumps(build_manifest(artifacts)))
        final = runs / run_id
        n = 1
        while final.exists():  # 이전 결과는 덮어쓰지 않는다
            n += 1
            final = runs / f"{run_id}-{n}"
        os.replace(tmp, final)
        return final
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def load_bundle(run_dir: Path) -> dict:
    """매니페스트의 산출물 해시를 검증하고 그래프·근거를 읽는다."""
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    graphs = {}
    for name, meta in manifest["artifacts"].items():
        path = run_dir / name
        if name in GRAPH_FILES:
            g = Graph().parse(path, format="turtle")
            if graph_sha256(g) != meta["graph_sha256"]:
                raise BundleIntegrityError(f"{name} 그래프 해시 불일치")
            graphs[name] = g
        elif hashlib.sha256(path.read_bytes()).hexdigest() != meta["sha256"]:
            raise BundleIntegrityError(f"{name} 해시 불일치")
    for src in manifest["sources"]:
        data = (run_dir / "sources" / f"{src['asset_id']}.csv").read_bytes()
        if hashlib.sha256(data).hexdigest() != src["sha256"]:
            raise BundleIntegrityError(f"원천 {src['asset_id']} 해시 불일치")
    evidence = []
    if (run_dir / "evidence.jsonl").exists():
        evidence = [json.loads(ln) for ln in (run_dir / "evidence.jsonl").read_text(encoding="utf-8").splitlines() if ln]
    return {"manifest": manifest, "graphs": graphs, "evidence": evidence}


def get_evidence(run_dir: Path, evidence_id: str) -> dict:
    """근거 조회: 기록 + 보관 원본의 해시 재검증 + 해당 레코드·열 값."""
    for ln in (run_dir / "evidence.jsonl").read_text(encoding="utf-8").splitlines():
        rec = json.loads(ln)
        if rec["id"] == evidence_id:
            break
    else:
        raise KeyError(evidence_id)
    data = (run_dir / "sources" / f"{rec['asset_id']}.csv").read_bytes()
    if hashlib.sha256(data).hexdigest() != rec["content_sha256"]:
        raise BundleIntegrityError(f"원천 {rec['asset_id']} 해시 불일치")
    row = read_record(data, rec["locator"]["record_index"])
    return {**rec, "source_values": {c: row[c] for c in rec["locator"]["columns"]}}
