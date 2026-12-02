// 온톨로지 파운드리 로컬 화면. 모든 데이터는 textContent로만 넣는다(업로드 문자열은 데이터일 뿐).
"use strict";

const state = { packages: null, project: null, industry: null, sources: [], proposals: [], lastRelease: null };
const $ = (id) => document.getElementById(id);

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

function toast(message, bad = false) {
  const box = el("div", { class: bad ? "bad" : "" }, message);
  $("toast").append(box);
  setTimeout(() => box.remove(), bad ? 8000 : 4000);
}

async function api(method, path, body, raw) {
  const headers = { "X-Foundry-Client": "ui" };
  let payload;
  if (raw !== undefined) { headers["Content-Type"] = "text/csv"; payload = raw; }
  else if (body !== undefined) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
  const res = await fetch(path, { method, headers, body: payload });
  const type = res.headers.get("Content-Type") || "";
  const data = type.startsWith("application/json") ? await res.json() : await res.text();
  if (!res.ok) {
    const err = new Error(`${res.status} ${data.code || ""}: ${data.message || data}`);
    err.status = res.status; err.body = data;
    throw err;
  }
  return data;
}

async function guard(fn) {
  try { await fn(); } catch (e) { toast(e.message, true); }
}

const pkg = () => state.packages.industries.find((p) => p.id === state.industry);
const sample = () => pkg().samples.find((s) => s.name === $("sample").value);
const projectMode = () => (state.project ? state.project.mode : "demo");

function fill(select, items, value) {
  select.replaceChildren(...items.map(([v, label]) => el("option", { value: v }, label)));
  if (value !== undefined && items.some(([v]) => v === value)) select.value = value;
}

function table(target, rows) {
  $(target).querySelector("tbody").replaceChildren(...rows);
}

// --- 공통 상단 ---------------------------------------------------------------
async function loadProjects(selectId) {
  const projects = await api("GET", "/projects");
  fill($("project"), projects.map((p) => [p.id, `${p.name} (${p.id}, ${p.mode})`]), selectId || $("project").value);
  state.project = projects.find((p) => p.id === $("project").value) || null;
  $("active").textContent = state.project ? `활성 릴리스: ${state.project.active_release_id || "없음"}` : "프로젝트를 만드세요";
}

async function refreshAll() {
  await loadProjects();
  await Promise.all([loadSources(), loadProposals(), loadReleases()]);
}

function renderPackage() {
  const p = pkg();
  $("disclaimer").textContent = `${p.id} v${p.version} · ${p.disclaimer}`;
  fill($("sample"), p.samples.map((s) => [s.name, `${s.name} (${s.tables.length}개 표)`]), p.default_sample);
  $("sample-note").textContent = sample() ? sample().note : "";
  $("up-ns").value = sample() ? sample().key_namespace : "";
  $("mapping-version").textContent = `${p.mapping.id} v${p.mapping.version}`;
  table("mapping", p.mapping.columns.map((c) => el("tr", {},
    el("td", {}, c.target.table), el("td", {}, c.target.field || `확장: ${c.target.extension_property}`),
    el("td", {}, el("code", {}, c.input.header)),
    el("td", {}, c.transform + (c.enum_table ? ` (${c.enum_table})` : "")))));
}

// --- 1. 업로드 ----------------------------------------------------------------
async function loadSources() {
  if (!state.project) { state.sources = []; table("sources", []); return; }
  state.sources = await api("GET", `/projects/${state.project.id}/sources`);
  table("sources", state.sources.map((s) => el("tr", {},
    el("td", {}, s.id), el("td", {}, s.logical_table), el("td", {}, s.key_namespace), el("td", {}, s.origin),
    el("td", {}, el("code", {}, s.sha256.slice(0, 16) + "…")))));
}

function origin() { return projectMode() === "demo" ? "synthetic" : "observed"; }

async function upload(table_, ns, data) {
  const q = new URLSearchParams({ logical_table: table_, key_namespace: ns, origin: origin() });
  return api("POST", `/projects/${state.project.id}/sources?${q}`, undefined, data);
}

async function loadSample() {
  if (!state.project) throw new Error("프로젝트를 먼저 만드세요");
  const s = sample();
  for (const t of s.tables) {
    const csv = await api("GET", `/packages/${pkg().id}/samples/${s.name}/tables/${t}`);
    await upload(t, s.key_namespace, csv);
  }
  toast(`${s.tables.length}개 표를 올렸습니다`);
  await loadSources();
}

// --- 2. 매핑 검토 ---------------------------------------------------------------
function latestSources() {
  const latest = new Map();
  for (const s of state.sources) latest.set(`${s.logical_table}@${s.key_namespace}`, s.id);
  return [...latest.values()];
}

