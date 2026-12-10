(() => {
  const form = document.getElementById("project-wizard");
  const steps = [...form.querySelectorAll("[data-step]")];
  const progress = document.querySelector(".wizard-progress");
  const back = form.querySelector("[data-back]");
  const next = form.querySelector("[data-next]");
  const publish = form.querySelector("[type=submit]");
  const review = document.getElementById("project-review");
  const layoutPreview = form.querySelector(".wizard-layout-preview");
  const reviewIndex = steps.length - 1;
  let index = 0;
  let editing = false;
  let previewUrls = [];

  const value = name => form.elements[name].value.trim();
  const checkedLabels = root => [...root.querySelectorAll('input[type="checkbox"]:checked')]
    .filter(input => !input.name.endsWith("-DELETE"))
    .map(input => input.closest("label").textContent.trim());
  const rows = step => [...steps[step].querySelectorAll("[data-repeat-row]:not([hidden])")];

  const previewFrames = [...layoutPreview.querySelectorAll("iframe")];
  const layoutPhotoUrls = new Map();

  function sizePreview(frame) {
    const viewport = frame.parentElement;
    if (!viewport.clientWidth) return;
    const width = Math.min(document.documentElement.clientWidth, 1140);
    const scale = viewport.clientWidth / width;
    frame.style.width = width + "px";
    frame.style.transform = "scale(" + scale + ")";
    const content = frame.contentDocument?.querySelector(
      frame.dataset.previewPage === "catalog" ? ".project-grid .project-tile" : ".project-sheet"
    );
    if (!content) return;
    const height = Math.ceil(content.getBoundingClientRect().bottom + 24);
    frame.style.height = height + "px";
    viewport.style.height = Math.ceil(height * scale) + "px";
  }

  function updatePreviewFrame(frame) {
    const doc = frame.contentDocument;
    if (!doc?.querySelector(".project-layout-preview")) return;
    for (const title of doc.querySelectorAll("[data-preview-title]")) {
      title.textContent = value("title") || "Название проекта";
    }
    const description = doc.querySelector("[data-preview-description]");
    if (description) description.textContent = value("description") || "Описание проекта";
    for (const slot of doc.querySelectorAll("[data-photo-slot]")) {
      const url = layoutPhotoUrls.get(slot.dataset.photoSlot);
      const image = slot.querySelector("img");
      image.hidden = !url;
      if (url && image.getAttribute("src") !== url) image.src = url;
      if (!url) image.removeAttribute("src");
    }
    sizePreview(frame);
  }

  for (const name of ["cover_file", "detail_file", "spotlight_file"]) {
    const input = form.elements[name];
    input.addEventListener("change", () => {
      const previous = layoutPhotoUrls.get(name);
      if (previous) URL.revokeObjectURL(previous);
      const file = input.files[0];
      if (file) layoutPhotoUrls.set(name, URL.createObjectURL(file));
      else layoutPhotoUrls.delete(name);
      previewFrames.forEach(updatePreviewFrame);
    });
  }
  for (const frame of previewFrames) {
    frame.addEventListener("load", () => updatePreviewFrame(frame));
  }
  window.addEventListener("resize", () => previewFrames.forEach(sizePreview));
  layoutPreview.hidden = false;

  function updateLayoutPreview() {
    for (const frame of previewFrames) {
      sizePreview(frame);
      if (!frame.hasAttribute("src")) frame.src = frame.dataset.src;
      else updatePreviewFrame(frame);
    }
  }

  function summaryCard(step, render) {
    const section = document.createElement("section");
    section.className = "wizard-summary-card";
    section.style.setProperty("--review-order", step);
    const heading = document.createElement("h3");
    heading.textContent = steps[step].querySelector("h2").textContent;
    const change = document.createElement("button");
    change.type = "button";
    change.className = "text-link";
    change.textContent = "Изменить";
    change.setAttribute("aria-label", "Изменить: " + heading.textContent);
    change.addEventListener("click", () => show(step, {edit: true}));
    section.append(heading, change);
    render(section);
    return section;
  }

  function line(container, caption, text) {
    const p = document.createElement("p");
    const label = document.createElement("strong");
    label.textContent = caption;
    if (caption) p.append(label, document.createTextNode(" "));
    p.append(document.createTextNode(text));
    container.append(p);
  }

  function photo(container, field, caption, style) {
    const file = form.elements[field].files[0];
    line(container, caption, file ? file.name : "не выбрано");
    if (!file) return;
    const image = document.createElement("img");
    const url = URL.createObjectURL(file);
    previewUrls.push(url);
    image.src = url;
    image.alt = caption;
    image.className = "wizard-photo " + style;
    container.append(image);
  }

  function renderReview() {
    previewUrls.forEach(url => URL.revokeObjectURL(url));
    previewUrls = [];
    review.replaceChildren(
      summaryCard(0, card => {
        line(card, "", value("title"));
        line(card, "", value("description"));
      }),
      summaryCard(1, card => line(card, "", checkedLabels(steps[1]).join(", ") || "Стек не указан")),
      summaryCard(2, card => {
        const owner = [review.dataset.owner + " (вы)", value("owner_role")].filter(Boolean).join(" · ");
        line(card, owner, value("contribution"));
        for (const row of rows(2)) {
          const member = row.querySelector("select").selectedOptions[0];
          const role = row.querySelector('input[name$="-role"]').value.trim();
          const text = row.querySelector("textarea").value.trim();
          if (member.value || role || text) {
            line(card, [member.value ? member.textContent.trim() : "Участник не выбран", role].filter(Boolean).join(" · "),
              text || "Вклад не указан");
          }
        }
      }),
      summaryCard(3, card => {
        line(card, "Работа:", value("result_url") || "ссылка не указана");
        line(card, "Репозиторий:", value("repository_url") || "ссылка не указана");
      }),
      summaryCard(4, card => {
        photo(card, "cover_file", "Фото карточки 1:1:", "wizard-photo-square");
        photo(card, "detail_file", "Фото внутри проекта 2:1:", "wizard-photo-page");
        photo(card, "spotlight_file", "Фото для «В центре внимания» 32:9:", "wizard-photo-wide");
      }),
      summaryCard(5, card => {
        let hasOpenings = false;
        for (const row of rows(5)) {
          const role = row.querySelector('input[name$="-role"]').value.trim();
          const skills = checkedLabels(row);
          if (!role && !skills.length) continue;
          hasOpenings = true;
          line(card, role || "Роль не указана", skills.join(", "));
        }
        if (!hasOpenings) line(card, "", "Без набора");
      }),
    );
  }

  function updateNextLabel() {
    if (index === 5 && !editing) {
      next.textContent = "К проверке";
      if (!rows(5).some(row => row.querySelector('input[name$="-role"]').value.trim() || checkedLabels(row).length)) {
        next.textContent = "Пропустить";
      }
    } else {
      next.textContent = editing ? "Вернуться к проверке" : "Далее";
    }
  }

  function show(step, {edit = false, focus = true} = {}) {
    const previous = index;
    index = step;
    editing = edit;
    steps.forEach((panel, position) => { panel.hidden = position !== index; });
    const panel = steps[index];
    if (previous !== index) panel.dataset.direction = index < previous ? "back" : "forward";
    progress.querySelector("p").textContent = `Шаг ${index + 1} из ${steps.length}`;
    progress.querySelector("progress").value = index + 1;
    progress.style.setProperty("--wizard-completion", (index + 1) / steps.length);
    back.hidden = index === 0 && !editing;
    next.hidden = index === reviewIndex;
    publish.hidden = index !== reviewIndex;
    updateNextLabel();
    if (panel.dataset.step === "photos") updateLayoutPreview();
    if (index === reviewIndex) renderReview();
    if (focus) {
      panel.querySelector("h2").focus({preventScroll: true});
      progress.scrollIntoView({block: "nearest"});
    }
  }

  function invalidField(step) {
    return [...steps[step].querySelectorAll("input,select,textarea")]
      .find(input => !input.closest("[data-repeat-row][hidden]") && !input.validity.valid);
  }

  function report(input) {
    for (let parent = input.parentElement; parent; parent = parent.parentElement) {
      if (parent.matches("details")) parent.open = true;
    }
    input.reportValidity();
  }

  for (const group of form.querySelectorAll("[data-repeatable]")) {
    const total = group.querySelector('input[name$="-TOTAL_FORMS"]');
    const template = group.querySelector("template");
    const add = group.querySelector("[data-add-row]");
    const rowList = group.querySelector("[data-rows]");
    const liveCount = () => rowList.querySelectorAll("[data-repeat-row]:not([hidden])").length;
    const updateAdd = () => { add.disabled = liveCount() >= 30 || Number(total.value) >= 60; };
    for (const row of rowList.children) {
      row.hidden = row.querySelector('input[name$="-DELETE"]').checked;
      row.querySelector("[data-remove-row]").hidden = false;
    }
    updateAdd();
    add.hidden = false;
    add.addEventListener("click", () => {
      const row = template.content.cloneNode(true);
      for (const element of row.querySelectorAll("[id],[for],[name],[aria-describedby]")) {
        for (const attr of ["id", "for", "name", "aria-describedby"]) {
          if (element.hasAttribute(attr)) element.setAttribute(attr, element.getAttribute(attr).replaceAll("__prefix__", total.value));
        }
      }
      row.querySelector("[data-remove-row]").hidden = false;
      row.querySelector("[data-repeat-row]").classList.add("wizard-row-added");
      const first = row.querySelector('select, input[type="text"]');
      rowList.append(row);
      total.value = String(Number(total.value) + 1);
      updateAdd();
      first.focus();
    });
    rowList.addEventListener("click", event => {
      const button = event.target.closest("[data-remove-row]");
      if (!button) return;
      const row = button.closest("[data-repeat-row]");
      row.querySelector('input[name$="-DELETE"]').checked = true;
      row.hidden = true;
      updateAdd();
      updateNextLabel();
      (add.disabled ? next : add).focus();
    });
  }

  form.addEventListener("input", updateNextLabel);
  form.addEventListener("change", updateNextLabel);
  back.addEventListener("click", () => show(editing ? reviewIndex : index - 1));
  next.addEventListener("click", () => {
    const invalid = invalidField(index);
    if (invalid) report(invalid);
    else show(editing ? reviewIndex : index + 1);
  });
  form.addEventListener("submit", event => {
    if (index !== reviewIndex) {
      event.preventDefault();
      next.click();
      return;
    }
    for (let step = 0; step < reviewIndex; step++) {
      const invalid = invalidField(step);
      if (!invalid) continue;
      event.preventDefault();
      show(step, {edit: true});
      report(invalid);
      break;
    }
  });

  form.noValidate = true;
  progress.hidden = false;
  const withErrors = steps.findIndex(step => step.querySelector(".errorlist:not([hidden] .errorlist)"));
  show(withErrors < 0 ? 0 : withErrors, {focus: withErrors >= 0});
})();
