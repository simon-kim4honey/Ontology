// 온톨로지 파운드리 로컬 화면. 모든 데이터는 textContent로만 넣는다(업로드 문자열은 데이터일 뿐).
// 문구는 messages.json(해요체·쉬운 말)에서 읽고, 코드는 data-* 속성에 그대로 남긴다.
"use strict";

const state = { packages: null, project: null, industry: null, sources: [], proposals: [], releases: [], msg: null };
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

// --- 문구 ----------------------------------------------------------------------
const say = (group, key, fallback) => (state.msg && state.msg[group] && state.msg[group][key]) || fallback || key;
const issueText = (code) => (state.msg && state.msg.issues[code]) || { title: code, action: "" };
const colName = (name) => say("columns", name, name);
const cellText = (col, v) => (v === null || v === undefined ? "—" : say("values", col, null)?.[v] || v);
// 한글 이름(label_ko)이 없는 공통 값 속성(예: producedAt)은 화면 문구(messages.json properties)로 보여 준다
const propLabel = (name) => say("properties", name, name);
const GRAPH_NAMES = { "ontology.ttl": "어휘 선언", "shapes.ttl": "검증 규칙", "facts.ttl": "사실" };

function toast(message, bad = false) {
  const box = el("div", { class: bad ? "bad" : "" }, message);
  $("toast").append(box);
  setTimeout(() => box.remove(), bad ? 8000 : 3500);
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
    const friendly = data && data.code ? say("errors", data.code, data.message) : String(data);
    const err = new Error(data && data.message && friendly !== data.message ? `${friendly} (${data.message})` : friendly);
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

function where(i) {
  const parts = [];
  if (i.table) parts.push(`${i.table} 표`);
  if (i.record_index) parts.push(`${i.record_index}번째 행`);
  if (i.column) parts.push(`${i.column} 열`);
  return parts.join(" · ");
}

// --- 상단·단계 --------------------------------------------------------------------
async function loadProjects(selectId) {
  const projects = await api("GET", "/projects");
  fill($("project"), projects.map((p) => [p.id, `${p.name} (${p.mode === "demo" ? "데모" : "고객"})`]),
    selectId || $("project").value);
  state.project = projects.find((p) => p.id === $("project").value) || null;
  $("active").textContent = !state.project ? "프로젝트를 먼저 만들어 주세요"
    : state.project.active_release_id ? `지금 배포된 버전: ${state.project.active_release_id}` : "아직 배포된 버전이 없어요";
}

function markSteps() {
  const n = state.sources.length;
  $("source-count").textContent = n ? `이 프로젝트에 올린 표 ${n}개` : "아직 올린 표가 없어요";
  renderCheck();
}

// '확인이 필요해요': 결정이 필요한 AI 후보가 있을 때만 보인다
function renderCheck() {
  const pending = state.proposals.filter((p) => p.state === "proposed" || p.state === "needs_answer");
  $("check").replaceChildren(...(pending.length ? [el("div", { class: "card warn-box", "data-section": "check" },
    el("h3", {}, `확인이 필요해요 ${pending.length}건`),
    el("p", {}, "처음 보는 열이 있어요. AI 후보를 승인하거나 거절해 주세요. 승인하기 전까지는 RDF에 들어가지 않아요."),
    el("button", { class: "ghost", onclick: () => selectTab("review") }, "후보 확인하러 가기"))] : []));
}

async function refreshAll() {
  await loadProjects();
  await Promise.all([loadSources(), loadProposals(), loadReleases()]);
  markSteps();
}

// 업종 샘플에 있는 표로 답할 수 있는 질문만 보인다(선택 표가 없는 질문은 어차피 판단 보류).
function renderQuestions() {
  const tables = new Set(pkg().samples.flatMap((s) => s.tables));
  const qs = state.packages.core.questions.filter((q) => q.requires_tables.every((t) => tables.has(t)));
  fill($("question"), qs.map((q) => [q.id, `${q.id}. ${q.question_ko}`]), $("question").value);
  renderQuestionInputs();
}

function renderPackage() {
  const p = pkg();
  $("disclaimer").textContent = p.disclaimer;
  fill($("sample"), p.samples.map((s) => [s.name, `${s.name} · 표 ${s.tables.length}개`]), p.default_sample);
  $("sample-note").textContent = sample() ? sample().note : "";
  $("up-ns").value = sample() ? sample().key_namespace : "";
  $("mapping-version").textContent = `${p.mapping.id} v${p.mapping.version}`;
  $("knowledge-card").hidden = !p.knowledge;  // R2a: 지식 문서가 있는 업종만
  $("knowledge-results").replaceChildren();
  table("mapping", p.mapping.columns.map((c) => el("tr", {},
    el("td", {}, el("span", { class: "mono" }, c.input.header)),
    el("td", {}, c.target.field ? colName(c.target.field) : `확장: ${c.target.extension_property}`),
    el("td", {}, c.target.table),
    el("td", {}, ({ identity: "그대로", trim: "앞뒤 공백 제거", parse_iso_datetime: "시각을 UTC로", enum_lookup: "값 변환표" })[c.transform]
      + (c.enum_table ? ` (${c.enum_table})` : "")
      + (c.qualifier ? ` · 앞에 ${c.qualifier.header} 값과 '${c.qualifier.separator}' 붙임` : "")))));
}

// --- 1. 올리기 -------------------------------------------------------------------
async function loadSources() {
  if (!state.project) { state.sources = []; table("sources", []); return; }
  state.sources = await api("GET", `/projects/${state.project.id}/sources`);
  table("sources", state.sources.map((s) => el("tr", {},
    el("td", {}, s.id), el("td", {}, s.logical_table), el("td", {}, s.key_namespace),
    el("td", {}, s.origin === "synthetic" ? "합성" : "실제"),
    el("td", {}, el("span", { class: "mono" }, s.sha256.slice(0, 12) + "…")))));
}

function origin() { return projectMode() === "demo" ? "synthetic" : "observed"; }

async function upload(table_, ns, data) {
  const q = new URLSearchParams({ logical_table: table_, key_namespace: ns, origin: origin() });
  return api("POST", `/projects/${state.project.id}/sources?${q}`, undefined, data);
}

// 데모 프로젝트가 없으면(또는 고객 프로젝트를 고른 상태면) 데모 프로젝트를 새로 만든다
async function ensureDemoProject() {
  const ns = sample() ? sample().key_namespace : null;
  const mixed = state.sources.some((x) => x.key_namespace !== ns);  // 다른 업종 데이터가 있으면 섞지 않고 새로
  if (state.project && state.project.mode === "demo" && !mixed) return;
  const p = await api("POST", "/projects", { name: `${pkg().id} 데모`, mode: "demo" });
  await loadProjects(p.id); await refreshAll();
  toast(`데모 프로젝트 '${p.name}'을 만들었어요`);
}

async function quickDemo() {
  await ensureDemoProject();
  await loadSample();
  await compileRun();
}

async function loadSample() {
  if (!state.project) throw new Error("프로젝트를 먼저 만들어 주세요");
  const s = sample();
  for (const t of s.tables) {
    const csv = await api("GET", `/packages/${pkg().id}/samples/${s.name}/tables/${t}`);
    await upload(t, s.key_namespace, csv);
  }
  toast(`표 ${s.tables.length}개를 올렸어요`);
  await loadSources(); markSteps();
}

// --- 2. 매핑 확인·검증 ---------------------------------------------------------------
// 검증·AI 후보에 쓸 원천: 한 키 공간(업종 샘플 하나)만 쓴다. 다른 업종 샘플이 같은 프로젝트에 올라가 있어도
// 섞지 않는다(섞이면 매핑에 없는 열 때문에 막힌다). 데모는 고른 샘플의 키 공간, 없으면 마지막으로 올린 키 공간.
function activeNamespace() {
  const s = sample();
  if (s && state.sources.some((x) => x.key_namespace === s.key_namespace)) return s.key_namespace;
  return state.sources.length ? state.sources[state.sources.length - 1].key_namespace : null;
}

function latestSources() {
  const ns = activeNamespace();
  const latest = new Map();
  for (const s of state.sources) if (s.key_namespace === ns) latest.set(s.logical_table, s.id);
  return [...latest.values()];
}

function skippedNote() {
  const ns = activeNamespace();
  const other = new Set(state.sources.filter((s) => s.key_namespace !== ns).map((s) => s.key_namespace));
  return other.size ? `다른 데이터 묶음(${[...other].join(", ")})은 이번 검증에서 뺐어요. 섞으면 매핑이 맞지 않아요.` : null;
}

function versions() {
  return { [state.packages.core.id]: state.packages.core.version, [pkg().id]: pkg().version };
}

function describe(p) {
  const x = p.payload;
  if (p.kind === "column_mapping") {
    const target = x.target.field ? colName(x.target.field) : `확장 속성 ${x.target.extension_property}`;
    return `${x.input.header} 열을 ${x.target.table}의 '${target}'(으)로 읽기`;
  }
  if (p.kind === "add_property") return `새 속성 '${x.label_ko}'(${x.name}) 추가`;
  if (p.kind === "add_shape") return `'${x.property}'는 ${x.target_class}마다 ${x.min_count}~${x.max_count ?? "여러"}개`;
  return `새 개념 '${x.label_ko}'(${x.name}) 추가`;
}

async function loadProposals() {
  if (!state.project) { table("proposals", []); return; }
  state.proposals = await api("GET", `/projects/${state.project.id}/proposals`);
  table("proposals", state.proposals.map((p) => {
    const actions = el("td", {});
    if (p.state === "proposed" || p.state === "needs_answer") {
      actions.append(
        el("button", { class: "ghost", onclick: () => guard(() => decide(p, "approve")) }, "승인"), " ",
        el("button", { onclick: () => guard(() => decide(p, "reject")) }, "거절"));
    }
    const why = [p.payload.reason, p.payload.blocking_question ? `확인 질문: ${p.payload.blocking_question}` : null]
      .filter(Boolean).join(" / ");
    const cls = p.state === "approved" ? "ok" : p.state === "rejected" ? "bad" : "warn";
    return el("tr", { "data-basis": p.basis, "data-state": p.state }, el("td", {}, `${p.id}`), el("td", {}, describe(p)),
      el("td", {}, say("basis", p.basis), el("br"), el("span", { class: "muted" }, `근거 ${p.payload.evidence_ids.length}건`)),
      el("td", { class: cls }, say("proposal_state", p.state)), el("td", {}, why), actions);
  }));
  renderCheck();
}

// Q8: 후보마다 '승인하면 고정 질문의 답이 바뀌는가'를 가정 계산해 현장 확인이 필요한 것부터 보여 준다
const QUEUE_CLASS = { ask: "warn", together: "", blocked: "bad", batch: "ok", hold: "" };
async function loadQueue() {
  const body = { source_ids: latestSources(), industry_package: pkg().id };
  if (projectMode() === "demo" && sample()) body.sample = sample().name;
  const q = await api("POST", `/projects/${state.project.id}/review-queue`, body);
  const c = q.counts;
  $("queue").replaceChildren(el("div", { "data-section": "queue" },
    el("p", {}, `결정이 필요한 후보 ${q.items.length}건 · 현장 확인 ${c.ask}건 · 함께 승인 ${c.together}건 · 일괄 검토 ${c.batch}건 · 보류 유지 ${c.hold}건`
      + (c.blocked ? ` · 쓸 수 없음 ${c.blocked}건` : "")),
    el("p", { class: "muted" }, `${q.note} 고정 질문 ${q.cases}개로 비교했어요.`),
    ...q.items.map((e) => el("div", { class: "issue", "data-category": e.category, "data-proposal": e.proposal_id },
      el("div", { class: "what" }, el("span", { class: `chip ${QUEUE_CLASS[e.category]}` }, e.label), " ", `${e.proposal_id} · ${e.summary}`),
      el("div", {}, e.reason),
      e.changes.length ? el("table", {}, el("thead", {}, el("tr", {}, ...["질문", "입력", "상태", "생기는 행", "사라지는 행"].map((h) => el("th", {}, h)))),
        el("tbody", {}, ...e.changes.slice(0, 5).map((d) => el("tr", {}, el("td", {}, d.question_id),
          el("td", {}, Object.entries(d.inputs).map(([k, v]) => `${colName(k)} ${v}`).join(" / ")),
          el("td", {}, `${say("answer_status", d.status_before)} → ${say("answer_status", d.status_after)}`),
          el("td", { class: "added" }, String(d.added_rows.length)), el("td", { class: "removed" }, String(d.removed_rows.length))))))
        : null))));
}

// R2a: 문서 근거 검색과 규칙 초안 미리보기(저장·적용 없음)
const DRAFT_CLASS = { compiles: "ok", already_enforced: "ok", needs_answer: "warn", unsupported: "bad", rejected: "bad" };
async function searchKnowledge() {
  const q = $("knowledge-q").value.trim();
  if (!q) throw new Error("찾을 내용을 적어 주세요");
  const r = await api("GET", `/packages/${pkg().id}/knowledge/search?q=${encodeURIComponent(q)}`);
  $("knowledge-results").replaceChildren(el("div", { "data-section": "knowledge" },
    el("p", { class: "muted" }, r.tables.length ? `찾은 표: ${r.tables.join(", ")} · 함께 본 표: ${r.expanded.join(", ") || "없음"}` : "질문에서 표 이름을 찾지 못해 낱말로만 찾았어요."),
    ...(r.results.length ? r.results.map((h) => el("div", { class: "issue", "data-passage": h.id },
      el("div", { class: "what" }, `${h.doc} · ${h.title}`), el("div", {}, h.text),
      el("div", { class: "where" }, `${h.lines[0]}~${h.lines[1]}행 · 점수 ${h.score}`))) : [el("p", {}, "근거를 찾지 못했어요.")])));
}

async function showRuleDrafts() {
  const r = await api("GET", `/packages/${pkg().id}/rule-drafts`);
  const c = r.counts;
  $("knowledge-results").replaceChildren(el("div", { "data-section": "rule-drafts" },
    el("p", {}, `규칙 초안 ${r.items.length}건 · 검사로 바뀜 ${c.compiles} · 이미 있는 검사 ${c.already_enforced} · 확인 필요 ${c.needs_answer} · 근거 불충분 ${c.rejected}`
      + (c.unsupported ? ` · 쓸 수 없음 ${c.unsupported}` : "")
      + (r.auto_generation_rate === null ? "" : ` · 검수 항목 자동 생성률 ${Math.round(r.auto_generation_rate * 100)}%`)),
    el("p", { class: "muted" }, r.note),
    ...r.items.map((i) => el("div", { class: "issue", "data-status": i.status },
      el("div", { class: "what" }, el("span", { class: `chip ${DRAFT_CLASS[i.status]}` }, i.label), " ",
        `${i.kind || "형식 오류"}${i.target ? ` · ${i.target.table}${i.target.field ? "." + i.target.field : ""}` : ""}`),
      i.reason ? el("div", {}, i.reason) : null,
      ...(i.citations || []).map((ct) => el("div", { class: "where" }, `근거 ${ct.doc} · ${ct.title}: ${ct.text}`)),
      ...(i.checks || []).map((ck) => el("div", {}, `→ ${ck}`)),
      i.detail ? el("div", { class: "where" }, i.detail) : null,
      i.problems ? el("div", { class: "where" }, i.problems.join(" / ")) : null))));
}

async function decide(p, action) {
  await api("POST", `/projects/${state.project.id}/proposals/${p.id}/decisions`,
    { expected_revision: p.revision, action, note: "로컬 화면 검토" });
  toast(action === "approve" ? `${p.id}를 승인했어요` : `${p.id}를 거절했어요`);
  await loadProposals();
}

async function propose() {
  const out = await api("POST", `/projects/${state.project.id}/runs`, {
    intent: "propose", source_ids: latestSources(), industry_package: pkg().id, package_versions: versions() });
  toast(out.needs_manual_review ? "AI 후보를 받지 못했어요. 직접 매핑해 주세요." : `후보 ${out.proposal_ids.length}건을 받았어요`,
    out.needs_manual_review);
  await loadProposals();
}

async function compileRun() {
  const body = { intent: "compile", source_ids: latestSources(), industry_package: pkg().id,
    package_versions: versions(),
    proposal_revisions: state.proposals.filter((p) => p.state === "approved").map((p) => ({ id: p.id, revision: p.revision })) };
  if (projectMode() === "demo" && sample()) body.sample = sample().name;
  const out = await api("POST", `/projects/${state.project.id}/runs`, body);
  const ok = out.status === "validated";
  const box = el("div", { class: `card result ${ok ? "ok-box" : "bad-box"}` },
    el("h3", {}, el("strong", { class: ok ? "ok" : "bad", "data-status": out.status }, say("run_status", out.status))),
    el("p", {}, out.release_id ? `${out.release_id} 버전을 만들었어요. RDF를 받거나, 이유를 적고 배포하면 그래프에서 볼 수 있어요.`
      : "버전이 만들어지지 않았어요. 아래 문제를 고친 뒤 다시 검증해 주세요."));
  for (const i of out.issues) {
    const t = issueText(i.code);
    box.append(el("div", { class: "issue", "data-code": i.code },
      el("div", { class: "what" }, t.title), t.action ? el("div", {}, t.action) : null,
      el("div", { class: "where" }, [say("layers", i.layer), where(i)].filter(Boolean).join(" · ")),
      el("div", { class: "code" }, `코드 ${i.code}`)));
  }
  const note = skippedNote();
  if (note) box.append(el("p", { class: "notice warn-box", "data-section": "skipped" }, note));
  if (out.stats) box.append(el("p", { "data-section": "stats" }, `사실 ${out.stats.facts.toLocaleString()}개 · 개체 ${out.stats.entities.toLocaleString()}개`));
  if (out.replay) {  // X2: 독립 정답 대조를 정확도·자동 확정·보류로 함께 보여 준다
    const r = out.replay, pct = (v) => (v === null ? "—" : `${Math.round(v * 1000) / 10}%`);
    box.append(el("p", { "data-section": "replay" }, `독립 정답 ${r.cases}건과 대조 · 정확도 ${pct(r.accuracy)} · 자동 확정 ${pct(r.auto_confirm_rate)} · 판단 보류 ${pct(r.hold_rate)}`
      + (r.wrong_confirmations.length ? ` · 잘못된 확정 ${r.wrong_confirmations.length}건` : "")));
  }
  if (out.release_id) box.append(resultActions(out.release_id));
  if (!ok && out.issues.some((i) => ["UNMAPPED_TABLE", "MISSING_SOURCE_COLUMN", "MISSING_REQUIRED_MAPPING"].includes(i.code)))
    box.append(el("p", {}, "매핑이 없는 열이나 표가 있어요. ",
      el("button", { class: "link", onclick: () => selectTab("review") }, "AI 후보를 받아 확인하기")));
  const nodes = [box];
  if (out.quality) nodes.push(qualityCard(out.quality, null));
  $("run-result").replaceChildren(...nodes);
  await loadReleases(); await loadProposals(); markSteps();
}

// 결과 카드의 행동: RDF 받기 · 배포(사유 필수) · 그래프에서 보기
function resultActions(releaseId) {
  const reason = el("input", { placeholder: "배포하는 이유 (예: 데모 확인)", maxlength: 500, "aria-label": "배포 사유" });
  const deploy = el("button", { class: "ghost", "data-action": "deploy", onclick: () => guard(async () => {
    if (!reason.value.trim()) throw new Error("배포하는 이유를 적어 주세요");
    await api("POST", `/projects/${state.project.id}/releases/${releaseId}/activate`,
      { expected_active_id: state.project.active_release_id, reason: reason.value });
    toast(`${releaseId}을 배포했어요. 그래프에서 볼 수 있어요`);
    await refreshAll();
    wrap.replaceChildren(el("span", { class: "chip ok" }, "배포했어요"), " ",
      el("button", { class: "ghost", onclick: () => selectTab("graph") }, "그래프에서 보기"));
  }) }, "배포하기");
  const wrap = el("div", { class: "inline" }, reason, deploy);
  return el("div", { class: "result-actions" },
    el("button", { class: "ghost", "data-action": "rdf", onclick: () => guard(() => downloadZip(
      `/projects/${state.project.id}/releases/${releaseId}/rdf`, `${state.project.id}-${releaseId}-rdf.zip`,
      "RDF(Turtle) 파일을 받았어요")) }, "RDF 받기 (Turtle)"),
    wrap);
}

// M1 품질 점수: 큰 점수 하나 + 항목별 막대 + 점수를 깎은 이유
function qualityCard(q, diff) {
  const ok = q.meets_threshold;
  const head = el("div", { class: "score-head" },
    el("strong", { class: `score ${ok ? "ok" : "warn"}`, "data-score": String(q.score) }, `${q.score}점`),
    el("span", { class: "muted" }, `기준 ${q.threshold}점 · ${ok ? "기준을 넘었어요" : "기준에 못 미쳐요"}`
      + (diff ? ` · 비교 버전보다 ${diff.delta >= 0 ? "+" : ""}${diff.delta}` : "")));
  const card = el("div", { class: "card quality", "data-section": "quality" }, el("h3", {}, "RDF 품질 점수"), head);
  if (diff && diff.config_changed) card.append(el("p", { class: "notice warn-box" }, "점수 기준(배점·기준선)이 비교 버전과 달라요."));
  if (!ok) card.append(el("p", { class: "notice warn-box" }, "지금은 경고만 해요. 배포는 할 수 있어요."));
  for (const i of q.items) {
    const pct = i.applicable ? Math.round(i.ratio * 100) : null;
    const fill = el("span", {});
    fill.style.width = `${pct ?? 0}%`;  // CSP: style 속성 대신 CSSOM으로
    card.append(el("div", { class: "score-row", "data-item": i.id },
      el("span", {}, `${i.label} (배점 ${i.weight})`),
      el("span", { class: "meter" }, fill),
      el("span", { class: "muted" }, i.applicable ? `${i.numerator}/${i.denominator} · ${pct}%` : "해당 없음")));
  }
  if (q.findings.length) {
    card.append(el("h3", {}, "점수를 깎은 이유"),
      el("ul", { class: "findings" }, ...q.findings.slice(0, 8).map((f) => el("li", {}, f.message))));
    if (q.findings_total > 8) card.append(el("p", { class: "muted" }, `외 ${q.findings_total - 8}건`));
  }
  return card;
}

// --- 3. 바뀐 점 확인·배포 ------------------------------------------------------------
async function loadReleases() {
  if (!state.project) { state.releases = []; table("releases", []); return; }
  state.releases = await api("GET", `/projects/${state.project.id}/releases`);
  table("releases", state.releases.slice().reverse().map((r) => el("tr", {},
    el("td", {}, r.id), el("td", {}, r.parent_id || "—"),
    el("td", {}, r.active ? el("span", { class: "chip ok" }, "지금 배포 중") : say("approval_state", r.approval_state)),
    el("td", {}, el("button", { class: "ghost", onclick: () => guard(() => showRelease(r.id)) }, "바뀐 점 보기")))));
}

function rowsText(qid, rows) {
  return rows.map((r) => Object.entries(r).map(([k, v]) => cellText(k, v)).join(" · ")).join("\n");
}

async function showRelease(id) {
  await loadProjects();
  const r = await api("GET", `/projects/${state.project.id}/releases/${id}`);
  const m = r.manifest, imp = r.impact, active = state.project.active_release_id;
  const box = $("release-detail");
  const controls = el("div", {});
  if (!r.active) {
    const verb = r.approval_state === "approved" ? "rollback" : "activate";
    const reason = el("input", { placeholder: verb === "activate" ? "배포하는 이유를 적어 주세요" : "되돌리는 이유를 적어 주세요",
      required: true, maxlength: 500, "aria-label": "사유" });
    controls.append(el("label", { class: "field" }, "사유(필수)", reason),
      el("button", { class: "primary block", onclick: () => guard(async () => {
        if (!reason.value.trim()) throw new Error("사유를 적어 주세요");
        await api("POST", `/projects/${state.project.id}/releases/${id}/${verb}`,
          { expected_active_id: active, reason: reason.value });
        toast(verb === "activate" ? `${id}을 배포했어요` : `${id}로 되돌렸어요`);
        await refreshAll(); await showRelease(id);
      }) }, verb === "activate" ? "이 버전 배포하기" : "이 버전으로 되돌리기"),
      el("p", { class: "muted" }, active ? `지금 배포된 ${active}을 바꿔요. 그사이 누가 먼저 바꿨으면 멈추고 알려 드려요.`
        : "첫 배포예요."));
  }
  box.replaceChildren(el("div", { class: "card" },
    el("h3", {}, `${r.id} · ${r.validation_status === "validated" ? "검증 통과" : r.validation_status}`,
      r.active ? " · 지금 배포 중" : ""),
    el("dl", {},
      el("dt", {}, "매핑"), el("dd", {}, `${m.mapping.id} v${m.mapping.version}`),
      el("dt", {}, "패키지"), el("dd", {}, m.packages.map((p) => `${p.id} ${p.version}`).join(", ")),
      el("dt", {}, "이전 버전"), el("dd", {}, m.parent_release_id || "없음"),
      el("dt", {}, "원천 데이터"), el("dd", {}, `표 ${m.sources.length}개`),
      el("dt", {}, "고객 확장"), el("dd", {}, m.extension ? "있음" : "없음")),
    controls));
  if (r.quality) box.append(qualityCard(r.quality, imp && imp.quality));
  if (!imp || !imp.against) { box.append(el("p", { class: "muted" }, "비교할 이전 버전이 없어요.")); return; }
  const same = (changed) => (changed ? "바뀌었어요" : "같아요");
  const card = el("div", { class: "card", "data-section": "impact" }, el("h3", {}, `바뀐 점 · ${imp.against}과 비교`),
    el("p", {}, `원천 데이터는 ${same(imp.input_changed)}. 매핑은 ${same(imp.mapping_changed)}. 고객 확장은 ${same(imp.extension_changed)}.`
      + (imp.query_contract_changed ? " 질문 정의도 바뀌었어요." : "")),
    el("table", {}, el("thead", {}, el("tr", {}, el("th", {}, "구분"), el("th", {}, "추가"), el("th", {}, "삭제"))),
      el("tbody", {}, ...Object.entries(imp.graphs).map(([g, d]) => el("tr", {}, el("td", {}, GRAPH_NAMES[g] || g),
        el("td", { class: "added" }, `+${d.added}`), el("td", { class: d.removed ? "removed" : "" }, `-${d.removed}`))))));
  const changes = (title, list) => {
    card.append(el("h3", {}, title));
    if (!list.length) { card.append(el("p", { class: "muted" }, `질문 ${imp.cases}개를 다시 물어봤는데 바뀐 답이 없어요.`)); return; }
    card.append(el("table", {}, el("thead", {}, el("tr", {}, ...["질문", "입력", "상태", "새로 생긴 답", "사라진 답"].map((h) => el("th", {}, h)))),
      el("tbody", {}, ...list.map((c) => el("tr", {}, el("td", {}, c.question_id),
        el("td", {}, Object.values(c.inputs).join(" / ")),
        el("td", {}, `${say("answer_status", c.status_before)} → ${say("answer_status", c.status_after)}`),
        el("td", { class: "added mono" }, rowsText(c.question_id, c.added_rows)),
        el("td", { class: "removed mono" }, rowsText(c.question_id, c.removed_rows)))))));
  };
  changes("지금 배포된 버전과 비교한 답의 변화", imp.vs_previous);
  if (imp.mapping_impact.comparable) changes("같은 원천에서 매핑만 바꿨을 때의 변화", imp.mapping_impact.changes);
  else card.append(el("h3", {}, "같은 원천에서 매핑만 바꿨을 때의 변화"),
    el("p", { class: "notice warn-box" }, `이번에는 비교할 수 없어요: ${imp.mapping_impact.reason}`));
  box.append(card);
}

// --- 4. 질문하고 근거 보기 -----------------------------------------------------------
function renderQuestionInputs() {
  const q = state.packages.core.questions.find((x) => x.id === $("question").value);
  $("question-inputs").replaceChildren(...q.inputs.map((i) => el("label", { class: "field" }, colName(i.name),
    el("input", { name: i.name, required: i.required,
      placeholder: i.type === "datetime_offset" ? "2026-01-02T00:00:00+09:00" : i.type === "date" ? "2026-06-30" : "" }))));
}

async function runQuestion() {
  if (!state.project) throw new Error("프로젝트를 먼저 만들어 주세요");
  const qid = $("question").value;
  const params = {};
  for (const input of $("question-inputs").querySelectorAll("input")) if (input.value) params[input.name] = input.value;
  const ans = await api("POST", `/projects/${state.project.id}/questions/${qid}/run`, { params });
  const q = state.packages.core.questions.find((x) => x.id === qid);
  const cols = q.returns.columns.map((c) => c.name);
  const answered = ans.status === "answered";
  $("answer").replaceChildren(el("div", { class: "card", "data-status": ans.status },
    el("h3", {}, `${q.question_ko} `, el("span", { class: `chip ${answered ? "ok" : "warn"}` }, say("answer_status", ans.status))),
    el("p", { class: "muted" }, `${ans.release_id} 버전에서 답했어요.`),
    ...ans.warnings.map((w) => el("p", { class: "notice warn-box", "data-code": w.code }, say("warnings", w.code, w.message))),
    ans.rows.length ? el("table", {}, el("thead", {}, el("tr", {}, ...cols.map((c) => el("th", {}, colName(c))))),
      el("tbody", {}, ...ans.rows.map((r) => el("tr", {}, ...cols.map((c) => el("td", {}, cellText(c, r[c]))))))) : null,
    el("details", {}, el("summary", {}, `근거 ${ans.evidence_refs.length}건 보기 (원천 파일의 어느 행에서 왔는지)`),
      el("div", { class: "inline" }, ...ans.evidence_refs.map((e) =>
        el("button", { class: "link", onclick: () => guard(() => showEvidence(ans.release_id, e)) }, e))))));
  $("evidence").replaceChildren();
}

async function showEvidence(release, id, target = "evidence") {
  const e = await api("GET", `/projects/${state.project.id}/releases/${release}/evidence/${id}`);
  const box = $(target);
  const keep = target === "evidence" ? [] : [...box.children].filter((c) => c.dataset.section === "node");
  box.replaceChildren(...keep, el("div", { class: "card", "data-section": "evidence" },
    el("h3", {}, target === "evidence" ? "이 답의 근거" : "근거"),
    el("dl", {},
      el("dt", {}, "어떤 사실"), el("dd", { class: "mono" }, `${e.subject} ${e.predicate} ${e.object}`),
      el("dt", {}, "어디서 왔나요"), el("dd", {}, `${e.logical_table} 표 · ${e.locator.record_index}번째 행 (${e.asset_id})`),
      el("dt", {}, "원천 값"), el("dd", { class: "mono" }, Object.entries(e.source_values).map(([k, v]) => `${k}=${v}`).join(", ")),
      el("dt", {}, "원본 확인값"), el("dd", { class: "mono" }, e.content_sha256),
      el("dt", {}, "매핑 버전"), el("dd", {}, `${e.mapping.id} v${e.mapping.version}`),
      el("dt", {}, "근거 수준"), el("dd", {}, say("basis", e.basis)),
      el("dt", {}, "근거 번호"), el("dd", { class: "mono" }, e.id))));
}

// --- 그래프 탭(U2): sigma.js + graphology, 저장소에 넣은 파일로 오프라인 동작 ------------------
const PALETTE = ["#2b5ce6", "#e5533d", "#16a37b", "#9b51e0", "#d99a00", "#0e9fbf", "#d6457a", "#6b7d12", "#8a5a44", "#5f6b7a"];
const G = { renderer: null, graph: null, summary: null, colors: {}, hidden: new Set(), selected: null, mode: null };

function classColor(cls) {
  if (!(cls in G.colors)) G.colors[cls] = PALETTE[Object.keys(G.colors).length % PALETTE.length];
  return G.colors[cls];
}

function graphReady() {
  return Boolean(state.project && state.project.active_release_id);
}

async function loadGraph() {
  $("node-panel").replaceChildren(el("p", { class: "muted" }, "노드를 누르거나 찾으면 여기에 자세히 보여 드려요."));
  $("graph-results").replaceChildren(); $("graph-start").replaceChildren(); $("graph-legend").replaceChildren();
  if (!graphReady()) {
    clearGraph();
    $("graph-note").textContent = "아직 배포된 버전이 없어요. 데이터 화면에서 RDF를 만들고 배포하면 그래프를 볼 수 있어요.";
    return;
  }
  const s = await api("GET", `/projects/${state.project.id}/graph`);
  G.summary = s; G.project = state.project.id; G.colors = {}; G.hidden = new Set(); G.selected = null;
  for (const c of s.classes) classColor(c.class);
  renderLegend(s.classes);
  if (s.full) {
    G.mode = "full";
    draw(s.nodes, s.edges);
    $("graph-note").textContent = `${s.release_id} 버전 · 노드 ${s.nodes_total}개, 연결 ${s.edges_total}개 (전체)`;
  } else {
    G.mode = "focus";
    clearGraph();
    $("graph-note").textContent = `${s.release_id} 버전 · 노드 ${s.nodes_total.toLocaleString()}개, 연결 ${s.edges_total.toLocaleString()}개. `
      + "한 번에 그리기엔 많아서, 노드를 찾거나 아래 출발점을 고르면 주변 2단계를 그려요.";
    $("graph-start").replaceChildren(el("span", { class: "muted" }, "출발점:"),
      ...s.suggestions.map((n) => el("button", { class: "ghost small", onclick: () => guard(() => openNode(n.id)) }, n.label)));
  }
  $("graph-canvas").dataset.nodes = String(s.nodes_total);
  $("graph-canvas").dataset.edges = String(s.edges_total);
}

function renderLegend(classes) {
  $("graph-legend").replaceChildren(...classes.map((c) => {
    const box = el("input", { type: "checkbox", checked: true, "aria-label": `${c.label} 보이기` });
    box.addEventListener("change", () => {
      if (box.checked) G.hidden.delete(c.class); else G.hidden.add(c.class);
      if (G.renderer) G.renderer.refresh();
    });
    const dot = el("span", { class: "dot" });
    dot.style.background = classColor(c.class);  // CSP: style 속성 대신 CSSOM
    return el("label", { class: "legend-item" }, box, dot, `${c.label} ${c.count.toLocaleString()}`);
  }));
}

function clearGraph() {
  if (G.renderer) { G.renderer.kill(); G.renderer = null; }
  G.graph = null;
  $("graph-canvas").replaceChildren();
}

function draw(nodes, edges, focus) {
  clearGraph();
  const g = new graphology.MultiDirectedGraph();
  const n = nodes.length;
  nodes.forEach((x, i) => {  // 원 위에서 시작해 힘 배치(같은 자료면 같은 그림)
    const a = (2 * Math.PI * i) / Math.max(n, 1);
    g.addNode(x.id, { label: x.label, x: Math.cos(a), y: Math.sin(a), cls: x.class,
      size: Math.min(4 + Math.sqrt(x.degree) * 2.2, 18), color: classColor(x.class) });
  });
  for (const e of edges) g.addEdge(e.source, e.target, { label: e.label, size: 1, color: "#b9c1cc" });
  if (n > 1) {
    const fa2 = graphologyLibrary.layoutForceAtlas2;
    fa2.assign(g, { iterations: n > 300 ? 120 : 250, settings: { ...fa2.inferSettings(g), barnesHutOptimize: n > 300 } });
  }
  G.graph = g;
  const fg = getComputedStyle(document.body).getPropertyValue("--fg").trim() || "#191f28";
  try {
    G.renderer = new Sigma(g, $("graph-canvas"), {
      labelColor: { color: fg }, labelRenderedSizeThreshold: n > 150 ? 9 : 4, renderEdgeLabels: false,
      allowInvalidContainer: true,  // 탭이 숨겨진 동안 창 크기가 바뀌어도 오류 없이 기다린다
      nodeReducer: (key, attr) => {
        const out = { ...attr };
        if (G.hidden.has(attr.cls)) out.hidden = true;
        if (G.selected) {
          if (key === G.selected) { out.highlighted = true; out.size = attr.size + 4; }
          else if (!g.areNeighbors(key, G.selected)) { out.color = "#d5dae1"; out.label = ""; }
        }
        return out;
      },
      edgeReducer: (key, attr) => {
        const out = { ...attr };
        const [s, t] = g.extremities(key);
        if (G.hidden.has(g.getNodeAttribute(s, "cls")) || G.hidden.has(g.getNodeAttribute(t, "cls"))) out.hidden = true;
        if (G.selected && s !== G.selected && t !== G.selected) out.color = "#eceff3";
        return out;
      },
    });
    G.renderer.on("clickNode", ({ node }) => guard(() => openNode(node)));
    G.renderer.on("clickStage", () => { G.selected = null; G.renderer.refresh(); });
  } catch (err) {
    $("graph-canvas").replaceChildren(el("p", { class: "notice warn-box" },
      "이 브라우저에서는 그림을 그릴 수 없어요(WebGL 필요). 노드 찾기와 오른쪽 자세히 보기는 쓸 수 있어요."));
  }
  if (focus) select(focus);
}

function select(iri) {
  G.selected = iri;
  if (G.renderer && G.graph && G.graph.hasNode(iri)) {
    const d = G.renderer.getNodeDisplayData(iri);
    if (d) G.renderer.getCamera().animate({ x: d.x, y: d.y, ratio: 0.6 }, { duration: 300 });
    G.renderer.refresh();
  }
}

// 노드 열기: 전체 그림이면 고르고, 큰 그래프면 그 노드 주변 2단계를 다시 그린다. 오른쪽에 자세히.
async function openNode(iri) {
  if (G.mode === "focus" && !(G.graph && G.graph.hasNode(iri))) {
    const nb = await api("GET", `/projects/${state.project.id}/graph/neighborhood?focus=${encodeURIComponent(iri)}`);
    draw(nb.nodes, nb.edges, iri);
    $("graph-note").textContent = `${nb.release_id} 버전 · 고른 노드 주변 2단계: 노드 ${nb.nodes.length}개, 연결 ${nb.edges.length}개`
      + (nb.omitted ? ` · 많아서 ${nb.omitted}개는 뺐어요` : "");
  } else {
    select(iri);
  }
  await showNodePanel(iri);
}

async function showNodePanel(iri) {
  const d = await api("GET", `/projects/${state.project.id}/graph/node?iri=${encodeURIComponent(iri)}`);
  const evButtons = (ids) => ids.map((id) => el("button", { class: "link", onclick: () => guard(() => showEvidence(d.release_id, id, "node-evidence")) }, "근거"));
  const panel = $("node-panel");
  panel.replaceChildren(el("div", { "data-section": "node", "data-iri": d.id },
    el("h3", {}, d.label), el("p", { class: "muted" }, d.classes.join(", ")),
    el("h4", {}, "값"),
    d.values.length ? el("table", {}, el("tbody", {}, ...d.values.map((v) => el("tr", {},
      el("th", {}, propLabel(v.label)), el("td", {}, v.value), el("td", { class: "nowrap" }, ...evButtons(v.evidence_ids)))))) : el("p", { class: "muted" }, "값이 없어요."),
    el("h4", {}, `연결 ${d.links.length}개`),
    el("ul", { class: "links" }, ...d.links.map((l) => el("li", {},
      el("span", { class: "muted" }, l.direction === "out" ? `${l.label} →` : `← ${l.label}`), " ",
      el("button", { class: "link", onclick: () => guard(() => openNode(l.node)) }, l.node_label)))),
    el("p", { class: "muted" }, `이 노드의 사실 근거 ${d.evidence_ids.length}건 · '근거'를 누르면 원천 행을 보여 드려요.`),
    el("div", { id: "node-evidence" })));
}

let searchTimer = null;
function onSearch() {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => guard(async () => {
    const q = $("graph-search").value.trim();
    if (!q || !graphReady()) { $("graph-results").replaceChildren(); return; }
    const r = await api("GET", `/projects/${state.project.id}/graph/search?q=${encodeURIComponent(q)}`);
    $("graph-results").replaceChildren(...(r.results.length ? r.results.map((n) => el("button", { role: "option",
      class: "hit", "data-iri": n.id, onclick: () => guard(async () => { $("graph-results").replaceChildren(); await openNode(n.id); }) },
      n.label)) : [el("p", { class: "muted" }, "찾은 노드가 없어요.")]));
  }), 200);
}

