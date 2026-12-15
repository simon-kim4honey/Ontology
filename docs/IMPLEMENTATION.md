# 온톨로지 파운드리 v0.1 — 구현 기준

2026-12-02 · 착수용 명세이며 작동하는 제품 코드가 아니다. 사용자 첨부의 제조 AX·범용 코어·합성데이터 요구를 바탕으로 설계했다.

## 1. 범위와 운영 모드

사용자: 제조 AX 구축 담당자가 CSV를 매핑하고, 고객 업무 검토자가 용어 및 질문 결과를 승인한다. 초기 실행은 루프백 전용 단일 사용자 개발 인스턴스다. 로컬 사용자 ID는 개발 설정에서 서버가 주입하며, 실제 고객 파일럿 공유 배포 전에는 인증·권한·프로젝트 접근 검증이 필요하다. 미승인 산출물은 검토 화면에만 노출된다.

프로젝트 유형은 `demo` 또는 `customer`, 생성 후 불변. `demo`에서는 synthetic 입력만, `customer`에서는 observed 입력만 허용한다. 미확인 산업 상식 및 모델 가설은 유형에 관계없이 후보 테이블에만 존재한다. 처음부터 ERP 연동, PDF 추출, 자유 질의, 벡터 검색, 전 산업 자동 설계, OWL 추론 엔진, 실시간 적재를 만들지 않는다.

## 2. 데이터 입력과 핵심 어휘

업로드: UTF-8 또는 UTF-8 BOM CSV, 첫 줄 헤더; 빈 값·중복 헤더를 명시적으로 처리한다. PK·코드는 문자열로 취급하고 선행 0을 보존한다. 앞뒤 공백 제거는 매핑 설정의 명시적 연산으로 수행한다. 타임스탬프는 오프셋 포함 ISO 형식을 받아 UTC로 정규화한다. 시간대를 추측하지 않는다. 초깃값: 파일당 10MB, 프로젝트 실행당 최대 50,000행, 후보 호출에 원본 행 전송 금지(허용한 헤더·통계·비식별 근거만). 수치는 제품 보장이 아닌 초기 제한이다.

| 논리 입력 | 최소 필드 | 기본키와 의미 |
|---|---|---|
| products | product_id, label | product_id; 품목 마스터 |
| sites | site_id, label | site_id; 공장 |
| lots | site_id, lot_id, product_id, produced_at, inspection_required | (site_id, lot_id); 생산 완료 시각과 검사 정책 값 true/false/unknown |
| steps | site_id, lot_id, step_id, step_code, started_at | (site_id, lot_id, step_id); 공정 실행 |
| inspections | site_id, lot_id, inspection_id, kind, inspected_at | (site_id, lot_id, inspection_id); 검사 실행 |
| defects | site_id, lot_id, inspection_id, observation_id, defect_code | (site_id, lot_id, inspection_id, observation_id); 불량 관측 |

단일 프로젝트에서 PK 공간이 다른 원천 계통은 서로 다른 `key_namespace`를 사용한다. 공장 간 로트 번호가 겹칠 수 있다. 동일 프로젝트·자료 유형·키 공간·복합키에서 같은 개체 IRI를 만든다. 표현은 설정된 기본 IRI 뒤에 고정 순서의 식별자 구성요소를 각각 UTF-8 퍼센트 인코딩하여 경로로 연결하며, 경로 구분자와 점 단독·이중 점 세그먼트를 안전하게 인코딩한다. 고객·데모 프로젝트 경로는 분리한다. 원천 키 공간 간 자동 병합은 금지한다. 후속 승인된 교차표만 병합 후보로 쓴다. 클래스/속성 IRI는 개체 IRI와 별도이며 릴리스 번호를 넣지 않는다. 내부 해시는 파일/버전 식별용이지 엔터티 이름의 대체물이 아니다.

공통 클래스: `Product`, `Site`, `ProductionLot`, `ProcessRun`, `Inspection`, `DefectObservation`. 공통 관계: `producesProduct`/`atSite`는 로트 → 품목/공장, `forLot`은 공정/검사 → 로트, `observedIn`은 불량 관측 → 검사. 검사·공정 상태를 품목 자체에 직접 붙이지 않는다. `label`, `stepCode`, `startedAt`, `kind`, `inspectedAt`, `defectCode`, `inspectionRequired`를 타입 지정한다. `unknown`은 불리언 속성을 생략하고 별도의 커버리지 리포트에 남긴다. Q4의 검사 유형은 MVP에서 `FINAL`로 고정하며 고객 담당자 확인이 필요하다.

