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
  const done = { upload: state.sources.length > 0, review: state.releases.length > 0,
    releases: Boolean(state.project && state.project.active_release_id), query: false, graph: false };
  for (const b of document.querySelectorAll(".steps button")) b.classList.toggle("done", done[b.dataset.tab]);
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
  table("mapping", p.mapping.columns.map((c) => el("tr", {},
    el("td", {}, el("span", { class: "mono" }, c.input.header)),
    el("td", {}, c.target.field ? colName(c.target.field) : `확장: ${c.target.extension_property}`),
    el("td", {}, c.target.table),
    el("td", {}, ({ identity: "그대로", trim: "앞뒤 공백 제거", parse_iso_datetime: "시각을 UTC로", enum_lookup: "값 변환표" })[c.transform]
      + (c.enum_table ? ` (${c.enum_table})` : "")))));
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
    el("p", {}, out.release_id ? `배포 대기 버전 ${out.release_id}이 만들어졌어요. 3단계에서 바뀐 점을 확인하고 배포해 주세요.`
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
  if (out.quality) box.append(qualityCard(out.quality, null));
  $("run-result").replaceChildren(box);
  await loadReleases(); markSteps();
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

// --- 관계 그림·옵시디언 내보내기 ---------------------------------------------------------
const SVG_NS = "http://www.w3.org/2000/svg";
function svg(tag, attrs = {}, text) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  if (text !== undefined) node.textContent = text;
  return node;
}

async function loadTrace() {
  $("trace").replaceChildren(); $("trace-evidence").replaceChildren();
  if (!state.project || !state.project.active_release_id) {
    fill($("trace-focus"), []);
    $("trace-note").textContent = "아직 배포된 버전이 없어요. 3단계에서 배포하면 그림을 볼 수 있어요.";
    $("export-obsidian").disabled = true;
    $("export-neo4j").disabled = true;
    $("export-protege").disabled = true;
    return;
  }
  $("export-obsidian").disabled = false;
  $("export-neo4j").disabled = false;
  $("export-protege").disabled = false;
  const list = await api("GET", `/projects/${state.project.id}/trace`);
  const keep = $("trace-focus").value;
  fill($("trace-focus"), list.focus.map((f) => [f.iri, f.title]), keep);
  $("trace-note").textContent = list.focus.length ? `${list.release_id} 버전 기준이에요.` : "그릴 로트가 없어요.";
  if (list.focus.length) await drawTrace($("trace-focus").value);
}

async function drawTrace(focus) {
  const t = await api("GET", `/projects/${state.project.id}/trace?focus=${encodeURIComponent(focus)}`);
  const W = 220, H = 52, GX = 350, GY = 72, pos = {};
  const cols = {};
  for (const n of t.nodes) (cols[n.depth] = cols[n.depth] || []).push(n);
  const rows = Math.max(...Object.values(cols).map((c) => c.length));
  for (const [d, members] of Object.entries(cols)) {
    const top = ((rows - members.length) * GY) / 2;
    members.forEach((n, i) => { pos[n.id] = { x: 12 + Number(d) * GX, y: 12 + top + i * GY }; });
  }
  const width = 24 + (Object.keys(cols).length - 1) * GX + W, height = 24 + (rows - 1) * GY + H;
  const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": `${t.title} 추적 경로` });
  const marker = svg("marker", { id: "trace-arrow", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 6, markerHeight: 6,
    orient: "auto-start-reverse" });
  marker.append(svg("path", { d: "M0 0L10 5L0 10z", class: "arrow" }));
  const defs = svg("defs"); defs.append(marker); root.append(defs);
  const usedLabel = {};
  for (const e of t.edges) {
    const a = pos[e.from], b = pos[e.to];
    let d, lx, ly;
    if (a.x === b.x) {  // 같은 열: 오른쪽으로 돌아가는 곡선
      const x = a.x + W, bend = x + 36;
      d = `M${x} ${a.y + H / 2}C${bend} ${a.y + H / 2} ${bend} ${b.y + H / 2} ${x} ${b.y + H / 2}`;
      lx = bend + 2; ly = (a.y + b.y) / 2 + H / 2;
    } else {
      const [l, r, rev] = a.x < b.x ? [a, b, false] : [b, a, true];
      const x1 = l.x + W, x2 = r.x, y1 = l.y + H / 2, y2 = r.y + H / 2, mx = (x1 + x2) / 2;
      d = rev ? `M${x2} ${y2}C${mx} ${y2} ${mx} ${y1} ${x1} ${y1}` : `M${x1} ${y1}C${mx} ${y1} ${mx} ${y2} ${x2} ${y2}`;
      // 이름표는 오른쪽 상자 바로 앞에 둔다(한 상자에서 여러 갈래로 퍼져도 줄마다 따로 놓인다)
      [lx, ly] = [x2 - 6, y2 - 6];
    }
    root.append(svg("path", { d, class: "edge", "marker-end": "url(#trace-arrow)", "data-predicate": e.predicate }));
    const slot = `${lx},${ly}`;  // 같은 자리에 이름표가 겹치면 위로 한 줄씩 올린다
    ly -= 12 * (usedLabel[slot] || 0); usedLabel[slot] = (usedLabel[slot] || 0) + 1;
    root.append(svg("text", { x: lx, y: ly, class: "edge-label", "text-anchor": a.x === b.x ? "start" : "end" }, e.label));
  }
  for (const n of t.nodes) {
    const p = pos[n.id];
    const g = svg("g", { class: n.depth === 0 ? "node focus" : "node", tabindex: 0, "data-iri": n.iri });
    g.append(svg("rect", { x: p.x, y: p.y, width: W, height: H, rx: 10 }));
    g.append(svg("text", { x: p.x + 12, y: p.y + 20, class: "kind" }, n.class_label));
    const name = n.title.startsWith(n.class_label) ? n.title.slice(n.class_label.length).trim() : n.title;
    g.append(svg("text", { x: p.x + 12, y: p.y + 40, class: "name" }, name.length > 24 ? `${name.slice(0, 23)}…` : name));
    g.append(svg("title", {}, n.title));
    const open = () => showNode(t, n);
    g.addEventListener("click", open);
    g.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); open(); } });
    root.append(g);
  }
  $("trace").replaceChildren(root);
  $("trace-note").textContent = `${t.release_id} 버전 기준 · 개체 ${t.nodes.length}개, 관계 ${t.edges.length}개` +
    (t.omitted ? ` · 관계가 많아 ${t.omitted}개는 그림에서 뺐어요` : "");
}