function updateExportButtons() {
  const ready = graphReady();
  for (const id of ["export-obsidian", "export-neo4j", "export-protege", "export-provenance"]) $(id).disabled = !ready;
  $("provenance-note").textContent = "";
  if (ready) guard(async () => {  // E1: 필수 증빙 완비율
    const s = await api("GET", `/projects/${state.project.id}/releases/${state.project.active_release_id}/provenance/summary`);
    const miss = s.items.filter((i) => i.missing.length);
    $("provenance-note").textContent = `필수 증빙 완비율 ${s.complete}/${s.approvals_total}건`
      + (miss.length ? ` · 빠진 것: ${miss.map((i) => `${i.id}(${i.missing.join(", ")})`).join("; ")}` : " · 빠진 것 없음");
  });
  $("export-note").textContent = ready ? `${state.project.active_release_id} 버전을 내보내요.` : "아직 배포된 버전이 없어요. 배포하면 받을 수 있어요.";
}

async function downloadZip(path, filename, message) {
  const res = await fetch(path, { headers: { "X-Foundry-Client": "ui" } });
  if (!res.ok) {
    const data = await res.json();
    throw new Error(say("errors", data.code, data.message));
  }
  const url = URL.createObjectURL(await res.blob());
  const a = el("a", { href: url, download: filename });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
  toast(message);
}