function versions() {
  return { [state.packages.core.id]: state.packages.core.version, [pkg().id]: pkg().version };
}

function describe(p) {
  const x = p.payload;
  if (p.kind === "column_mapping") {
    const target = x.target.field || `확장 ${x.target.extension_property}`;
    return `${x.input.header} → ${x.target.table}.${target} (${x.transform})`;
  }
  if (p.kind === "add_property") return `속성 ${x.name} '${x.label_ko}' : ${x.domain.join(", ")} → ${x.range || x.datatype}`;
  if (p.kind === "add_shape") return `셰이프 ${x.target_class}.${x.property} [${x.min_count}..${x.max_count ?? "n"}]`;
  return `클래스 ${x.name} '${x.label_ko}'`;
}

async function loadProposals() {
  if (!state.project) { table("proposals", []); return; }
  state.proposals = await api("GET", `/projects/${state.project.id}/proposals`);
  table("proposals", state.proposals.map((p) => {
    const actions = el("td", {});
    if (p.state === "proposed" || p.state === "needs_answer") {
      actions.append(
        el("button", { onclick: () => guard(() => decide(p, "approve")) }, "승인"), " ",
        el("button", { onclick: () => guard(() => decide(p, "reject")) }, "거절"));
    }
    const why = [p.payload.reason, p.payload.blocking_question ? `질문: ${p.payload.blocking_question}` : null]
      .filter(Boolean).join(" / ");
    return el("tr", {}, el("td", {}, `${p.id}@${p.revision}`), el("td", {}, p.kind), el("td", {}, describe(p)),
      el("td", {}, p.basis, el("br"), el("span", { class: "muted" }, `근거 ${p.payload.evidence_ids.length}건`)),
      el("td", { class: p.state === "approved" ? "ok" : p.state === "rejected" ? "bad" : "warn" }, p.state),
      el("td", {}, why), actions);
  }));
}

async function decide(p, action) {
  await api("POST", `/projects/${state.project.id}/proposals/${p.id}/decisions`,
    { expected_revision: p.revision, action, note: "로컬 화면 검토" });
  toast(`${p.id} ${action === "approve" ? "승인" : "거절"}`);
  await loadProposals();
}

async function propose() {
  const out = await api("POST", `/projects/${state.project.id}/runs`, {
    intent: "propose", source_ids: latestSources(), industry_package: pkg().id, package_versions: versions() });
  toast(out.needs_manual_review ? "제안 실패: 수동 검토로 전환" : `후보 ${out.proposal_ids.length}건`);
  await loadProposals();
}

async function compileRun() {
  const body = { intent: "compile", source_ids: latestSources(), industry_package: pkg().id,
    package_versions: versions(),
    proposal_revisions: state.proposals.filter((p) => p.state === "approved").map((p) => ({ id: p.id, revision: p.revision })) };
  if (projectMode() === "demo" && sample()) body.sample = sample().name;
  const out = await api("POST", `/projects/${state.project.id}/runs`, body);
  const box = $("run-result");
  box.replaceChildren(el("p", {}, `실행 ${out.run_id}: `,
    el("strong", { class: out.status === "validated" ? "ok" : "bad" }, out.status),
    out.release_id ? ` → 대기 릴리스 ${out.release_id}` : " (릴리스 없음)"));
  if (out.issues.length) {
    box.append(el("table", {}, el("thead", {}, el("tr", {}, ...["층", "코드", "내용", "위치"].map((h) => el("th", {}, h)))),
      el("tbody", {}, ...out.issues.map((i) => el("tr", {}, el("td", {}, i.layer), el("td", {}, i.code),
        el("td", {}, i.message), el("td", {}, [i.asset_id, i.record_index, i.column].filter((v) => v !== undefined).join(" ")))))));
  }
  await loadReleases();
}

// --- 3. 릴리스 비교 ----------------------------------------------------------------
async function loadReleases() {
  if (!state.project) { table("releases", []); return; }
  const rels = await api("GET", `/projects/${state.project.id}/releases`);
  table("releases", rels.slice().reverse().map((r) => el("tr", {},
    el("td", {}, r.id), el("td", {}, r.parent_id || "—"), el("td", {}, r.approval_state),
    el("td", {}, r.active ? "활성" : ""),
    el("td", {}, el("button", { onclick: () => guard(() => showRelease(r.id)) }, "비교 보기")))));
}

function rowsText(rows) {
  return rows.map((r) => Object.values(r).map((v) => (v === null ? "∅" : v)).join(" · ")).join("\n");
}

