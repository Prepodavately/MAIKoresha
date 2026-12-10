(() => {
  const storefront = document.querySelector(".project-storefront");
  const search = document.getElementById("club-search");
  const scopes = [...document.querySelectorAll("[data-project-scope]")];
  const tabs = storefront.querySelector(".storefront-tabs");
  let pending;
  let debounce;
  let indicatorFrame;

  const observer = "IntersectionObserver" in window ? new IntersectionObserver(entries => {
    if (entries.some(entry => entry.isIntersecting)) loadMore();
  }, {rootMargin: "250px"}) : null;

  function watchNext() {
    observer?.disconnect();
    const next = storefront.querySelector("[data-more-projects]");
    if (next) observer?.observe(next);
  }

  function isFiltered(url) {
    return ["q", "skill", "recruiting"].some(key => url.searchParams.has(key));
  }

  function showPanel(open, focus = false) {
    const panel = storefront.querySelector("#project-search");
    panel.hidden = !open;
    search.setAttribute("aria-expanded", String(open));
    if (focus) (open ? panel.querySelector("[name=q]") : search).focus();
  }

  function panelOpen(url) {
    return url.searchParams.has("search") ? url.searchParams.get("search") !== "0" : isFiltered(url);
  }

  function panelUrl(url, open) {
    const target = new URL(url);
    if (open || isFiltered(url)) target.searchParams.set("search", open ? "1" : "0");
    else target.searchParams.delete("search");
    return target;
  }

  function selectLink(link, active) {
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }

  function positionIndicators() {
    if (indicatorFrame) return;
    indicatorFrame = requestAnimationFrame(updateIndicators);
  }

  function updateIndicators() {
    indicatorFrame = null;
    for (const nav of [scopes[0].parentElement, tabs]) {
      if (nav.hidden) continue;
      const current = nav.querySelector('[aria-current="page"]');
      if (!current) continue;
      const rect = current.getBoundingClientRect();
      const bounds = nav.getBoundingClientRect();
      nav.style.setProperty("--tab-x", (rect.left - bounds.left + nav.scrollLeft - nav.clientLeft) + "px");
      nav.style.setProperty("--tab-y", (rect.top - bounds.top - nav.clientTop) + "px");
      nav.style.setProperty("--tab-w", rect.width + "px");
      nav.style.setProperty("--tab-h", rect.height + "px");
      nav.classList.add("project-tab-strip");
    }
  }

  function syncNavigation(url, focusPanel = false) {
    const section = url.searchParams.get("collection") || "";
    const base = new URL(url);
    base.searchParams.delete("before");
    for (const link of scopes) {
      const target = new URL(base);
      if (link.dataset.projectScope === "mine") {
        target.searchParams.delete("collection");
        tabs.hidden = link.pathname === url.pathname;
      }
      link.search = target.search;
      selectLink(link, link.pathname === url.pathname);
    }
    for (const link of storefront.querySelectorAll("[data-collection]")) {
      const target = new URL(base);
      if (link.dataset.collection) target.searchParams.set("collection", link.dataset.collection);
      else target.searchParams.delete("collection");
      link.href = target;
      selectLink(link, link.dataset.collection === section);
    }
    const open = panelOpen(url);
    search.href = panelUrl(url, !open);
    storefront.querySelector(".search-dismiss").href = panelUrl(url, false);
    const reset = storefront.querySelector("#project-search-reset");
    const resetUrl = panelUrl(base, true);
    for (const key of ["q", "skill", "recruiting"]) resetUrl.searchParams.delete(key);
    reset.href = resetUrl;
    reset.hidden = !isFiltered(url);
    storefront.dataset.filtered = String(isFiltered(url));
    showPanel(open, focusPanel);
    positionIndicators();
  }

  function begin() {
    clearTimeout(debounce);
    pending?.abort();
    observer?.disconnect();
    pending = new AbortController();
    storefront.setAttribute("aria-busy", "true");
    return pending;
  }

  async function fetchFragment(url, kind, signal) {
    const response = await fetch(url, {headers: {"X-Requested-With": kind}, signal});
    if (!response.ok || response.redirected) throw new Error("Project catalog unavailable");
    const template = document.createElement("template");
    template.innerHTML = await response.text();
    return template.content;
  }

  async function refresh(url, whole, controller, next = null) {
    try {
      const fragment = await fetchFragment(url, whole ? "ProjectStorefront" : "XMLHttpRequest", controller.signal);
      if (controller.signal.aborted) return;
      if (whole) {
        const updated = fragment.querySelector(".project-storefront");
        if (!updated) throw new Error("Missing storefront");
        updated.querySelector("[autofocus]")?.removeAttribute("autofocus");
        // Keep both tab bars mounted so focus and the moving selection survive a response.
        for (const selector of ["[data-spotlight-slot]", "#project-search", "#project-results"]) {
          storefront.querySelector(selector).replaceWith(updated.querySelector(selector));
        }
        storefront.querySelector("#project-count").textContent = updated.querySelector("#project-count").textContent;
        document.title = updated.dataset.title;
        syncNavigation(new URL(location.href));
      } else {
        const grid = fragment.querySelector(".project-grid[data-result-count]");
        if (!grid) throw new Error("Missing project cards");
        const results = storefront.querySelector("#project-results");
        if (next) {
          const first = grid.querySelector("h2 a");
          const focused = next === document.activeElement;
          results.querySelector(".project-grid").append(...grid.children);
          next.remove();
          const more = fragment.querySelector("[data-more-projects]");
          if (more) results.append(more);
          if (focused) first?.focus();
        } else {
          results.replaceChildren(fragment);
        }
        storefront.querySelector("#project-count").textContent = "Найдено проектов: " + grid.dataset.resultCount;
      }
      watchNext();
    } catch {
      if (controller.signal.aborted) return;
      if (next) next.dataset.usePage = "true";
      else location.assign(location.href);
    } finally {
      if (pending === controller) {
        pending = null;
        storefront.removeAttribute("aria-busy");
      }
    }
  }

  function navigate(url, historyMode, whole, delay = 0) {
    const controller = begin();
    if (historyMode && location.href !== url.href) history[historyMode](null, "", url);
    syncNavigation(url);
    if (delay) debounce = setTimeout(() => refresh(url, whole, controller), delay);
    else refresh(url, whole, controller);
  }

  function loadMore() {
    const next = storefront.querySelector("[data-more-projects]");
    if (!next || next.dataset.usePage || pending) return;
    refresh(next.href, false, begin(), next);
  }

  function applyFilters(delay) {
    const form = storefront.querySelector("#project-filters");
    const url = new URL(location.href);
    const sectionChanged = new URL(form.action).pathname !== url.pathname ||
      (form.elements.collection?.value || "") !== (url.searchParams.get("collection") || "");
    for (const key of ["before", "q", "skill", "recruiting", "sort"]) url.searchParams.delete(key);
    for (const [key, value] of new FormData(form)) {
      if (["q", "skill", "recruiting", "sort"].includes(key) && value.trim() && !(key === "sort" && value === "date")) {
        url.searchParams.append(key, value.trim());
      }
    }
    navigate(url, "replaceState", sectionChanged, delay);
  }

  document.addEventListener("click", event => {
    const link = event.target.closest("a[href]");
    if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
    if (link === search || link.matches("#project-search .search-dismiss")) {
      event.preventDefault();
      const url = new URL(link.href);
      history.replaceState(null, "", url);
      syncNavigation(url, true);
    } else if (link.matches("[data-project-scope], [data-collection], #project-search-reset")) {
      event.preventDefault();
      navigate(new URL(link.href), "pushState", true);
    } else if (link.matches("[data-more-projects]") && !link.dataset.usePage) {
      event.preventDefault();
      loadMore();
    }
  });
  document.addEventListener("submit", event => {
    if (event.target.id !== "project-filters") return;
    event.preventDefault();
    applyFilters(0);
  });
  document.addEventListener("input", event => {
    if (event.target.matches('#project-filters [name="q"]')) applyFilters(160);
  });
  document.addEventListener("change", event => {
    if (event.target.matches("#project-filters select, #project-filters input[type=checkbox]")) applyFilters(0);
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && search.getAttribute("aria-expanded") === "true") {
      event.preventDefault();
      storefront.querySelector(".search-dismiss").click();
    }
  });
  window.addEventListener("popstate", () => navigate(new URL(location.href), null, true));
  syncNavigation(new URL(location.href));
  if (window.ResizeObserver) {
    const resize = new ResizeObserver(positionIndicators);
    resize.observe(tabs);
    resize.observe(scopes[0].parentElement);
  }
  watchNext();
})();