async function exportNeo4j() {
  await downloadZip(`/projects/${state.project.id}/export/neo4j`,
    `${state.project.id}-${state.project.active_release_id}-neo4j.zip`, "Neo4j 파일을 받았어요. README를 보고 적재해 주세요");
}

async function exportProtege() {
  await downloadZip(`/projects/${state.project.id}/export/protege`,
    `${state.project.id}-${state.project.active_release_id}-protege.zip`, "Protégé 파일을 받았어요. 압축을 풀고 release.ttl을 여세요");
}

async function exportProvenance() {
  const rel = state.project.active_release_id;
  await downloadZip(`/projects/${state.project.id}/releases/${rel}/provenance`,
    `${state.project.id}-${rel}-provenance.zip`, "증빙 파일을 받았어요. provenance.ttl은 PROV-O 형식이에요");
}

async function exportObsidian() {
  const res = await fetch(`/projects/${state.project.id}/export/obsidian`, { headers: { "X-Foundry-Client": "ui" } });
  if (!res.ok) {
    const data = await res.json();
    throw new Error(say("errors", data.code, data.message));
  }
  const url = URL.createObjectURL(await res.blob());
  const a = el("a", { href: url, download: `${state.project.id}-${state.project.active_release_id}-obsidian.zip` });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
  toast("옵시디언 파일을 받았어요. 압축을 풀어 볼트로 여세요");
}