async function showRelease(id) {
  await loadProjects();
  const r = await api("GET", `/projects/${state.project.id}/releases/${id}`);
  state.lastRelease = r;
  const m = r.manifest, imp = r.impact, active = state.project.active_release_id;
  const box = $("release-detail");
  const controls = el("div", { class: "inline" });
  if (!r.active) {
    const verb = r.approval_state === "approved" ? "rollback" : "activate";
    const reason = el("input", { placeholder: "사유(필수)", required: true, maxlength: 500 });
    controls.append(reason, el("button", { class: "primary", onclick: () => guard(async () => {
      await api("POST", `/projects/${state.project.id}/releases/${id}/${verb}`,
        { expected_active_id: active, reason: reason.value });
      toast(`${id} ${verb === "activate" ? "활성화" : "복구"}`);
      await refreshAll(); await showRelease(id);
    }) }, verb === "activate" ? `활성화 (기대 활성: ${active || "없음"})` : `이 버전으로 복구 (기대 활성: ${active})`));
  }
  box.replaceChildren(el("div", { class: "card" },
    el("h3", {}, `${r.id} · 검증 ${r.validation_status} · ${r.approval_state}${r.active ? " · 활성" : ""}`),
    el("dl", {},
      el("dt", {}, "매핑"), el("dd", {}, `${m.mapping.id} v${m.mapping.version}`),
      el("dt", {}, "패키지"), el("dd", {}, m.packages.map((p) => `${p.id} ${p.version}`).join(", ")),
      el("dt", {}, "부모"), el("dd", {}, m.parent_release_id || "—"),
      el("dt", {}, "원천"), el("dd", {}, `${m.sources.length}개 표`),
      el("dt", {}, "확장"), el("dd", {}, m.extension ? m.extension.namespace : "없음")),
    controls));
  if (!imp || !imp.against) { box.append(el("p", { class: "muted" }, imp ? imp.note : "")); return; }
  const card = el("div", { class: "card" }, el("h3", {}, `영향 분석: ${imp.against} 대비`),
    el("p", {}, `원천 ${imp.input_changed ? "바뀜" : "같음"} · 매핑 ${imp.mapping_changed ? "바뀜" : "같음"} · 확장 ${imp.extension_changed ? "바뀜" : "같음"}`
      + (imp.query_contract_changed ? " · 질의 계약 바뀜" : "") + ` · 질문 사례 ${imp.cases}건`),
    el("table", {}, el("thead", {}, el("tr", {}, el("th", {}, "그래프"), el("th", {}, "추가 트리플"), el("th", {}, "삭제 트리플"))),
      el("tbody", {}, ...Object.entries(imp.graphs).map(([g, d]) => el("tr", {}, el("td", {}, g),
        el("td", { class: "added" }, d.added), el("td", { class: d.removed ? "removed" : "" }, d.removed))))));
  const changes = (title, list) => {
    card.append(el("h3", {}, title));
    if (!list.length) { card.append(el("p", { class: "muted" }, "바뀐 질문 결과 없음")); return; }
    card.append(el("table", {}, el("thead", {}, el("tr", {}, ...["질문", "입력", "상태", "추가 행", "삭제 행"].map((h) => el("th", {}, h)))),
      el("tbody", {}, ...list.map((c) => el("tr", {}, el("td", {}, c.question_id),
        el("td", {}, Object.values(c.inputs).join(" / ")), el("td", {}, `${c.status_before} → ${c.status_after}`),
        el("td", { class: "added mono" }, rowsText(c.added_rows)), el("td", { class: "removed mono" }, rowsText(c.removed_rows)))))));
  };
  changes("활성 릴리스 대비 전체 결과 변화", imp.vs_previous);
  if (imp.mapping_impact.comparable) changes("같은 원천에서의 매핑 영향", imp.mapping_impact.changes);
  else card.append(el("h3", {}, "같은 원천에서의 매핑 영향"),
    el("p", { class: "warn" }, `비교 불가: ${imp.mapping_impact.reason} ${(imp.mapping_impact.issues || []).join(", ")}`));
  box.append(card);
}

// --- 4. 질의·출처 ----------------------------------------------------------------
function renderQuestionInputs() {
  const q = state.packages.core.questions.find((x) => x.id === $("question").value);
  $("question-inputs").replaceChildren(...q.inputs.map((i) => el("label", {}, i.name + " ",
    el("input", { name: i.name, required: i.required, placeholder: i.type === "datetime_offset" ? "2026-01-02T00:00:00Z" : "" }))));
}