function showNode(t, n) {
  $("trace-evidence").replaceChildren(el("div", { class: "card", "data-section": "node" },
    el("h3", {}, n.title),
    el("p", { class: "muted" }, "이 개체에 대한 사실의 근거예요. 번호를 누르면 원천 행을 보여 줘요."),
    el("div", { class: "inline" }, n.evidence_ids.map((id) =>
      el("button", { class: "link", onclick: () => guard(() => showEvidence(t.release_id, id, "trace-evidence")) }, id)))));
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
  for (const b of document.querySelectorAll(".steps button")) b.setAttribute("aria-selected", String(b.dataset.tab === name));
  for (const s of document.querySelectorAll(".tab")) s.hidden = s.id !== `tab-${name}`;
  if (name === "graph") guard(loadTrace);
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

  for (const b of document.querySelectorAll(".steps button")) b.addEventListener("click", () => selectTab(b.dataset.tab));
  $("industry").addEventListener("change", () => { state.industry = $("industry").value; renderPackage(); renderQuestions(); });
  $("sample").addEventListener("change", () => { $("sample-note").textContent = sample().note; $("up-ns").value = sample().key_namespace; });
  $("project").addEventListener("change", () => guard(refreshAll));
  $("question").addEventListener("change", renderQuestionInputs);
  $("new-project").addEventListener("submit", (ev) => { ev.preventDefault(); guard(async () => {
    const p = await api("POST", "/projects", { name: $("new-name").value, mode: $("new-mode").value });
    $("new-name").value = ""; await loadProjects(p.id); await refreshAll(); toast(`프로젝트 '${p.name}'을 만들었어요`);
  }); });
  $("load-sample").addEventListener("click", () => guard(loadSample));
  $("upload-form").addEventListener("submit", (ev) => { ev.preventDefault(); guard(async () => {
    if (!state.project) throw new Error("프로젝트를 먼저 만들어 주세요");
    const file = $("up-file").files[0];
    await upload($("up-table").value, $("up-ns").value, await file.arrayBuffer());
    toast(`${file.name}을 올렸어요`); await loadSources(); markSteps();
  }); });
  $("propose").addEventListener("click", () => guard(propose));
  $("compile").addEventListener("click", () => guard(compileRun));
  $("query-form").addEventListener("submit", (ev) => { ev.preventDefault(); guard(runQuestion); });
  $("trace-focus").addEventListener("change", () => guard(() => drawTrace($("trace-focus").value)));
  $("export-obsidian").addEventListener("click", () => guard(exportObsidian));
  $("export-neo4j").addEventListener("click", () => guard(exportNeo4j));
  $("export-protege").addEventListener("click", () => guard(exportProtege));
}

guard(init);
