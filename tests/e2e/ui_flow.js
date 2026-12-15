// U2 화면 시연 흐름(데이터·그래프 두 탭 + 더보기):
// 데이터 탭에서 데모로 RDF 만들기 → RDF 받기 → 배포 → (확장 샘플) 확인 카드 → 더보기·매핑 확인에서 후보 승인
// → 다시 만들기 → 더보기·버전 비교에서 배포 → 더보기·고정 질문과 근거 → 그래프 탭(노드 찾기·패널·근거)
// → 더보기·내보내기(옵시디언) → 휴대폰 폭에서 가로 넘침 없음.
// 사용: node tests/e2e/ui_flow.js <서버 URL> <업종 패키지> <확장 샘플|-> <질문> <입력 JSON> <찾을 노드 문자열> [스크린샷 폴더]
//   확장 샘플: 후보 제안 전에 추가로 올릴 샘플(매니페스트 review_demo.extension_sample). '-'면 기본 샘플만 쓴다.
// 결과는 마지막 줄에 JSON으로 출력한다. 외부 네트워크를 쓰지 않는다.
const { chromium } = require("playwright");
const crypto = require("crypto");
const fs = require("fs");

(async () => {
  const [url, industry, extSample, question, inputsJson, findText, shots] = process.argv.slice(2);
  const inputs = JSON.parse(inputsJson);
  const errors = [];
  const browser = await chromium.launch();
  const page = await browser.newPage({ acceptDownloads: true, viewport: { width: 1280, height: 900 }, deviceScaleFactor: shots ? 2 : 1 });
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  const shot = async (name) => { if (shots) await page.screenshot({ path: `${shots}/${industry}-${name}.png`, fullPage: true }); };
  const more = async (tab) => { await page.click("#more-button"); await page.click(`#more-menu button[data-tab=${tab}]`); };
  const relOf = async () => (await page.innerText("#run-result")).match(/rel-\d+/)[0];
  const out = { industry, clicks_to_rdf: 0 };
  try {
    await page.goto(url);
    await page.waitForFunction(() => document.querySelector("#industry").options.length > 0);
    await page.selectOption("#industry", industry); out.clicks_to_rdf += 1;
    await page.click("#quick-demo"); out.clicks_to_rdf += 1;
    await page.waitForSelector("#run-result [data-status]", { timeout: 90000 });
    out.base = await page.getAttribute("#run-result [data-status]", "data-status");
    out.quality = Number(await page.getAttribute("#run-result [data-score]", "data-score"));
    out.stats = await page.innerText("#run-result [data-section=stats]");
    out.replay = await page.innerText("#run-result [data-section=replay]");  // X2
    const baseRel = await relOf();
    const [rdf] = await Promise.all([page.waitForEvent("download"), page.click("#run-result [data-action=rdf]")]);
    out.clicks_to_rdf += 1;
    out.rdf_name = rdf.suggestedFilename();
    out.rdf_size = fs.statSync(await rdf.path()).size;
    await shot("1-data");
    await page.fill("#run-result [aria-label='배포 사유']", "기준 릴리스");
    await page.click("#run-result [data-action=deploy]");
    await page.waitForFunction((r) => document.querySelector("#active").textContent.endsWith(r), baseRel);
    await more("review");
    out.sources = await page.locator("#sources tbody tr").count();
    await page.click("button[data-tab=data]");

    if (extSample !== "-") {
      await page.selectOption("#sample", extSample);
      await page.click("#quick-demo");
      await page.waitForFunction((r) => { const m = document.querySelector("#run-result").textContent.match(/rel-\d+/);
        return !m || m[0] !== r; }, baseRel);
      out.ext_first = await page.getAttribute("#run-result [data-status]", "data-status");  // 처음 보는 열 → 막힘
    }
    await more("review");
    await page.click("#propose");
    await page.waitForFunction(() => document.querySelectorAll("#proposals tbody tr").length >= 4);
    out.proposals = await page.locator("#proposals tbody tr").count();
    await page.click("#queue-button");  // Q8: 결과가 바뀌는 후보부터
    await page.waitForSelector("#queue [data-section=queue]", { timeout: 60000 });
    out.queue = await page.innerText("#queue [data-section=queue]");
    if (await page.isVisible("#knowledge-card")) {  // R2a: 지식 문서가 있는 업종만
      await page.click("#rule-drafts-button");
      await page.waitForSelector("#knowledge-results [data-section=rule-drafts]");
      out.rule_drafts = await page.innerText("#knowledge-results [data-section=rule-drafts]");
    }
    await page.click("button[data-tab=data]");
    out.check = await page.innerText("#check");  // '확인이 필요해요 n건' 카드
    await page.click("#check button");
    for (let i = 0; i < 3; i++) {
      const row = page.locator("#proposals tbody tr[data-basis=source_observed]").filter({ has: page.locator("button") }).first();
      await row.locator("button", { hasText: "승인" }).click();
      await page.waitForFunction((n) => document.querySelectorAll("#proposals td.ok").length >= n, i + 1);
    }
    out.hypothesis_state = await page.getAttribute("#proposals tbody tr[data-basis=hypothesis]", "data-state");
    await shot("2-review");
    await page.click("#recompile");
    await page.waitForFunction((r) => { const m = document.querySelector("#run-result").textContent.match(/rel-\d+/);
      return m && m[0] !== r; }, baseRel);
    out.extension = await page.getAttribute("#run-result [data-status]", "data-status");
    const extRel = await relOf();

    await more("releases");
    await page.locator("#releases tbody tr", { hasText: extRel }).locator("button").click();
    await page.waitForSelector("#release-detail [data-section=impact]");
    out.impact = await page.innerText("#release-detail");
    await shot("3-releases");
    await page.fill("#release-detail input", "확장 배포");
    await page.click("#release-detail button.primary");
    await page.waitForFunction((r) => document.querySelector("#active").textContent.endsWith(r), extRel);
    out.active = await page.innerText("#active");

    await more("query");
    await page.selectOption("#question", question);
    for (const [k, v] of Object.entries(inputs)) await page.fill(`#question-inputs input[name=${k}]`, v);
    await page.click("#query-form button");
    await page.waitForSelector("#answer .card");
    out.answer_status = await page.getAttribute("#answer .card", "data-status");
    await page.locator("#answer summary").click();
    await page.locator("#answer button.link").first().click();
    await page.waitForSelector("#evidence .card");
    out.evidence = await page.innerText("#evidence .card");
    await shot("4-query");

    await page.click("button[data-tab=graph]");
    await page.waitForFunction(() => document.querySelector("#graph-canvas").dataset.nodes);
    out.graph_nodes = Number(await page.getAttribute("#graph-canvas", "data-nodes"));
    out.graph_edges = Number(await page.getAttribute("#graph-canvas", "data-edges"));
    out.graph_canvas = await page.locator("#graph-canvas canvas").count();
    await page.fill("#graph-search", findText);
    await page.waitForSelector("#graph-results .hit");
    out.graph_hit = await page.getAttribute("#graph-results .hit", "data-iri");
    await page.click("#graph-results .hit");
    await page.waitForSelector("#node-panel [data-section=node]");
    out.node_panel = await page.innerText("#node-panel [data-section=node]");
    await page.locator("#node-panel button.link", { hasText: "근거" }).first().click();
    await page.waitForSelector("#node-evidence [data-section=evidence]");
    out.node_evidence = await page.innerText("#node-evidence [data-section=evidence]");
    await shot("5-graph");

    await more("export");
    await page.waitForFunction(() => document.querySelector("#provenance-note").textContent.length > 0);
    out.provenance = await page.innerText("#provenance-note");  // E1
    const [download] = await Promise.all([page.waitForEvent("download"), page.click("#export-obsidian")]);
    out.download_name = download.suggestedFilename();
    out.download_sha256 = crypto.createHash("sha256").update(fs.readFileSync(await download.path())).digest("hex");

    await page.setViewportSize({ width: 390, height: 844 });
    for (const tab of ["data", "graph"]) {
      await page.click(`button[data-tab=${tab}]`);
      await page.waitForTimeout(300);
      if (await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1)) out[`overflow_${tab}`] = true;
    }
    await shot("6-mobile");
  } catch (e) {
    out.failure = String(e);
  }
  out.errors = errors;
  await browser.close();
  console.log(JSON.stringify(out));
})();
