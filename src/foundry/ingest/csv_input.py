"""CSV 원천 읽기. 모든 값은 문자열이며 선행 0과 공백을 보존한다(공백 제거는 매핑의 명시적 연산)."""
from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import dataclass, field

from foundry.domain.model import Issue, SourceInput


@dataclass
class ParsedTable:
    asset_id: str
    logical_table: str
    sha256: str
    origin: str
    key_namespace: str
    data: bytes
    headers: list[str]
    records: list[dict[str, str]] = field(default_factory=list)  # record_index = 위치 + 1


def asset_id_for(logical_table: str, sha256: str) -> str:
    return f"{logical_table}-{sha256[:12]}"


def parse_csv(src: SourceInput, max_file_bytes: int) -> tuple[ParsedTable | None, list[Issue]]:
    sha = hashlib.sha256(src.data).hexdigest()
    aid = asset_id_for(src.logical_table, sha)

    def issue(code: str, msg: str, **kw) -> Issue:
        return Issue("input", code, msg, table=src.logical_table, asset_id=aid, **kw)

    if len(src.data) > max_file_bytes:
        return None, [issue("FILE_TOO_LARGE", f"{len(src.data)} bytes > {max_file_bytes}")]
    try:
        text = src.data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        return None, [issue("ENCODING", f"UTF-8이 아님: {e.reason}")]
    rows = list(csv.reader(io.StringIO(text, newline="")))
    if not rows:
        return None, [issue("EMPTY_FILE", "헤더가 없음")]
    headers = rows[0]
    issues: list[Issue] = []
    seen: set[str] = set()
    for h in headers:
        if h == "":
            issues.append(issue("EMPTY_HEADER", "빈 헤더"))
        elif h in seen:
            issues.append(issue("DUPLICATE_HEADER", f"중복 헤더 {h!r}", column=h))
        seen.add(h)
    table = ParsedTable(aid, src.logical_table, sha, src.origin, src.key_namespace, src.data, headers)
    for i, row in enumerate(rows[1:], start=1):
        if len(row) != len(headers):
            issues.append(issue("ROW_WIDTH", f"열 수 {len(row)} != 헤더 {len(headers)}", record_index=i))
            continue
        table.records.append(dict(zip(headers, row)))
    return table, issues


def read_record(data: bytes, record_index: int) -> dict[str, str]:
    """근거 조회용: 저장된 원본에서 record_index(헤더 뒤 첫 레코드=1)를 다시 읽는다."""
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline="")))
    if record_index < 1 or record_index >= len(rows):
        raise IndexError(record_index)
    return dict(zip(rows[0], rows[record_index]))