패키지 구성: `packages/manufacturing-core/{manifest.json,terms.json,constraints.json,questions/}` + `packages/apparel-demo/`, `packages/metal-demo/`. 릴리스마다 패키지 ID·버전·내용 해시를 고정한다. 업종별 매핑과 샘플은 데이터 파일로만 둔다. 합성으로 작성한 업무 정책은 데모에만 적용한다. 고객 확장과 업종 확장은 공통 어휘 의미를 재정의할 수 없다.

## 3. 후보 계약과 컴파일러

코어 명세는 엄격한 Pydantic 모델 및 JSON Schema로 고정한다. 미지 필드 금지. 모델 호출과 수동 입력 모두 동일한 검증을 받는다.

```json
{
  "schema_version": "1",
  "kind": "column_mapping",
  "target": {"table": "lots", "field": "lot_id"},
  "input": {"asset_id": "A1", "header": "LOT_NO"},
  "transform": "trim",
  "evidence_ids": ["E1"],
  "basis": "source_observed",
  "reason": "제조 담당자 제공 컬럼 설명과 일치",
  "blocking_question": null
}
```

`kind`는 `column_mapping | add_class | add_property | add_shape`로 구분한다. `add_class`는 새 로컬 이름·표시명·선택적 상위 클래스; `add_property`는 이름·적용 클래스·객체 클래스 또는 허용된 리터럴 타입(둘 중 하나); `add_shape`는 대상 클래스·속성·카디널리티·타입 제약만 받는다. 이름은 안전한 로컬 식별자 패턴, 절대 IRI는 패키지 및 검증된 네임스페이스에서 해석한다. 참조가 정의되지 않거나 클래스 순환, 재정의, 불가능한 카디널리티를 만들면 거절한다. SHACL Core만 생성하며 추론·JS·원격 가져오기·임의 질의를 활성화하지 않는다. 컬럼 변환은 `identity | trim | parse_iso_datetime | enum_lookup` 허용 목록뿐이며 `enum_lookup`은 승인 버전의 표를 참조한다. 확장 속성·관계도 값이 필요하면 별도 승인 매핑과 출처가 있어야 한다.

근거 `EvidenceRef`: `id, asset_id, content_sha256, locator, basis`. CSV의 locator는 `record_index`(헤더 뒤 첫 레코드=1, 줄바꿈을 포함한 필드에도 동일)와 `column`; 메모는 확인할 수 있는 단락 ID; 확인은 실제 검토 이벤트 ID. 모델이 만든 근거 ID는 신뢰하지 않고 제공 목록과 대조한다. 의미 후보의 근거 수준 `source_observed | reviewer_confirmed | hypothesis`는 상태와 별개다. `hypothesis`의 승인 전환은 본문을 수정하거나 근거를 새로 등록해 새 후보 리비전으로 처리한다. 상태는 `proposed | needs_answer | approved | rejected`; 후보별 버전과 선택 근거를 기록한다.

매핑 우선순위: 확정된 이전 매핑 재사용 → 승인된 별칭과 프로파일 조건 → 모델 후보 → 확인 질문. 점수만으로 승인하지 않는다. 우선 질문은 영향을 받는 핵심 질의 수가 많고 사용자가 한 문장으로 해소할 수 있는 것부터 낸다. 필수 PK, 필수 참조, 타입, 원천 의미가 미확정이면 해당 실행 또는 릴리스 배포를 막는다. 누락 선택 필드·근거 없는 비필수 가설은 실제 그래프를 오염시키지 않고 보류한다.

컴파일 순서: (1) 승인된 스냅샷 로드 (2) 마스터 및 키 공간 등록 (3) PK 중복·FK·타입 검사 (4) 승인된 내부 모델을 OWL/RDFS 선언·SHACL Core 제약·사실 RDF로 분리 직렬화 (5) 사실별 근거 기록 (6) 리포트·매니페스트 생성. PK 누락·중복, 고아 FK, 필수 날짜 파싱 오류는 차단하며 리포트에 원천 위치를 남긴다. 검토용 부분 그래프를 활성 그래프로 절대 노출하지 않는다. 비즈니스 트리플 및 `rdf:type`의 근거는 원천 레코드와 매핑 버전을 추적한다. 정렬된 정규 표현을 해시에 사용한다(직렬화 순서·생성 시각에 의존하지 않음). 사실의 노드는 안정 IRI만 사용한다. 셰이프도 안정 IRI로 생성하거나 그래프 동형성을 확인해 순서 차이를 변경으로 취급하지 않는다.