// --- 시작 ---------------------------------------------------------------------
function selectTab(name) {
  for (const b of document.querySelectorAll(".tabs button")) b.setAttribute("aria-selected", String(b.dataset.tab === name));
  for (const b of document.querySelectorAll("#more-menu button")) b.classList.toggle("current", b.dataset.tab === name);
  $("more-button").classList.toggle("current", !["data", "graph"].includes(name));
  for (const s of document.querySelectorAll(".tab")) s.hidden = s.id !== `tab-${name}`;
  closeMenu();
  if (name === "graph") guard(async () => {
    const same = G.summary && state.project && G.project === state.project.id && G.summary.release_id === state.project.active_release_id;
    if (G.renderer && same) G.renderer.refresh();
    else await loadGraph();
  });
  if (name === "export") updateExportButtons();
}

function closeMenu() {
  $("more-menu").hidden = true;
  $("more-button").setAttribute("aria-expanded", "false");
}

function tableFromFileName(name) {
  const stem = name.replace(/\.csv$/i, "");
  return state.packages.core.tables.includes(stem) ? stem : null;
}

async function uploadFiles(files) {
  if (!state.project) throw new Error("프로젝트를 먼저 만들어 주세요");
  const ns = $("up-ns").value.trim();
  if (!ns) throw new Error("원천 계통(키 공간)을 적어 주세요");
  let done = 0;
  for (const file of files) {
    const t = tableFromFileName(file.name);
    if (!t) { toast(`${file.name}: 파일 이름이 표 이름과 달라요. 아래에서 표를 골라 올려 주세요`, true); continue; }
    await upload(t, ns, await file.arrayBuffer());
    done += 1;
  }
  if (done) toast(`표 ${done}개를 올렸어요`);
  await loadSources(); markSteps();
}

