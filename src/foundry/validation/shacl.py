"""SHACL Core 검증. 추론·JS·원격 가져오기·고급 기능을 끄고 실행한다."""
from __future__ import annotations

from pyshacl import validate
from rdflib import RDF, Graph
from rdflib.namespace import SH

from foundry.domain.model import Issue


def shacl_validate(facts: Graph, shapes: Graph) -> list[Issue]:
    conforms, results, _ = validate(
        facts, shacl_graph=shapes, inference="none", advanced=False, js=False,
        abort_on_first=False, allow_warnings=False, meta_shacl=False, do_owl_imports=False,
    )
    if conforms:
        return []
    issues = []
    for res in results.subjects(RDF.type, SH.ValidationResult):
        focus = results.value(res, SH.focusNode)
        path = results.value(res, SH.resultPath)
        shape = results.value(res, SH.sourceShape)
        comp = results.value(res, SH.sourceConstraintComponent)
        msg = results.value(res, SH.resultMessage)
        issues.append(Issue("shacl", str(comp).rsplit("#", 1)[-1],
                            f"focus={focus} path={path} shape={shape}: {msg}"))
    return sorted(issues, key=Issue.sort_key)