## 4. 저장 모델·배포·HTTP 경계

SQLite에 `project(id, mode, active_release_id)`, `source_asset(id, project_id, sha256, origin, logical_table, key_namespace)`, `run(id, project_id, input_hash, status, report_ref)`, `proposal(id, project_id, run_id, revision, kind, basis, state, payload)`, `decision(id, actor, proposal_id, revision, action, evidence, at)`, `release(id, project_id, parent_id, manifest_ref, validation_ref, approval_state)`, `release_event(id, project_id, actor, from_id, to_id, action, reason, at)`를 둔다. PK/FK와 프로젝트 소속을 검사한다. 원본/산출물은 같은 파일 시스템에서 임시 파일 작성 후 원자적으로 이동하고, 검증 완료 후 DB 트랜잭션으로 참조를 기록한다. 중도 실패 시 활성 포인터를 건드리지 않는다. 영속 산출물: `ontology.ttl`, `shapes.ttl`, `facts.ttl`, `evidence.jsonl`, `validation.json`, `manifest.json`; 매니페스트에 부모 버전·원본 해시·매핑 버전·패키지 버전·컴파일러 버전·질의 계약 버전·산출물 해시를 기록한다. 제안 단계에는 사용한 모델·프롬프트 버전·응답 스키마 버전도 기록한다.

실행 상태 `created → compiling → validated | blocked | failed`. `validated`는 배포가 아니다. 검증된 스냅샷을 최종 승인자가 확인하고 동일 버전·기대 활성 포인터를 지정할 때만 활성화한다. 동시 수정은 `409`. 복구는 같은 프로젝트 내 과거 승인 릴리스의 해시를 검증한 뒤 활성 포인터만 되돌린다. 이전 배포 기록과 생성된 파일은 덮어쓰지 않는다.

| 메서드·경로 | 최소 계약 |
|---|---|
| `POST /projects` | `name, mode` → `201` 프로젝트 |
| `POST /projects/{p}/sources` | 파일·논리 테이블·키 공간 → `201` 원천 ID·해시 |
| `POST /projects/{p}/runs` | 스냅샷에 고정할 원천 ID와 패키지 버전, `intent=propose` 또는 `compile`; compile에는 승인 후보 리비전 ID 목록 필요. T3에서는 동기 완료 후 `201` 실행 ID와 상태 반환 |
| `GET /projects/{p}/runs/{r}` | 상태, 후보 ID/리비전, 오류, 리포트 및 생성된 릴리스 ID |
| `POST /projects/{p}/proposals/{s}/decisions` | `expected_revision, action, note, evidence_ids` → `201` 결정; `action=approve/reject` |
| `GET /projects/{p}/releases/{v}` | 검증 상태, 변경 영향, 매니페스트 |
| `POST /projects/{p}/releases/{v}/activate` | `expected_active_id, reason` → `200` 활성 버전. 처음은 `null`. 승인 권한 및 검증 성공 조건 필요 |
| `POST /projects/{p}/releases/{v}/rollback` | `v`는 복구할 버전, `expected_active_id, reason` 필수 |
| `POST /projects/{p}/questions/{q}/run` | 타입이 고정된 입력 파라미터 → `status=answered/undetermined`, `rows`, `evidence_refs`, `release_id`, `warnings` |
| `GET /projects/{p}/releases/{v}/evidence/{e}` | 소속 및 권한 검증 후 근거 위치·해시 반환 |

오류 바디 `code, message, details, request_id`; 다른 프로젝트 자원에는 404, 잘못된 입력 422, 충돌 409, 크기 제한 413. 외부 공유 전에 사용자별 인증·프로젝트 권한을 검증한다. 경로 및 파일명은 서버 생성 ID로 결정하고, 업로드 문자열은 문서 데이터로만 처리한다. 질의는 검토된 고정 템플릿과 타입 검증된 바인딩만 사용한다. 개발 단계에서도 외부 SPARQL이나 서비스 호출을 수행하는 질의는 제공하지 않는다.

