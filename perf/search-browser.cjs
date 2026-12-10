// Mobile UI measurements. Point PERF_ORIGIN and the authentication settings at the same local fixture.
const {launch, context, login, origin} = require("./browser.cjs");
const repeats = Number(process.env.PERF_REPEATS || 5);
const email = process.env.PERF_EMAIL || "demo-misha@mai.education";
const rows = new Map();
const sessions = new WeakMap();

async function taskTime(page) {
  const {metrics} = await sessions.get(page).send("Performance.getMetrics");
  return metrics.find(m => m.name === "TaskDuration").value * 1000;
}

function record(name, row) {
  if (!rows.has(name)) rows.set(name, []);
  rows.get(name).push(row);
}

async function navigate(page, path, selector) {
  await page.goto(origin + path, {waitUntil: "domcontentloaded"});
  await page.locator(selector).first().waitFor({state: "attached"});
  const row = await page.evaluate(async () => {
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const nav = performance.getEntriesByType("navigation")[0];
    const now = performance.now();
    return {visibleMs: now, renderMs: now - nav.responseEnd, responseMs: nav.responseEnd - nav.requestStart,
      htmlBytes: nav.decodedBodySize};
  });
  // Chromium restarts the document's task counter on navigation.
  row.mainThreadMs = await taskTime(page);
  return row;
}

async function search(page, scenario, act, empty = false) {
  // Capture the real DOM input and wait for the first new batch. This includes the UI debounce.
  await page.evaluate(() => {
    const form = document.querySelector("#map-filters");
    const mark = () => { window.perfFilterStart = performance.now(); };
    form.addEventListener("input", mark, true);
    form.addEventListener("change", mark, true);
    window.perfFirstResult = new Promise((resolve, reject) => {
      const timeout = setTimeout(() => reject(Error("The filter did not produce a first batch")), 15000);
      function result(event) {
        if (!event.detail.first || window.perfFilterStart === undefined) return;
        form.removeEventListener("input", mark, true);
        form.removeEventListener("change", mark, true);
        document.removeEventListener("map:matches", result);
        const start = window.perfFilterStart;
        delete window.perfFilterStart;
        requestAnimationFrame(() => requestAnimationFrame(() => {
          const req = performance.getEntriesByType("resource").filter(entry =>
            entry.startTime >= start && new URL(entry.name).searchParams.get("batch") === "1").pop();
          clearTimeout(timeout);
          if (!req) return reject(Error("Missing first-batch resource timing"));
          const now = performance.now();
          resolve({visibleMs: now - start, renderMs: now - req.responseEnd, responseMs: req.responseEnd - req.requestStart,
            htmlBytes: req.decodedBodySize, matches: Number(event.detail.total)});
        }));
      }
      document.addEventListener("map:matches", result);
    });
  });
  const before = await taskTime(page);
  await act();
  const row = await page.evaluate(() => window.perfFirstResult);
  row.mainThreadMs = (await taskTime(page)) - before;
  if ((row.matches === 0) !== empty) throw Error("Unexpected match count for " + scenario);
  const marker = scenario === "clear" ? ".map-catalog summary" : "li";
  if (!await page.locator("#catalog-results " + marker).first().isVisible()) throw Error("Results hidden for " + scenario);
  record(scenario, row);
}

async function checkFailuresAndPagination(page) {
  const failedQuery = "**/*q=zz_ui_failure*";
  await page.route(failedQuery, route => route.fulfill({status: 503, body: ""}));
  await page.locator("#map-filters [name=q]").fill("zz_ui_failure");
  await page.locator("#retry-people").waitFor({state: "visible"});
  await page.unroute(failedQuery);
  const retry = page.locator("#retry-people");
  let keyboardRetry = false;
  try { await retry.click({timeout: 2000}); }
  catch (error) {
    if (!process.env.PERF_BASELINE) throw error;
    await retry.focus();
    await retry.press("Enter");
    keyboardRetry = true;
  }
  await page.locator("#catalog-results li.no-matches").waitFor();

  await page.goto(origin + "/projects/");
  const total = Number(await page.locator(".project-grid").getAttribute("data-result-count"));
  const next = page.locator("[data-more-projects]");
  if (await next.count()) {
    const url = await next.getAttribute("href");
    const before = await page.locator(".project-tile").count();
    await page.route(origin + url, route => route.fulfill({status: 503, body: ""}), {times: 1});
    const failed = page.waitForResponse(response => response.url() === origin + url && response.status() === 503);
    await next.scrollIntoViewIfNeeded();
    await failed;
    await page.getByRole("link", {name: "Повторить загрузку проектов"}).waitFor();
    if (await page.locator(".project-tile").count() !== before) throw Error("Failed page removed existing projects");
    await next.click();
    await page.waitForFunction(n => document.querySelectorAll(".project-tile").length > n, before);
    while (await next.count()) {
      const current = await page.locator(".project-tile").count();
      await next.scrollIntoViewIfNeeded();
      await page.waitForFunction(n => document.querySelectorAll(".project-tile").length > n, current);
    }
  }
  const ids = await page.locator(".project-tile h2 a").evaluateAll(anchors =>
    anchors.map(a => Number(a.pathname.split("/")[2])));
  if (ids.length !== total || ids.some((id, i) => i && id >= ids[i-1])) throw Error("Missing or repeated projects");
  console.log(JSON.stringify({verifiedProjects: ids.length, retry: keyboardRetry ? "keyboard" : "tap"}));
}

