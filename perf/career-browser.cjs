// Run via python perf/career_browser.py with Playwright and a local Chromium browser.
const assert = require("node:assert/strict");
const {context, launch, origin} = require("./browser.cjs");

async function check(browser, fixture) {
  const {width, name, owner, project} = fixture;
  const mobile = width < 600;
  const options = {viewport: {width, height: mobile ? 844 : 900}, hasTouch: mobile, isMobile: mobile,
    deviceScaleFactor: mobile ? 2 : 1, reducedMotion: "reduce"};
  const author = await context(browser, undefined, options);
  const viewer = await context(browser, undefined, options);
  const errors = [];
  const unknown = "Инженерное бюро " + "Аэродинамика".repeat(7) + " " + width;
  const profilePath = "/people/" + owner + "/";
  const editorPath = "/me/?section=settings";
  const projectPath = "/projects/" + project + "/";
  const page = await author.newPage(), other = await viewer.newPage();
  for (const [ctx, tab, key] of [[author, page, "author"], [viewer, other, "viewer"]]) {
    await ctx.addCookies([{url: origin, name: "sessionid", value: fixture[key]}]);
    tab.setDefaultTimeout(7000);
    tab.on("pageerror", e => errors.push(e.message));
  }
  const go = (tab, path) => tab.goto(origin + path);
  const save = async tab => {
    const form = tab.locator("#editor-form");
    const invalid = await form.locator(":invalid").evaluateAll(fields => fields.map(field => field.name));
    assert.deepEqual(invalid, [], "Invalid editor fields");
    await Promise.all([
      tab.waitForNavigation({waitUntil: "domcontentloaded"}),
      tab.locator("button[form=editor-form]").click(),
    ]);
    assert.equal(await tab.locator(".errorlist").count(), 0);
  };
  const addJob = page.getByRole("link", {name: "Добавить место работы", exact: true});
  const jobDialog = page.getByRole("dialog", {name: "Добавить место работы"});
  async function saveJob(company) {
    await jobDialog.getByRole("button", {name: "Сохранить", exact: true}).click();
    await jobDialog.waitFor({state: "hidden"});
    await page.locator("#experience").getByText(company, {exact: true}).waitFor();
    assert.equal(page.url(), origin + editorPath);
    assert.ok(await addJob.evaluate(link => link === document.activeElement));
  }
  const fits = async tab => assert.ok(await tab.evaluate(() =>
    document.documentElement.scrollWidth <= document.documentElement.clientWidth), "Horizontal overflow at " + width);
  const card = other.locator('#directory-results [data-person="' + owner + '"]');
  async function find(params, expected = true) {
    const query = new URLSearchParams([["q", String(width)], ["search", "0"], ...params]);
    await go(other, "/people/?" + query);
    assert.equal(await card.count(), Number(expected), query.toString());
    if (!expected) await other.locator("#directory-results .empty").waitFor();
    return card;
  }
  async function editWork(company) {
    await go(page, editorPath);
    await page.locator(".employment-row").filter({has: page.getByText(company, {exact: true})})
      .getByRole("link", {name: /Редактировать/}).click();
  }
  async function pickStar() {
    const panel = other.locator("#map-search");
    if (await panel.isHidden()) await other.locator("#club-search").click();
    const results = other.locator("#catalog-results .map-catalog");
    await results.waitFor();
    if (!await results.evaluate(el => el.open)) await results.locator("summary").click();
    await results.locator('[data-person="' + owner + '"] a').click();
    await other.locator("#star-card").waitFor();
    assert.equal(await panel.isVisible(), false);
    return other.locator("#star-card");
  }
  try {
    await go(other, profilePath);
    const old = other.locator(".employment-row").first();
    assert.match(await old.innerText(), /Сбербанк \/ МАИ/);
    assert.match(await old.innerText(), /01\.2024.+11\.2024/);
    assert.match(await other.locator(".career-statuses").innerText(), /Ищу стажировку/);

    await go(page, editorPath);
    await fits(page);
    const profileName = page.locator('[name=name]');
    await profileName.fill(name + " черновик");
    const navigations = [];
    const record = request => { if (request.isNavigationRequest()) navigations.push(request.url()); };
    page.on("request", record);
    await addJob.click();
    await jobDialog.waitFor();
    await fits(page);
    assert(await page.locator("[name=is_current]").isChecked());
    assert(!await page.locator("[name=can_tell]").isChecked() && !await page.locator("[name=can_refer]").isChecked());
    await page.getByRole("combobox").fill("сбербанк");
    const sber = page.getByRole("option", {name: "Сбер", exact: true});
    await sber.waitFor();
    assert(await sber.locator("img").evaluate(img => img.decode().then(() => img.naturalWidth > 0)));
    await sber.click();
    await page.locator("[name=role]").fill("Системный аналитик");
    await page.locator("[name=can_tell]").check();
    await saveJob("Сбер");
    assert.deepEqual(navigations, []);
    assert.equal(await profileName.inputValue(), name + " черновик");
    await profileName.fill(name);
    page.off("request", record);
    await go(other, profilePath);
    assert(await other.locator(".profile-name img.company-logo").isVisible());
    await go(page, editorPath);
    await addJob.click();
    await jobDialog.getByRole("combobox").fill("Черновик места работы");
    await jobDialog.getByRole("button", {name: "Отмена", exact: true}).click();
    await addJob.click();
    assert.equal(await jobDialog.getByRole("combobox").inputValue(), "");
    await page.getByRole("combobox").fill(unknown);
    await page.locator("[name=role]").fill("Python-разработчик");
    await page.locator("[name=can_refer]").check();
    await saveJob(unknown);
    await page.locator('[name=seeking][value=project]').check();
    await save(page);
    for (const status of ["internship", "project"]) await find([["seeking", status], ["skill", "python"]]);
    await find([["seeking", "job"], ["seeking", "project"]]);
    await find([["seeking", "job"]], false);
    await find([["company", unknown.toLowerCase()], ["role", "python"], ["can_refer", "1"]]);
    assert.match(await card.innerText(), /Могу рассмотреть запрос на реферал/);
    await other.getByText("Компактные", {exact: true}).click();
    await fits(other);
    await find([["company", "sber"], ["can_refer", "1"]], false);

    await go(page, projectPath + "edit/");
    await page.locator('[name="openings-0-role"]').fill("Разработчик телеметрии");
    await save(page);
    await find([["recruiting", "1"]]);
    await card.getByRole("link", {name: "Набираю в проект"}).click();
    assert.match(await other.locator("#open-roles").innerText(), /Разработчик телеметрии/);
    await go(page, projectPath + "edit/");
    await page.locator('[name="openings-0-closed"]').check();
    await save(page);
    await find([["recruiting", "1"]], false);
    await go(other, profilePath);
    assert.equal(await other.getByRole("link", {name: "Набираю в проект"}).count(), 0);

    // Apply the shared controls through the directory and carry the same search onto the map.
    await go(other, "/people/?q=" + width + "&search=1");
    const panel = other.locator("#map-search");
    await other.locator(".career-filters summary").filter({hasText: /^Компания$/}).click();
    await other.locator("#filter-company").fill("Инженерное бюро");
    const manual = other.getByRole("option", {name: unknown, exact: true});
    await manual.waitFor();
    assert.equal(await manual.locator("img").count(), 0);
    await manual.click();
    await card.locator(".career-match").waitFor({state: "attached"});
    await other.locator("#filter-company").fill("sber");
    await other.getByRole("option", {name: "Сбер", exact: true}).click();
    assert.equal(await panel.locator("[name=period]").inputValue(), "current");
    await panel.locator("summary").filter({hasText: /^Кто может помочь$/}).click();
    await panel.locator("[name=can_tell]").check();
    await card.locator(".company-logo").waitFor({state: "attached"});
    await panel.getByRole("button", {name: "Снять условие «Работает сейчас»"}).click();
    assert.equal(await panel.locator("[name=period]").inputValue(), "any");
    assert.equal(await panel.locator("#filter-company").inputValue(), "Сбер");
    await panel.locator("[data-browse-switch]").click();
    assert.equal(new URL(other.url()).searchParams.get("company"), "Сбер");
    const star = await pickStar();
    await star.getByText("Могу рассказать о компании").waitFor();
    assert.match(await star.innerText(), /Системный аналитик · Сбер/);
    assert(await star.locator("h2 img").evaluate(img => img.decode().then(() => img.naturalWidth > 0)));
    assert.equal(await star.locator("#card-name").innerText(), name);
    assert.equal(await other.locator(".seeking-badge,.opening-node").count(), 0);
    const zoom = await other.locator("#zoom-in").boundingBox(), box = await star.boundingBox();
    assert(box.x >= 0 && box.x + box.width <= width + 1);
    if (mobile) assert(box.y + box.height <= zoom.y || box.x + box.width <= zoom.x);
    await star.getByRole("button", {name: "Как познакомиться"}).click();
    const steps = other.locator("#connection-steps");
    await steps.waitFor();
    assert.equal(await steps.locator("li").count(), 2);
    assert.match(await steps.innerText(), /Общий проект/);
    assert.match(await steps.innerText(), /Учебная группа/);
    assert.match(await steps.innerText(), /\+1/);
    assert.match(await steps.innerText(), /\+2/);
    const graphQuery = new URL(other.url()).searchParams;
    for (const [mode, person] of [["from", ""], ["via", fixture.bridge]]) {
      graphQuery.set("mode", mode);
      graphQuery.set("distance", "3");
      if (person) graphQuery.set("person", person);
      else graphQuery.delete("person");
      await go(other, "/?" + graphQuery);
      await other.locator('#connection-route option[value="' + owner + '"]').waitFor({state: "attached"});
      await other.locator("#connection-route").selectOption(String(owner));
      assert.equal(await steps.locator("li").count(), 2);
    }

    await editWork(unknown);
    await page.locator("[name=is_primary]").check();
    await save(page);
    await go(other, profilePath);
    assert.match(await other.locator(".identity .career-position").innerText(), /Python-разработчик/);
    assert.equal(await other.locator(".profile-name .company-logo").count(), 0);
    await editWork("Сбер");
    await page.locator("[name=is_current]").uncheck();
    await save(page);
    await find([["company", "сбербанк"]], false);
    await find([["company", "сбербанк"], ["period", "past"], ["can_refer", "1"]], false);
    await find([["company", "сбербанк"], ["period", "past"], ["can_tell", "1"]]);
    await editWork(unknown);
    await page.locator("[name=is_visible]").uncheck();
    await save(page);
    await page.locator('[name=seeking][value=internship]').uncheck();
    await save(page);
    await find([["seeking", "internship"]], false);
    await find([["company", unknown], ["period", "any"]], false);
    await go(other, profilePath);
    assert(!(await other.locator("main").innerText()).includes(unknown));
    await go(other, "/?search=1&seeking=project&q=" + width);
    const after = await pickStar();
    await after.getByText("Ищу команду", {exact: true}).waitFor();
    assert(!(await after.innerText()).includes(unknown));
    assert(!(await after.innerText()).includes("Ищу стажировку"));
    assert(await after.locator("h2 img").isHidden());
    const hints = await other.request.get(origin + "/find/companies/?q=" + encodeURIComponent(unknown));
    assert.deepEqual((await hints.json()).companies, []);
    await other.locator("#club-search").click();
    await other.locator("#reset-search").click();
    await other.waitForFunction(() => !document.querySelector("#active-conditions button"));
    assert.deepEqual(errors, []);
    console.log(width + "px: migrated profile, jobs, logos, suggestions, search, openings, privacy and two-step route passed");
  } finally {
    await viewer.close();
    await author.close();
  }
}

(async () => {
  const browser = await launch();
  try {
    for (const fixture of JSON.parse(process.env.CAREER_FIXTURES)) await check(browser, fixture);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