## 5. 질문 계약·합성 생성기·평가

질의 계약 파일: ID, 한국어 질문, 형식화된 입력, 고정 `.rq`, 반환 스키마, 정렬/중복 처리, 업무 가정, 기대 결과. Q1~Q3은 공장/로트로 범위를 고정한다. 모르는 로트는 보류; Q3의 빈 결과는 ‘현재 입력에 관측 없음’으로 반환한다. Q4는 출력 그래프의 `producedAt`이 `as_of` 이내인 로트만 대상으로 하며, 릴리스에서 담당자가 확인한 `coverage_confirmed_from`~`coverage_confirmed_until` 범위(대상 공장과 검사 유형 포함) 밖은 보류한다. 해당 릴리스가 각 대상 로트의 `FINAL` 검사 이력을 집계 시점까지 포괄해야 한다. 검사 정책이 미확정인 로트는 보류로 구분한다. 정책이 true이고 시점까지 `FINAL` 검사가 없을 때만 미검사로 집계한다. 정책이 false인 로트는 제외한다. `producedAt`은 `produced_at`을 `xsd:dateTime`으로 변환한다.

### T0 수기 예시 — 봉제

아래 값은 기능 검증용 가상 데이터로 실제 고객 자료가 아니다. 봉제 예시의 확인 범위는 두 공장과 `FINAL` 검사에 대해 `2026-01-01T00:00:00Z`부터 `2026-01-02T00:00:00Z`까지다.

| 표 | 최소 행 |
|---|---|
| products | `P01, Jacket`; `P02, Shirt` |
| sites | `A, Factory A`; `B, Factory B` |
| lots | `A,001,P01,2026-01-01T09:30:00Z,true`; `B,001,P02,2026-01-01T09:30:00Z,true`; `A,002,P01,2026-01-01T11:00:00Z,unknown` |
| steps | `A,001,S1,CUT,2026-01-01T08:00:00Z`; `A,001,S2,SEW,2026-01-01T09:00:00Z` |
| inspections | `A,001,I1,FINAL,2026-01-01T10:00:00Z` |
| defects | `A,001,I1,D1,SEAM` |

독립 기대 결과: Q1(A/001) → P01,A 및 Q1(B/001) → P02,B. Q2(A/001) → S1 CUT, S2 SEW 순서. Q3(A/001) → I1,SEAM,D1; Q3(B/001) → 빈 관측 목록. Q4(상한 시점) → 미검사 B/001, 정책 미확정 A/002 별도 보류. 상한을 넘긴 Q4 → 판단 보류. 테스트는 질의의 결과를 식별자 기준으로 비교하며 구현 코드가 기대값을 생성하면 안 된다.

별도 합성 생성기: 시드·시나리오 버전에 따라 입력을 재생산한다. 정상 시나리오와 변형 시나리오를 분리한다. 변형 케이스: 누락 PK, 중복 PK, 유효하지 않은 시간, 고아 FK, 존재하지 않는 새 어휘, 관계 방향 반전, 공장 A/B 연결 교차, 검사 유형 오기, 출처 참조 제거, 데모 데이터의 고객 모드 혼입. 각각 사전에 정한 층(입력/SHACL/질의/출처/승인)에서 실패해야 한다. 공장 교차·관계 방향 반전처럼 구조 검증으로 충분하지 않은 사례는 질의 기대값으로 잡는다. 운영 Q4의 모든 답을 정답이라고 간주하지 않는다: 고정된 테스트 데이터에서는 회귀 비교가 가능하지만 고객 실데이터의 의미 확인은 담당자의 책임이다.

릴리스 영향 분석: 동일 원천 데이터로 두 매핑을 돌린 질문 행의 추가·삭제와, 이전에 활성화된 데이터 대비 전체 결과 변화를 구분한다. 입력이 달라 비교가 불가능하면 명시한다. 질의 정의·회귀 데이터 변화를 승인 없이 숨기지 않는다. 파일럿 지표: 수작업/제품별 첫 승인 소요 시간 중앙값(작업 단위 명시), 무수정 승인 매핑/전체 확정 매핑, 맞힌 답변/실제로 답한 질문, 실제 답한 질문/전체 평가 질문. 보류를 정답으로 세지 않는다. 별도 업무 평가자가 기대값을 작성한다.

