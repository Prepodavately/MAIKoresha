(() => {
  const panel = document.getElementById("map-search");
  const trigger = document.getElementById("club-search");
  const form = document.getElementById("map-filters");
  const reset = document.getElementById("reset-search");
  const results = document.getElementById("catalog-results");
  const viewLinks = document.querySelectorAll("[data-people-view]");
  const gridResults = document.getElementById("directory-results");
  const close = panel.querySelector(".search-close");
  const status = document.getElementById("search-status");
  const query = form.elements.q;
  const retry = document.getElementById("retry-people");
  const mapPane = document.querySelector(".observatory");
  const directoryPane = document.querySelector(".directory-content");
  const nav = document.querySelector(".mast nav");
  const [mapLink, directoryLink] = nav.querySelectorAll("[data-people-view]");
  const panelLink = panel.querySelector("[data-browse-switch]");
  const directoryMeta = document.createElement("div");
  let isMap = !mapPane.hidden;
  if (!isMap) directoryMeta.append(...results.children);
  let directoryScroll = 0;
  const pages = {
    map: {catalog: results},
    directory: {catalog: directoryMeta}
  };
  const active = () => isMap ? pages.map : pages.directory;
  const end = document.getElementById("directory-end");
  const observer = window.IntersectionObserver && new IntersectionObserver(entries => {
    if (!isMap && !pending && !timer && retry.hidden && active().next && entries.some(e => e.isIntersecting)) {
      refresh(filters());
    }
  }, {rootMargin: "400px"});
  let pending;
  let timer;

  function syncResults() {
    const catalog = active().catalog.querySelector(".map-catalog");
    const filtered = catalog.dataset.filtered === "true";
    const total = catalog.querySelector(".result-count").textContent;
    if (!isMap) {
      document.getElementById("directory-count").textContent = "Найдено участников: " + total;
      document.getElementById("match-count").textContent = filtered ? "Найдено: " + total : "";
    }
    reset.hidden = !filtered;
    const count = form.querySelectorAll("[name=skill]:checked").length;
    document.getElementById("skill-count").textContent = count || "";
    if (isMap) status.textContent = filtered ? "Найдено участников: " + total : "";
  }

  function filters() {
    return clubBrowse.params();
  }

  function viewUrl(params, open) {
    const url = new URL(form.action);
    url.search = params;
    if (open || params.size) url.searchParams.set("search", open ? "1" : "0");
    return url;
  }

  function syncNavigation(params, push = false) {
    const url = viewUrl(params, !panel.hidden);
    for (const link of viewLinks) link.search = url.search;
    const switchLink = panel.querySelector('[data-browse-switch]');
    const switchParams = new URLSearchParams(params);
    switchParams.set('search', '0');
    switchLink.search = switchParams;
    trigger.href = viewUrl(params, panel.hidden);
    trigger.dataset.filtered = String(params.size > 0 || isMap && document.getElementById("star-stage").dataset.mode !== "overview");
    close.href = viewUrl(params, false);
    if (push) history.pushState(null, "", url);
    else history.replaceState(null, "", url);
  }

  function readBatch(root) {
    const catalog = root.querySelector(".map-catalog");
    const grid = root.querySelector(".people-grid");
    if (!catalog || (!isMap && !grid)) throw new Error("Missing results");
    const stars = root.querySelector("#map-matches");
    return {catalog, grid, stars: stars ? JSON.parse(stars.textContent) : []};
  }

  async function fetchBatch(params, number, signal) {
    const endpoint = new URL(form.dataset.resultsUrl, location.href);
    endpoint.search = params;
    endpoint.searchParams.set("batch", number);
    if (!isMap) endpoint.searchParams.set("previews", "defer");
    const response = await fetch(endpoint, {signal, headers: {"X-Requested-With": "XMLHttpRequest"}});
    if (!response.ok || response.redirected) throw new Error("Search unavailable");
    const template = document.createElement("template");
    template.innerHTML = await response.text();
    return readBatch(template.content);
  }

  async function refresh(params, initial = null, loadMore = false) {
    const view = active();
    const key = params.toString();
    if (view.key !== key) {
      view.key = key;
      view.next = 1;
      view.manual = false;
      view.seen = new Set();
    }
    if (!view.next || (view.manual && !loadMore)) {
      syncResults();
      return;
    }
    const request = new AbortController();
    pending = request;
    retry.hidden = true;
    const container = isMap ? results : gridResults;
    container.setAttribute("aria-busy", "true");
    observer?.disconnect();
    try {
      if (isMap && !mapStarted) {
        await ensureStarMap();
        if (request.signal.aborted) return;
      }
      while (view.next) {
        const first = view.next === 1;
        const batch = initial || await fetchBatch(params, view.next, request.signal);
        if (request.signal.aborted) return;
        const rows = batch.grid || batch.catalog;
        if (batch.grid && !initial) batch.grid.querySelectorAll("details.project-peek").forEach(enableProjectPeek);
        if (first) {
          if (isMap) {
            const previous = results.querySelector("details.map-catalog");
            batch.catalog.open = previous?.dataset.filtered === batch.catalog.dataset.filtered ?
              previous.open : batch.catalog.dataset.filtered === "true";
          }
          if (!initial) {
            view.catalog.replaceChildren(batch.catalog);
            if (batch.grid) gridResults.replaceChildren(batch.grid);
          }
          for (const row of rows.querySelectorAll("[data-person]")) view.seen.add(row.dataset.person);
          syncResults();
        } else {
          const list = isMap ? results.querySelector(".map-catalog ul") : gridResults.firstElementChild;
          for (const row of rows.querySelectorAll("[data-person]")) {
            if (view.seen.has(row.dataset.person)) continue;
            view.seen.add(row.dataset.person);
            list.append(row);
          }
        }
        view.next = Number(batch.catalog.dataset.nextBatch) || 0;
        if (isMap) document.dispatchEvent(new CustomEvent("map:matches", {
          detail: {people: batch.stars, filtered: batch.catalog.dataset.filtered === "true", first,
            total: batch.catalog.querySelector(".result-count").textContent}
        }));
        if (isMap && batch.catalog.dataset.filtered === "false") {
          // An unfiltered sky loads its own stars by region. Page only the text list here.
          view.manual = true;
          const more = results.querySelector("[data-more-people]");
          if (more) more.hidden = !view.next;
          break;
        }
        if (!isMap && observer && view.next) {
          observer.observe(end);
          break;
        }
        initial = null;
      }
    } catch (error) {
      if (!request.signal.aborted) {
        retry.hidden = false;
        if (isMap) document.dispatchEvent(new CustomEvent("map:filter-error"));
      }
    } finally {
      if (pending === request) {
        pending = null;
        container.removeAttribute("aria-busy");
      }
    }
  }

  function cancelLoad() {
    clearTimeout(timer);
    timer = null;
    observer?.disconnect();
    pending?.abort();
    pending = null;
    results.removeAttribute("aria-busy");
    gridResults.removeAttribute("aria-busy");
  }

  function schedule(delay = 0) {
    if (isMap) document.dispatchEvent(new CustomEvent("map:filter-pending", {detail: {filtered: filters().size > 0}}));
    cancelLoad();
    active().key = null;
    const params = filters();
    syncNavigation(params);
    timer = setTimeout(() => { timer = null; refresh(params); }, delay);
  }
  document.addEventListener("browse:change", event => schedule(event.detail.typing ? 160 : 0));
  function revalidate() {
    pages.directory.key = pages.map.key = null;
    if (!isMap || !panel.hidden || filters().size) {
      document.dispatchEvent(new CustomEvent("browse:change", {detail: {typing: false}}));
    }
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) revalidate(); });
  window.addEventListener("pageshow", event => { if (event.persisted) revalidate(); });
  form.addEventListener("submit", event => { event.preventDefault(); schedule(); });
  function clearFilters() {
    clubBrowse.reset();
  }
  reset.addEventListener("click", event => { event.preventDefault(); clearFilters(); });
  document.addEventListener("map:reset-filters", clearFilters);

  function toggleSearch(event) {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    panel.hidden = !panel.hidden;
    trigger.setAttribute("aria-expanded", String(!panel.hidden));
    const params = filters();
    syncNavigation(params, true);
    if (panel.hidden) {
      trigger.focus({preventScroll:true});
    } else {
      if (isMap && !pending) refresh(filters());
      if (isMap) panel.querySelector('[data-mode][aria-pressed="true"]').focus({preventScroll:true});
      else query.focus();
    }
  }
  trigger.addEventListener("click", toggleSearch);
  close.addEventListener("click", toggleSearch);
  document.addEventListener("map:close-search", () => { if (!panel.hidden) close.click(); });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !panel.hidden) panel.querySelector(".search-close").click();
  });
  function showView(map, open, push) {
    const changed = map !== isMap;
    if (changed) {
      cancelLoad();
      retry.hidden = true;
      if (!isMap) directoryScroll = window.scrollY;
      if (!map && pages.directory.key !== filters().toString()) {
        directoryScroll = 0;
        gridResults.replaceChildren();
        document.getElementById("directory-count").textContent = "Загружаем участников…";
      }
      isMap = map;
      mapPane.hidden = !map;
      directoryPane.hidden = map;
      document.body.classList.toggle("cosmos", map);
      document.body.classList.toggle("directory-page", !map);
      const selected = map ? mapLink : directoryLink;
      const other = map ? directoryLink : mapLink;
      selected.setAttribute("aria-current", "page");
      other.removeAttribute("aria-current");
      form.action = form.dataset.resultsUrl = selected.pathname;
      reset.href = selected.pathname + "?search=1";
      panelLink.href = other.pathname;
      panelLink.textContent = map ? "В каталог" : "К карте";
      results.hidden = !map;
      document.title = (map ? "Карта клуба" : "Каталог участников") + " · MAIKoresha";
      document.dispatchEvent(new Event("people:view-changed"));
      if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
        (map ? mapPane : directoryPane).animate([
          {opacity: .45, translate: map ? "-10px 0" : "10px 0"}, {opacity: 1, translate: "0 0"}
        ], {duration: 160, easing: "ease-out"});
      }
    }
    panel.hidden = !open;
    trigger.setAttribute("aria-expanded", String(open));
    const params = filters();
    syncNavigation(params, push);
    if (changed) window.scrollTo({top: map ? 0 : directoryScroll, behavior: "instant"});
    if (isMap && !open && !params.size) {
      ensureStarMap().catch(() => { if (isMap) retry.hidden = false; });
      if (pages.map.key) {
        pages.map.key = null;
        results.replaceChildren();
        document.dispatchEvent(new CustomEvent("map:matches", {detail:{people:[], filtered:false, first:true, total:0, label:""}}));
      }
    }
    if (!pending && (!isMap || open || params.size)) {
      if (!isMap && active().key === params.toString() && active().next > 1 && observer) {
        syncResults();
        observer.observe(end);
      } else refresh(params);
    }
  }
  for (const link of viewLinks) link.addEventListener("click", event => {
    if (event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const map = link.pathname === mapLink.pathname;
    if (map === isMap) return;
    showView(map, link !== panelLink && !panel.hidden, true);
    if (link === panelLink) (map ? mapLink : directoryLink).focus({preventScroll:true});
  });
  window.addEventListener("popstate", () => {
    const url = new URL(location.href);
    const open = url.searchParams.get("search");
    url.searchParams.delete("search");
    if (url.searchParams.toString() !== filters().toString() ||
        ![mapLink.pathname, directoryLink.pathname].includes(url.pathname)) return location.reload();
    showView(url.pathname === mapLink.pathname, open === "1" || (open === null && filters().size > 0), false);
  });
  results.addEventListener("click", event => {
    if (event.target.closest("[data-more-people]") && !pending) refresh(filters(), null, true);
  });
  retry.addEventListener("click", () => { if (!pending) refresh(filters(), null, true); });
  const url = new URL(location.href);
  const startedOnBatch = url.searchParams.has("batch");
  if (startedOnBatch || url.searchParams.has("page")) {
    url.searchParams.delete("batch");
    url.searchParams.delete("page");
    history.replaceState(null, "", url);
  }
  syncNavigation(filters());
  if (isMap) {
    if (!panel.hidden || filters().size) {
      if (filters().size) document.dispatchEvent(new CustomEvent("map:filter-pending", {
        detail: {filtered: true}
      }));
      refresh(filters());
    }
    return;
  }
  const first = {catalog: directoryMeta.firstElementChild, grid: gridResults.firstElementChild};
  refresh(filters(), startedOnBatch ? null : first);
})();