async function main() {
  const browser = await launch();
  try {
    let auth;
    if (!process.env.PERF_SESSION) {
      const session = await context(browser);
      try {
        await login(await session.newPage(), email);
        auth = await session.storageState();
      } finally { await session.close(); }
    }
    for (let i = 0; i < repeats; i++) {
      const ctx = await context(browser, auth);
      try {
        const page = await ctx.newPage();
        await page.addInitScript(() => performance.setResourceTimingBufferSize(4000));
        const cdp = await ctx.newCDPSession(page);
        await cdp.send("Performance.enable");
        sessions.set(page, cdp);
        if (process.env.PERF_DETAIL_ONLY === "1") {
          for (const pass of ["first", "repeat"]) record("project_" + pass,
            await navigate(page, "/projects/" + process.env.PERF_PROJECT + "/", ".project-sheet h1"));
          continue;
        }
        await page.goto(origin + "/?search=1", {waitUntil: "domcontentloaded"});
        const catalog = page.locator("#catalog-results details");
        await catalog.locator("summary").click();
        await search(page, "name", () => page.locator("#map-filters [name=q]").fill("Александр"));
        await search(page, "empty", () => page.locator("#map-filters [name=q]").fill("zz_нет_участника"), true);
        // Clear the previous filter and wait for its first batch before timing the next input.
        await search(page, "clear", () => page.locator("#map-filters [name=q]").fill(""));
        await page.locator("details.study-picker > summary").click();
        await search(page, "group", () => page.locator("#map-filters [name=group]").selectOption("М8О-101БВ-26"));
        await search(page, "clear", () => page.locator("#map-filters [name=group]").selectOption(""));
        await page.locator("details.skill-picker summary").click();
        await search(page, "first_skill", () => page.locator('[name=skill][value=frontend]').check());
        await search(page, "two_skills", () => page.locator('[name=skill][value=react]').check());

        for (const [label, path, selector] of [
          ["profile", "/people/" + process.env.PERF_PROFILE + "/", ".profile-name h1"],
          ["gallery", "/projects/", ".project-tile h2"],
          ["project", "/projects/" + process.env.PERF_PROJECT + "/", ".project-sheet h1"],
        ]) {
          for (const pass of ["first", "repeat"]) record(label + "_" + pass, await navigate(page, path, selector));
        }
        if (i === repeats - 1 && !process.env.PERF_TIMINGS_ONLY) {
          await page.goto(origin + "/?search=1");
          await page.locator("#catalog-results summary").click();
          await checkFailuresAndPagination(page);
        }
        if (process.env.PERF_OWNER_SESSION) {
          await ctx.addCookies([{url: origin, name: process.env.PERF_COOKIE_NAME || "mai_demo_sessionid",
            value: process.env.PERF_OWNER_SESSION}]);
          const path = "/projects/" + process.env.PERF_PROJECT + "/";
          for (const pass of ["first", "repeat"]) record("project_owner_" + pass,
            await navigate(page, path, ".project-sheet h1"));
          const opened = await page.locator("details.project-credits summary").evaluate(summary => {
            const start = performance.now();
            summary.click();
            return start;
          });
          await page.locator("select[name=profile]").waitFor();
          record("owner_team_picker", {visibleMs: await page.evaluate(start => performance.now() - start, opened)});
        }
      } finally { await ctx.close(); }
    }
  } finally { await browser.close(); }
  for (const [scenario, samples] of rows) {
    const medians = {};
    for (const k of Object.keys(samples[0])) {
      const sorted = samples.map(r => r[k]).sort((a, b) => a - b);
      const middle = Math.floor(sorted.length / 2);
      medians[k] = Number(((sorted[middle] + sorted[(sorted.length - 1) - middle]) / 2).toFixed(2));
    }
    const times = samples.map(row => row.visibleMs);
    console.log(JSON.stringify({scenario, samples: samples.length, ...medians,
      visibleRangeMs: [Math.min(...times), Math.max(...times)].map(value => +value.toFixed(2))}));
  }
}

if (!(Number(process.env.PERF_PROFILE) > 0 && Number(process.env.PERF_PROJECT) > 0)) {
  throw Error("Set PERF_PROFILE and PERF_PROJECT to the IDs printed by perf/search.py");
}
main().catch(e => { console.error(e); process.exitCode = 1; });