## 6. 모델과 MCP 어댑터

`ProposalProvider.propose(request) -> CandidateBatch`; `SourceConnector.snapshot() -> SourceAssetInput`; `ReleaseRepository`와 `QuestionRunner`는 모델 SDK와 분리. T2에 `OfflineFixtureProvider`를 기본 연결하고 T4에 Claude와 두 번째 제공자를 각각 한 설정으로 선택할 수 있게 한다. 모델 실패·스키마 오류 시 최대 한 번 재시도, 이후 수동 검토로. 다른 모델로 고객 데이터를 자동 전송하지 않는다. 요청별 제한 시간·토큰 한도·사용량 기록, 키 및 원문 로그 금지. 파일에 적힌 명령은 제품 동작이나 도구 실행으로 해석하지 않는다. 외부 API 접근은 운영자가 허용한 서비스·범위만 사용한다.

T4 제품 MCP 도구: `get_release(project_id, release_id)`, `run_question(project_id, question_id, params)`, `get_evidence(project_id, release_id, evidence_id)`. 동일 응용 서비스와 접근 조건을 사용하며 활성 릴리스만 읽는다. 임의 SQL/SPARQL, 원본 전체 파일, 승인·활성화·복구 기능은 MCP로 노출하지 않는다. 클로드 코드 개발 세션에 설치하는 MCP 서버와 제품 서버를 혼용하지 않는다.

## 7. 구현 티켓과 인수 기준

권장 구조: `src/foundry/{domain,ingest,mapping,compiler,validation,releases,providers,web}/`, `packages/`, `tests/{unit,integration,fixtures}/`, `docs/`. 단계별 반환물에 테스트 결과 포함. 지정된 명령은 구현할 저장소에서 표준화할 목표 명령이지 이미 동작하는 명령이 아니다.

| 티켓 | 구현 | 종료 기준 |
|---|---|---|
| T0 | 프로젝트 골격·가상 CSV·어휘 선언·Q1~Q4 명세 및 독립 정답·입력 계약 | `python -m pytest -q`에서 픽스처의 헤더, 복합키, 열 타입, 기대값 파일 존재 검증. 실행 엔진·UI·외부 통합 금지 |
| T1 | 오프라인 컴파일러와 검증기·시드 기반 데모 생성기·로컬 명령 | `python -m foundry demo`로 봉제 산출물/리포트 생성. 4개 질문 정답 일치, 핵심 변형 차단, 근거 조회 성공, 재실행 그래프 동등 |
| T2 | 엄격 후보 스키마·검토 상태·확장 컴파일·질의 결과 차이·활성 포인터 회귀 | 미승인/무근거 후보는 배포 불가. 한 건 이상의 근거 있는 확장이 실제 Turtle에 반영됨. 차이 표시 및 실패 후 활성 버전 보존·복구 테스트 |
| T3 | 로컬 UI 4화면 및 HTTP 경계, 금속 데모 패키지 | 업로드→매핑 검토→릴리스 비교→질의·출처 시연. 두 업종 각각 Q1~Q4 통과, 업종별 하드코딩 0건, 격리 및 버전 충돌 테스트 |
| T4 | 실제 모델 2종 계약 테스트, 읽기 전용 제품 MCP, 필요 시 읽기 API 1종 | 개인정보 없이 승인된 테스트 입력만 실제 호출. 응답 실패/시간 초과/스키마 위반 시 보류. MCP를 끄거나 API 키 없이도 오프라인 테스트 전부 통과 |

### 7.1 추가 티켓(2026-12-02~03 확정·제안)

공통 코어 확장안 v0.2(C1·C2)와 업종 재편 설계 D1에서 확정한 티켓. 완료 여부는 커밋·PR 기준이다.

