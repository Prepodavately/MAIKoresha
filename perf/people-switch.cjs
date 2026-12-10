// Run with the local authenticated browser fixture used by map-browser.cjs.
const assert = require("node:assert/strict");
const {launch, context, origin} = require("./browser.cjs");

async function check(browser) {
  const ctx = await context(browser);
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const map = page.locator("nav [data-people-view]").first();
  const directory = page.locator("#nav-directory");
  const cards = page.locator("#directory-results .person-card");
  const own = page.locator(".map-star.self");
  try {
    await page.goto(origin + "/people/");
    await page.evaluate(() => { window.originalHeader = document.querySelector(".mast"); });
    await cards.first().waitFor();
    const firstPage = await cards.count();
    await page.locator("#directory-end").scrollIntoViewIfNeeded();
    await page.waitForFunction(count => document.querySelectorAll(".person-card").length > count, firstPage);
    await page.evaluate(() => window.scrollTo(0, 550));
    const scroll = await page.evaluate(() => scrollY);
    const sky = "**/map/initial/";
    await page.route(sky, route => route.fulfill({status:503, body:""}), {times:1});
    await map.click();
    await page.locator("#retry-people").click();
    await own.waitFor();
    const previousScale = await page.locator("#scale").textContent();
    await page.locator("#zoom-in").tap();
    await page.waitForFunction(value => document.getElementById("scale").value !== value, previousScale);
    const position = () => own.evaluate(el => [el.style.transform, document.getElementById("scale").value]);
    const zoomed = await position();
    await directory.click();
    assert.equal(await page.evaluate(() => scrollY), scroll);
    await page.goBack();
    await own.waitFor();
    assert.deepEqual(await position(), zoomed);
    await page.goForward();
    await cards.first().waitFor();
    await page.locator("#club-search").click();
    const query = page.locator("#map-filters [name=q]");
    await query.fill("zz_no_such_member");
    await page.locator("#directory-results .empty").waitFor();
    await page.locator("[data-browse-switch]").click();
    await own.waitFor();
    assert.equal(await query.inputValue(), "zz_no_such_member");
    assert.equal(new URL(page.url()).searchParams.get("q"), "zz_no_such_member");
    assert.equal(await page.locator("#map-search").isVisible(), false);
    await directory.click();
    await page.locator("#directory-results .empty").waitFor();
    assert.ok(await page.evaluate(() => window.originalHeader === document.querySelector(".mast")));
    await page.goto(origin);
    await own.waitFor();
    const mapBatches = [];
    page.on("request", req => {
      const url = new URL(req.url());
      if (url.pathname === "/" && url.searchParams.has("batch")) mapBatches.push(url.searchParams.get("batch"));
    });
    await page.locator("#club-search").click();
    const list = page.locator("#catalog-results .map-catalog");
    await list.locator("summary").click();
    const more = list.locator("[data-more-people]");
    await more.waitFor();
    assert.deepEqual(mapBatches, ["1"]);
    await more.click();
    await page.waitForFunction(() => document.querySelectorAll("#catalog-results li[data-person]").length > 36);
    assert.deepEqual(mapBatches, ["1", "2"]);
    await page.locator("#club-search").click();
    const batch = "**/people/?*batch=1*";
    let release;
    const blocked = new Promise(resolve => { release = resolve; });
    await page.route(batch, async route => {
      await blocked;
      await route.fulfill({status:503, body:""});
    }, {times:1});
    const started = page.waitForRequest(batch);
    await directory.click();
    await started;
    await map.click();
    release();
    await own.waitFor();
    await directory.click();
    await cards.first().waitFor();
    assert.equal(await page.locator("#retry-people").isVisible(), false);
    const peek = page.locator("#directory-results details[data-projects-url]").first();
    const projectsPath = await peek.getAttribute("data-projects-url");
    await page.route(origin + projectsPath, route => route.fulfill({status: 503, body: ""}), {times: 1});
    const summary = peek.locator("summary");
    await summary.tap();
    await peek.getByRole("button", {name: "Повторить загрузку проектов"}).tap();
    const project = peek.locator("[data-project-list] a").first();
    await project.waitFor();
    const title = await project.textContent();
    await summary.tap();
    await project.waitFor({state: "detached"});
    await summary.tap();
    await project.waitFor();
    assert.equal(await project.textContent(), title);
    assert.deepEqual(errors, []);
  } finally { await ctx.close(); }
}

(async () => {
  const browser = await launch();
  try { await check(browser); console.log("Map and directory switch checks passed"); }
  finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
