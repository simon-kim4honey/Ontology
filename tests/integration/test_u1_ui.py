"""U1 인수: 토스 원칙 UI(문구·구조). 토스 브랜드 자산은 쓰지 않는다.

- 소스가 내는 모든 검증 오류·경고·HTTP 오류 코드에 쉬운 설명 문구가 있다(messages.json)
- 문구는 해요체로 끝난다
- 화면(단계)마다 핵심 행동(primary 버튼)은 하나다
- 토스 로고·전용 글꼴·이름을 쓰지 않고, 글꼴은 라이선스(OFL)와 함께 저장소에 둔다(외부 CDN 없음)
"""
import json
import re
import threading
import urllib.request
from html.parser import HTMLParser

import pytest

from foundry.domain.packages import load_core, load_index, load_industry
from foundry.web.server import make_server
from tests.conftest import ROOT

STATIC = ROOT / "src" / "foundry" / "web" / "static"
MESSAGES = json.loads((STATIC / "messages.json").read_text(encoding="utf-8"))
SHACL_COMPONENTS = {"MinCountConstraintComponent", "MaxCountConstraintComponent", "DatatypeConstraintComponent",
                    "ClassConstraintComponent", "NodeKindConstraintComponent"}  # 우리 셰이프가 쓰는 제약 종류


def source_codes() -> tuple[set[str], set[str], set[str]]:
    issues, warnings, errors = set(), set(), set()
    for p in (ROOT / "src").rglob("*.py"):
        s = p.read_text(encoding="utf-8")
        issues |= set(re.findall(r'Issue\("(?:input|approval|shacl|provenance|query)",\s*"([A-Z_]+)"', s))
        issues |= set(re.findall(r'(?:issue|_issue)\("([A-Z_]+)"', s))
        for pair in re.findall(r'code = "([A-Z][A-Z_]{3,})" if .* else "([A-Z][A-Z_]{3,})"', s):
            issues |= set(pair)
        warnings |= set(re.findall(r'"code":\s*"([a-z_]+)"', s))
        errors |= set(re.findall(r'status, code = \d+, "([a-z_]+)"', s))
    for q in load_core().questions.values():
        warnings |= {w["code"] for w in q.get("null_warnings", [])}
    errors |= {"integrity", "internal", "invalid"}  # error_body가 만드는 코드
    warnings -= errors
    return issues | SHACL_COMPONENTS, warnings, errors


def test_every_code_has_plain_language_text():
    issues, warnings, errors = source_codes()
    assert {"PK_MISSING", "MISSING_VALUE", "ORPHAN_FK", "UNMAPPED_TABLE"} <= issues  # 수집이 비어 있지 않은지
    assert not issues - set(MESSAGES["issues"]), sorted(issues - set(MESSAGES["issues"]))
    assert not warnings - set(MESSAGES["warnings"]), sorted(warnings - set(MESSAGES["warnings"]))
    assert not errors - set(MESSAGES["errors"]), sorted(errors - set(MESSAGES["errors"]))
    for code, t in MESSAGES["issues"].items():
        assert t["title"] and t["action"] and code not in t["title"], code
    assert set(MESSAGES["layers"]) == {"input", "approval", "shacl", "provenance", "query"}


def _texts():
    for t in MESSAGES["issues"].values():
        yield t["title"]
        yield t["action"]
    for group in ("warnings", "errors"):
        yield from MESSAGES[group].values()


def test_copy_uses_haeyo_style_and_plain_words():
    bad = [s for s in _texts() if not re.search(r"요[.)]?$", s)]
    assert not bad, bad
    jargon = ("SHACL", "SPARQL", "RDF", "IRI", "FK", "PK ", "트리플")
    assert not [s for s in _texts() if any(j in s for j in jargon)]


class _Buttons(HTMLParser):
    def __init__(self):
        super().__init__()
        self.section, self.primary = None, {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "section":
            self.section = a.get("id")
            self.primary[self.section] = 0
        if tag == "button" and "primary" in (a.get("class") or "").split() and self.section:
            self.primary[self.section] += 1


def test_one_primary_action_per_screen():
    p = _Buttons()
    p.feed((STATIC / "index.html").read_text(encoding="utf-8"))
    # U2: 탭은 데이터·그래프 두 개 + 더보기 화면들. 데이터 화면의 핵심 행동은 '데모로 RDF 만들기' 하나,
    # 그래프는 누르는 화면이라 핵심 버튼이 없다. 배포 화면의 핵심 버튼은 선택한 버전에 따라 만들어진다
    assert p.primary == {"tab-data": 1, "tab-graph": 0, "tab-review": 0, "tab-releases": 0, "tab-query": 1,
                         "tab-export": 0, "tab-project": 1}
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert js.count('class: "primary block"') == 1  # 배포·되돌리기 버튼 하나


def test_no_toss_brand_assets_and_font_license_present():
    for path in STATIC.iterdir():
        if path.suffix in {".html", ".css", ".js", ".json"}:
            text = path.read_text(encoding="utf-8").lower()
            for brand in ("toss", "토스", "tds-", "toss product sans"):
                assert brand not in text, (path.name, brand)
    assert (STATIC / "PretendardStdVariable.woff2").stat().st_size > 100_000
    lic = (STATIC / "OFL-Pretendard.txt").read_text(encoding="utf-8")
    assert "SIL Open Font License" in lic and "Pretendard" in lic
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert 'url("/static/PretendardStdVariable.woff2")' in css and "http" not in css


def test_messages_have_no_industry_specific_values():
    text = (STATIC / "messages.json").read_text(encoding="utf-8")
    for pid in load_index()["industries"]:
        assert pid not in text
        assert not any(v in text for v in ("Jacket", "M-FAB", "HEAT_NO", "L0001"))
    load_industry(load_index()["default_demo"])  # 패키지 목록이 유효한지


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    srv = make_server(tmp_path_factory.mktemp("store"), load_core(), port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_server_serves_messages_and_font_offline(base):
    with urllib.request.urlopen(base + "/static/messages.json") as r:
        assert r.headers["Content-Type"].startswith("application/json") and json.loads(r.read())["issues"]
    with urllib.request.urlopen(base + "/static/PretendardStdVariable.woff2") as r:
        assert r.headers["Content-Type"] == "font/woff2" and len(r.read()) > 100_000
    with urllib.request.urlopen(base + "/") as r:
        html = r.read().decode("utf-8")
        assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert "CSV를 넣으면 RDF로 바꿔 드려요" in html and "궁금한 것을 물어보세요" in html