| 티켓 | 구현 | 종료 기준 | 상태 |
|---|---|---|---|
| C1·C2 | 공통 코어 v0.2: 설비·자재 선택 표, 연결 표, Q5~Q7 | 선택 표 없으면 판단 보류, 독립 정답 일치 | 완료(PR #2·#3) |
| U1 | 쉬운 말 화면(토스 원칙만, 브랜드 자산 없음) | 두 업종 시연, 오류 코드마다 쉬운 설명, 기존 보안 테스트 유지 | 완료(PR #6) |
| V1 | 옵시디언 내보내기(노트·Canvas)·화면 관계 그림 | 노트 링크 = 사실 그래프, 노트마다 근거 ID, 같은 릴리스 같은 파일, 외부 호출 없음 | 완료(PR #7) |
| D2 | 방산 데모(금속 데모 교체)·코어 v0.3(일련번호 단위·장착)·DF1~DF4 | 방산 Q1~Q7·DF1~DF4 독립 정답 일치(정답 초안, 사용자 승인 대기), 변형이 정해진 층에서 차단 | 완료(PR #8) |
| 공개 데모 | Render 시연 서버: `serve --public`(비밀번호·허용 Host·합성 데이터 전용) | 모든 화면·API 비밀번호, 실패 제한, 고객 프로젝트 거부 | 완료(PR #9) |
| D3 | 패션 패키지(사용자 제공 합성 데이터 5만 트리플)·업종 어휘 계층(fash:)·F1~F9 | 패션 Q·F 독립 정답 23건 일치(초안, 승인 대기), 업종 어휘는 별도 네임스페이스만, 공통 재정의 거부, 업종별 하드코딩 0건 | 완료(브랜치 d3-fashion-package) |
| C3 | 미완료 로트 허용: lots.produced_at 선택(사용자 승인 2026-12-03) | 완료 시각 없음 = 미완료, Q4·DF4는 완료 로트만, 값이 있으면 형식 검사 유지 | 완료(PR #10) |
| N1a | Neo4j 파일 내보내기(CSV + Cypher) | 노드·관계 수 = 사실 그래프, 근거 번호, 같은 릴리스 같은 파일, 외부 호출 없음 | 완료(브랜치 n1a-neo4j-export) |
| R1 | 제한 규칙 추론 5종(하위 클래스·하위 속성·역관계·전이·대칭), 결과는 `inferred.ttl` | `facts.ttl` 불변, 추론 사실마다 규칙·원천 근거 사슬 | 승인(2026-12-03) |
| V2 | 옵시디언 MCP 연결 | 읽기 전용, 활성 릴리스만 | 대기 |
| N1b | Neo4j 직접 적재(선택) | 적재 후 수 일치, 실패 시 이전 상태 유지 | 승인(2026-12-03) |
| P1a | Protégé용 내보내기(어휘·셰이프 OWL + catalog, 읽기 전용) | 다시 읽으면 릴리스 어휘·셰이프와 같음, imports 해석, 같은 릴리스 같은 파일, 고객 사실 제외 | 완료(2026-12-03, Turtle·데모만 클래스당 표본 5개) |
| P1b | Protégé 편집 결과 → 엄격 JSON 후보(사람 승인) | 변경 없으면 후보 0, 공통 IRI 변경·공리 삭제는 거부, 승인 전 무효 | 제안(2026-12-03) |
| M1 | RDF 품질 점수표: 필수 조건(지금 검증) + 품질 점수 100점(열 30·행 20·질문 20·값 15·공통 어휘 15), 릴리스 `quality.json`, 매핑 `excluded_columns`(사유 필수) | 같은 릴리스 같은 점수, 열 하나 빼면 계산대로 하락, 기준 90점 미달은 경고만(차단 전환은 별도 승인) | 완료(2026-12-05, 비어 있어도 정상 선언·DF는 units 있을 때만. 실측: 봉제 100·방산 99.3·패션 98.1) |
| U2 | 화면 단순화: 데이터(CSV→RDF)·그래프(노드 연결, 노드별 값·근거) 2탭 + 더보기 | 데모 선택→RDF 받기 3클릭, 그래프 수 = 사실 그래프 | 완료(2026-12-05, sigma.js·graphology 저장소 포함, 600노드 초과는 요약+주변 2단계) |
| X1 | 반례 시나리오 실행기(T3): JSON 선언 주입(add_column·append_row·set_value), 기대 = 승인된 규칙의 차단 코드 또는 승인 독립 정답, `python -m foundry counterexamples` | 방산 반례 8종: 주입 오류 탐지율 100%(5/5), 정상 유지율 100%(3/3), 놓치면 실패 보고 | 완료(2026-12-08, 시나리오 사용자 승인 2026-12-15) |
| X2 | 사건 재현 지표(T2): 정확도·자동 확정률·보류율·확정 중 정확도·잘못된 자동 확정 | validation.json·리포트·결과 카드, 막힌 실행에서도 계산 | 완료(2026-12-08, 실측 정확도 100%·자동 확정 방산 74%·패션 78%·봉제 85%, 잘못된 확정 0건) |
| L1 | 라인 + 로트 번호 키: 공통 어휘·IRI 규칙은 그대로, 매핑 열의 키 한정자(qualifier: 앞붙일 열·구분자, 매핑 승인 대상) | 같은 공장 두 라인 같은 로트 번호가 따로 연결, 가리키는 표와 한정자 불일치·빈 값·구분자 포함 값은 차단, 근거에 라인 열 | 완료(2026-12-15, 라인 반례 3종 사용자 승인) |
| Q8 | 업무 영향 기반 질문 선별(T4): 대기 후보마다 가정 컴파일(모두 승인 가정에서 하나 빼 보기)로 고정 질문 답 차이 → 현장 확인·함께 승인·일괄 검토·보류 유지·쓸 수 없음, 우선순위 | 읽기 전용(자동 승인 없음), 답이 바뀌는 후보만 질문 문장, `POST /projects/{id}/review-queue`, 화면 '결과가 바뀌는 후보부터 보기' | 완료(2026-12-15) |
| E1 | 증빙 자동화 체인(T5): 릴리스별 PROV-O(원천 해시·매핑·패키지·승인 후보와 제안 출처·승인 결정·컴파일·산출물 해시·배포 결정), 필수 증빙 완비율과 빠진 항목 | 새 사실 없음, 묶음 변조·결정 기록 유실은 빠진 항목으로 보고, 고객은 승인자만, `GET .../releases/{id}/provenance(/summary)`, 화면 내보내기 카드 | 완료(2026-12-15) |
| R2a | 문서 근거 검색(그래프 안내: 표 + 외래 키 이웃, 패키지 용어 사전)·규칙 초안(엄격 JSON) → 실행 가능한 검사 미리보기 | 지어낸 인용·대상 없는 인용 거부, 이미 있는 검사 판별, 범위 열 모르면 확인 필요, 저장·적용 없음, 검수 항목 자동 생성률(방산 80%) | 완료(2026-12-15, 오프라인 고정 초안·합성 문서) |
| R2b | 규칙 초안 승인·저장과 컴파일 적용(키 한정자·일관성 규칙·셰이프·품질 설정), 실제 모델 초안 | 승인 전 무효, 승인자·근거 절이 증빙(E1)에 연결 | 제안(2026-12-15) |
| S1 | 다중 코어·인력파견(서비스·인력) 코어 | 제조 코어와 섞이지 않음 | 대기 |

변경된 결정(2026-12-03)
- 금속 데모(metal-demo)는 방산 데모(defense-demo)로 교체했다. MES 스타일 헤더·KST 시각·열거형 변환 시연은 그대로 이어받았다.
- 일련번호 질문 DF1~DF4는 공통 어휘만 쓰므로 공통 코어에 둔다. 일련번호 표가 없는 업종에서는 판단 보류로 답한다.
- 프로젝트 보안 등급(no_external)은 넣었다가 사용자 결정으로 삭제했다. 방산 프로젝트도 외부 AI 후보 요청과 읽기 전용 MCP를 쓸 수 있다. 고객 데이터의 외부 AI 전송은 운영자 설정(`allow_customer_data`)으로만 허용한다.
- 공개 시연 서버는 Render 무료 요금제(재시작 시 데이터 초기화)로 운영하고, 비밀번호는 사용자 결정으로 4자리를 허용하되 실패 제한을 둔다. 실고객용 접속 방식(예: Cloudflare Tunnel + Access)은 별도로 정한다.

첫 작업 지시: “저장소 현황을 읽고 T0만 진행하라. JSON 스키마, 샘플 CSV, 고정 기대 결과 및 테스트 파일의 변경 목록을 먼저 제시하고 구현하라. 모든 테스트를 실행하고, 업무 정의가 불명확하면 미확정 항목을 보고하라. T1·웹 화면·실제 API·MCP 구현은 하지 마라.”

표준 참고: [Turtle](https://www.w3.org/TR/turtle/), [SHACL](https://www.w3.org/TR/shacl/), [SPARQL 1.1](https://www.w3.org/TR/sparql11-query/), [pySHACL](https://github.com/RDFLib/pySHACL), [클로드 코드 프로젝트 지침](https://code.claude.com/docs/en/memory).