async function runQuestion() {
  if (!state.project) throw new Error("프로젝트를 먼저 만드세요");
  const qid = $("question").value;
  const params = {};
  for (const input of $("question-inputs").querySelectorAll("input")) if (input.value) params[input.name] = input.value;
  const ans = await api("POST", `/projects/${state.project.id}/questions/${qid}/run`, { params });
  const q = state.packages.core.questions.find((x) => x.id === qid);
  const cols = q.returns.columns.map((c) => c.name);
  const box = $("answer");
  box.replaceChildren(el("div", { class: "card" },
    el("h3", {}, `${q.question_ko} → `, el("span", { class: ans.status === "answered" ? "ok" : "warn" }, ans.status),
      el("span", { class: "muted" }, ` · 릴리스 ${ans.release_id}`)),
    ...ans.warnings.map((w) => el("p", { class: "warn" }, `${w.code}: ${w.message}`)),
    el("table", {}, el("thead", {}, el("tr", {}, ...cols.map((c) => el("th", {}, c)))),
      el("tbody", {}, ...ans.rows.map((r) => el("tr", {}, ...cols.map((c) => el("td", {}, r[c] === null ? "∅" : r[c])))))),
    el("details", {}, el("summary", {}, `근거 ${ans.evidence_refs.length}건 (눌러서 원천 위치 보기)`),
      el("div", { class: "inline" }, ...ans.evidence_refs.map((e) =>
        el("button", { class: "link", onclick: () => guard(() => showEvidence(ans.release_id, e)) }, e))))));
  $("evidence").replaceChildren();
}

async function showEvidence(release, id) {
  const e = await api("GET", `/projects/${state.project.id}/releases/${release}/evidence/${id}`);
  $("evidence").replaceChildren(el("div", { class: "card" }, el("h3", {}, `근거 ${e.id}`),
    el("dl", {},
      el("dt", {}, "사실"), el("dd", { class: "mono" }, `${e.subject} ${e.predicate} ${e.object}`),
      el("dt", {}, "원천"), el("dd", {}, `${e.logical_table} · ${e.asset_id} · 레코드 ${e.locator.record_index}`),
      el("dt", {}, "원천 값"), el("dd", { class: "mono" }, Object.entries(e.source_values).map(([k, v]) => `${k}=${v}`).join(", ")),
      el("dt", {}, "원본 해시"), el("dd", { class: "mono" }, e.content_sha256),
      el("dt", {}, "매핑"), el("dd", {}, `${e.mapping.id} v${e.mapping.version}`),
      el("dt", {}, "근거 수준"), el("dd", {}, e.basis))));
}

// --- 시작 ---------------------------------------------------------------------
function selectTab(name) {
  for (const b of document.querySelectorAll(".tabs button")) b.setAttribute("aria-selected", String(b.dataset.tab === name));
  for (const s of document.querySelectorAll(".tab")) s.hidden = s.id !== `tab-${name}`;
}

async function init() {
  state.packages = await api("GET", "/packages");
  fill($("industry"), state.packages.industries.map((p) => [p.id, `${p.id} v${p.version}`]));
  state.industry = $("industry").value;
  fill($("up-table"), state.packages.core.tables.map((t) => [t, t]));
  fill($("question"), state.packages.core.questions.map((q) => [q.id, `${q.id}. ${q.question_ko}`]));
  renderPackage();
  renderQuestionInputs();
  await refreshAll();

  for (const b of document.querySelectorAll(".tabs button")) b.addEventListener("click", () => selectTab(b.dataset.tab));
  $("industry").addEventListener("change", () => { state.industry = $("industry").value; renderPackage(); });
  $("sample").addEventListener("change", () => { $("sample-note").textContent = sample().note; $("up-ns").value = sample().key_namespace; });
  $("project").addEventListener("change", () => guard(refreshAll));
  $("question").addEventListener("change", renderQuestionInputs);
  $("new-project").addEventListener("submit", (ev) => { ev.preventDefault(); guard(async () => {
    const p = await api("POST", "/projects", { name: $("new-name").value, mode: $("new-mode").value });
    $("new-name").value = ""; await loadProjects(p.id); await refreshAll(); toast(`프로젝트 ${p.id}`);
  }); });
  $("load-sample").addEventListener("click", () => guard(loadSample));
  $("upload-form").addEventListener("submit", (ev) => { ev.preventDefault(); guard(async () => {
    if (!state.project) throw new Error("프로젝트를 먼저 만드세요");
    const file = $("up-file").files[0];
    await upload($("up-table").value, $("up-ns").value, await file.arrayBuffer());
    toast(`${file.name} 업로드`); await loadSources();
  }); });
  $("propose").addEventListener("click", () => guard(propose));
  $("compile").addEventListener("click", () => guard(compileRun));
  $("query-form").addEventListener("submit", (ev) => { ev.preventDefault(); guard(runQuestion); });
}

guard(init);
