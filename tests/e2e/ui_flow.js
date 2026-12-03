// T3 로컬 화면 시연 흐름: 업로드 → 매핑 검토(후보 승인) → 컴파일 → 릴리스 비교·활성화 → 질의·출처
// → (V1) 관계 그림·근거 → 옵시디언 파일 받기.
// 사용: node tests/e2e/ui_flow.js <서버 URL> <업종 패키지> <확장 샘플|-> <질문> <입력 JSON> [스크린샷 폴더]
//   확장 샘플: 후보 제안 전에 추가로 올릴 샘플(매니페스트 review_demo.extension_sample). '-'면 기본 샘플만 쓴다.
// 결과는 마지막 줄에 JSON으로 출력한다. 외부 네트워크를 쓰지 않는다.
const { chromium } = require("playwright");
const crypto = require("crypto");
const fs = require("fs");

(async () => {
  const [url, industry, extSample, question, inputsJson, shots] = process.argv.slice(2);
  const inputs = JSON.parse(inputsJson);
  const errors = [];
  const browser = await chromium.launch();
  const page = await browser.newPage({ acceptDownloads: true, viewport: { width: 1280, height: 900 }, deviceScaleFactor: shots ? 2 : 1 });
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  const shot = async (name) => { if (shots) await page.screenshot({ path: `${shots}/${industry}-${name}.png`, fullPage: true }); };
  const out = { industry };
  try {
    await page.goto(url);
    await page.fill("#new-name", `${industry} 시연`);
    await page.click("#new-project button");
    await page.waitForFunction(() => document.querySelector("#project").options.length > 0);
    await page.selectOption("#industry", industry);
    await page.click("#load-sample");
    await page.waitForFunction(() => document.querySelector("#toast").textContent.includes("올렸어요"));
    out.sources = await page.locator("#sources tbody tr").count();
    await shot("1-upload");

    await page.click("button[data-tab=review]");
    await page.click("#compile");
    await page.waitForSelector("#run-result strong");
    out.base = await page.getAttribute("#run-result strong", "data-status");
    const baseRel = (await page.innerText("#run-result")).match(/rel-\d+/)[0];
    await page.click("button[data-tab=releases]");
    await page.locator("#releases tbody tr", { hasText: baseRel }).locator("button").click();
    await page.waitForSelector("#release-detail .card");
    await page.fill("#release-detail input", "기준 릴리스");
    await page.click("#release-detail button.primary");
    await page.waitForFunction((r) => document.querySelector("#active").textContent.endsWith(r), baseRel);

    if (extSample !== "-") {
      await page.click("button[data-tab=upload]");
      await page.selectOption("#sample", extSample);
      await page.click("#load-sample");
      await page.waitForFunction(() => document.querySelectorAll("#toast div").length >= 1);
      await page.waitForTimeout(300);
    }
    await page.click("button[data-tab=review]");
    await page.click("#propose");
    await page.waitForFunction(() => document.querySelectorAll("#proposals tbody tr").length >= 4);
    out.proposals = await page.locator("#proposals tbody tr").count();
    for (let i = 0; i < 3; i++) {
      const row = page.locator("#proposals tbody tr[data-basis=source_observed]").filter({ has: page.locator("button") }).first();
      await row.locator("button", { hasText: "승인" }).click();
      await page.waitForFunction((n) => document.querySelectorAll("#proposals td.ok").length >= n, i + 1);
    }
    out.hypothesis_state = await page.getAttribute("#proposals tbody tr[data-basis=hypothesis]", "data-state");
    await page.click("#compile");
    await page.waitForFunction((r) => { const m = document.querySelector("#run-result").textContent.match(/rel-\d+/);
      return m && m[0] !== r; }, baseRel);
    out.extension = await page.getAttribute("#run-result strong", "data-status");
    const extRel = (await page.innerText("#run-result")).match(/rel-\d+/)[0];
    await shot("2-review");

    await page.click("button[data-tab=releases]");
    await page.locator("#releases tbody tr", { hasText: extRel }).locator("button").click();
    await page.waitForSelector("#release-detail [data-section=impact]");
    out.impact = await page.innerText("#release-detail");
    await shot("3-releases");
    await page.fill("#release-detail input", "확장 배포");
    await page.click("#release-detail button.primary");
    await page.waitForFunction((r) => document.querySelector("#active").textContent.endsWith(r), extRel);
    out.active = await page.innerText("#active");

    await page.click("button[data-tab=query]");
    await page.selectOption("#question", question);
    for (const [k, v] of Object.entries(inputs)) await page.fill(`#question-inputs input[name=${k}]`, v);
    await page.click("#query-form button");
    await page.waitForSelector("#answer .card");
    out.answer = await page.innerText("#answer .card");
    out.answer_status = await page.getAttribute("#answer .card", "data-status");
    await page.locator("#answer summary").click();
    await page.locator("#answer button.link").first().click();
    await page.waitForSelector("#evidence .card");
    out.evidence = await page.innerText("#evidence .card");
    await shot("4-query");

    await page.click("button[data-tab=graph]");
    await page.waitForSelector("#trace svg .node.focus");
    out.trace_nodes = await page.locator("#trace svg .node").count();
    out.trace_edges = await page.locator("#trace svg path.edge").count();
    out.trace_focus = await page.inputValue("#trace-focus");
    await page.locator("#trace svg .node.focus").click();
    await page.locator("#trace-evidence button.link").first().click();
    await page.waitForSelector("#trace-evidence [data-section=evidence]");
    out.trace_evidence = await page.innerText("#trace-evidence [data-section=evidence]");
    await shot("5-graph");
    const [download] = await Promise.all([page.waitForEvent("download"), page.click("#export-obsidian")]);
    out.download_name = download.suggestedFilename();
    out.download_sha256 = crypto.createHash("sha256").update(fs.readFileSync(await download.path())).digest("hex");
  } catch (e) {
    out.failure = String(e);
  }
  out.errors = errors;
  await browser.close();
  console.log(JSON.stringify(out));
})();
