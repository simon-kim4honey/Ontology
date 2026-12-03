"""엄격한 후보 계약(docs/IMPLEMENTATION.md §3).

모델 호출과 수동 입력 모두 이 모델로 검증한다. 미지 필드는 거부한다(extra=forbid, strict).
후보는 데이터일 뿐이며 코드·SPARQL·Turtle·실행 가능한 표현식·배포 명령으로 해석하지 않는다:
이름은 안전한 로컬 식별자 패턴만, 변환은 허용 목록만, 자유 텍스트(reason, blocking_question)는
저장·표시만 한다. 절대 IRI는 후보가 아니라 패키지·검증된 네임스페이스에서 해석한다.

`schemas/candidate.schema.json`은 이 모델에서 생성해 고정한 파일이며 테스트가 일치를 확인한다.
"""
from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

CLASS_NAME = r"^[A-Z][A-Za-z0-9]{0,63}$"
PROP_NAME = r"^[a-z][A-Za-z0-9]{0,63}$"
FIELD_NAME = r"^[a-z][a-z0-9_]{0,63}$"
ID = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"

ClassName = Annotated[str, Field(pattern=CLASS_NAME)]
PropName = Annotated[str, Field(pattern=PROP_NAME)]
FieldName = Annotated[str, Field(pattern=FIELD_NAME)]
RefId = Annotated[str, Field(pattern=ID)]
Datatype = Literal["xsd:string", "xsd:boolean", "xsd:dateTime"]
Basis = Literal["source_observed", "reviewer_confirmed", "hypothesis"]
Transform = Literal["identity", "trim", "parse_iso_datetime", "enum_lookup"]

SCHEMA_VERSION = "1"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class _Common(_Strict):
    schema_version: Literal["1"]
    evidence_ids: list[RefId] = Field(max_length=32)
    basis: Basis
    reason: str = Field(min_length=1, max_length=2000)
    blocking_question: str | None = Field(default=..., max_length=1000)

    @model_validator(mode="after")
    def _evidence_unique(self):
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("evidence_ids 중복")
        return self


class CoreTarget(_Strict):
    table: FieldName
    field: FieldName


class ExtensionTarget(_Strict):
    table: FieldName
    extension_property: PropName


class SourceInputRef(_Strict):
    asset_id: RefId
    header: str = Field(min_length=1, max_length=256)


class ColumnMapping(_Common):
    kind: Literal["column_mapping"]
    target: Union[CoreTarget, ExtensionTarget]
    input: SourceInputRef
    transform: Transform
    enum_table: Annotated[str, Field(pattern=FIELD_NAME)] | None = None

    @model_validator(mode="after")
    def _enum_table(self):
        if (self.transform == "enum_lookup") != (self.enum_table is not None):
            raise ValueError("enum_table은 transform=enum_lookup일 때만, 그리고 반드시 지정")
        return self


class AddClass(_Common):
    kind: Literal["add_class"]
    name: ClassName
    label_ko: str = Field(min_length=1, max_length=200)
    subclass_of: ClassName | None = None


class AddProperty(_Common):
    kind: Literal["add_property"]
    name: PropName
    label_ko: str = Field(min_length=1, max_length=200)
    domain: list[ClassName] = Field(min_length=1, max_length=16)
    range: ClassName | None = None
    datatype: Datatype | None = None

    @model_validator(mode="after")
    def _range_xor_datatype(self):
        if (self.range is None) == (self.datatype is None):
            raise ValueError("range(객체 클래스)와 datatype(리터럴 타입) 중 정확히 하나")
        if len(set(self.domain)) != len(self.domain):
            raise ValueError("domain 중복")
        return self


class AddShape(_Common):
    kind: Literal["add_shape"]
    target_class: ClassName
    property: PropName
    min_count: int = Field(ge=0, le=1000)
    max_count: int | None = Field(default=..., ge=1, le=1000)
    datatype: Datatype | None = None
    node_class: ClassName | None = None

    @model_validator(mode="after")
    def _consistent(self):
        if self.max_count is not None and self.min_count > self.max_count:
            raise ValueError("불가능한 카디널리티 min_count > max_count")
        if self.datatype is not None and self.node_class is not None:
            raise ValueError("datatype과 node_class는 동시에 지정할 수 없음")
        return self


Candidate = Annotated[Union[ColumnMapping, AddClass, AddProperty, AddShape], Field(discriminator="kind")]


class CandidateBatch(_Strict):
    schema_version: Literal["1"]
    candidates: list[Candidate] = Field(max_length=500)


_CANDIDATE = TypeAdapter(Candidate)


class CandidateError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def _messages(e: ValidationError) -> list[str]:
    return [f"{'/'.join(map(str, err['loc'])) or '<root>'}: {err['msg']}" for err in e.errors()]


def parse_candidate(obj: object) -> ColumnMapping | AddClass | AddProperty | AddShape:
    try:
        return _CANDIDATE.validate_python(obj)
    except ValidationError as e:
        raise CandidateError(_messages(e)) from None


def parse_batch(obj: object) -> CandidateBatch:
    try:
        return CandidateBatch.model_validate(obj)
    except ValidationError as e:
        raise CandidateError(_messages(e)) from None


def to_payload(c: BaseModel) -> dict:
    """저장용 정규 JSON 값(기본값 포함, 키 순서 무관)."""
    return c.model_dump(mode="json")


def json_schema() -> dict:
    schema = TypeAdapter(CandidateBatch).json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = "https://ontology-foundry.local/schemas/candidate.schema.json"
    return schema