async function init() {
  state.msg = await api("GET", "/static/messages.json");
  state.packages = await api("GET", "/packages");
  fill($("industry"), state.packages.industries.map((p) => [p.id, p.id]));
  state.industry = $("industry").value;
  fill($("up-table"), state.packages.core.tables.map((t) => [t, t]));
  renderQuestions();
  renderPackage();
  renderQuestionInputs();
  await refreshAll();

  for (const b of document.querySelectorAll(".tabs button, #more-menu button"))
    b.addEventListener("click", () => selectTab(b.dataset.tab));
  $("more-button").addEventListener("click", (ev) => {
    ev.stopPropagation();
    const open = $("more-menu").hidden;
    $("more-menu").hidden = !open;
    $("more-button").setAttribute("aria-expanded", String(open));
  });
  document.addEventListener("click", (ev) => { if (!ev.target.closest(".more")) closeMenu(); });
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closeMenu(); });
  $("industry").addEventListener("change", () => { state.industry = $("industry").value; renderPackage(); renderQuestions(); });
  $("sample").addEventListener("change", () => { $("sample-note").textContent = sample().note; $("up-ns").value = sample().key_namespace; });
  $("project").addEventListener("change", () => guard(async () => { await refreshAll(); $("run-result").replaceChildren(); }));
  $("question").addEventListener("change", renderQuestionInputs);
  $("new-project").addEventListener("submit", (ev) => { ev.preventDefault(); guard(async () => {
    const p = await api("POST", "/projects", { name: $("new-name").value, mode: $("new-mode").value });
    $("new-name").value = ""; await loadProjects(p.id); await refreshAll(); toast(`프로젝트 '${p.name}'을 만들었어요`);
    selectTab("data");
  }); });
  $("quick-demo").addEventListener("click", () => guard(quickDemo));
  $("upload-form").addEventListener("submit", (ev) => { ev.preventDefault(); guard(async () => {
    if (!state.project) throw new Error("프로젝트를 먼저 만들어 주세요");
    const file = $("up-file").files[0];
    await upload($("up-table").value, $("up-ns").value, await file.arrayBuffer());
    toast(`${file.name}을 올렸어요`); await loadSources(); markSteps();
  }); });
  const drop = $("drop");
  for (const t of ["dragenter", "dragover"]) drop.addEventListener(t, (ev) => { ev.preventDefault(); drop.classList.add("over"); });
  for (const t of ["dragleave", "drop"]) drop.addEventListener(t, () => drop.classList.remove("over"));
  drop.addEventListener("drop", (ev) => { ev.preventDefault(); guard(() => uploadFiles([...ev.dataTransfer.files])); });
  $("compile").addEventListener("click", () => guard(compileRun));
  $("recompile").addEventListener("click", () => guard(async () => { selectTab("data"); await compileRun(); }));
  $("propose").addEventListener("click", () => guard(propose));
  $("queue-button").addEventListener("click", () => guard(loadQueue));
  $("knowledge-form").addEventListener("submit", (ev) => { ev.preventDefault(); guard(searchKnowledge); });
  $("rule-drafts-button").addEventListener("click", () => guard(showRuleDrafts));
  $("query-form").addEventListener("submit", (ev) => { ev.preventDefault(); guard(runQuestion); });
  $("graph-search").addEventListener("input", onSearch);
  $("export-obsidian").addEventListener("click", () => guard(exportObsidian));
  $("export-neo4j").addEventListener("click", () => guard(exportNeo4j));
  $("export-protege").addEventListener("click", () => guard(exportProtege));
  $("export-provenance").addEventListener("click", () => guard(exportProvenance));
}

guard(init);
