(() => {
  const dialog = document.getElementById("add-workplace");
  if (typeof dialog?.showModal !== "function") return;
  const form = dialog.querySelector("form");
  const fields = form.querySelector("[data-job-fields]");
  const initialFields = fields.innerHTML;
  const save = form.querySelector("[type=submit]");
  const cancel = form.querySelector("[data-cancel-workplace]");
  const error = form.querySelector(".workplace-error");
  const title = dialog.querySelector("h2");
  const status = document.getElementById("workplace-status");
  let trigger = document.querySelector("[data-add-workplace]");
  trigger.setAttribute("aria-haspopup", "dialog");

  function showFields(html) {
    fields.innerHTML = html;
    setupCompanyPicker(fields.querySelector("[data-companies]"));
    updateJobOptions(form);
  }

  document.getElementById("editor-form").addEventListener("click", event => {
    if (!event.target.closest("[data-add-workplace]") || event.defaultPrevented ||
        event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    status.textContent = "";
    dialog.showModal();
    if (matchMedia("(pointer:fine)").matches) form.elements.organization.focus({preventScroll: true});
  });
  cancel.addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", event => { if (save.disabled) event.preventDefault(); });
  dialog.addEventListener("close", () => {
    showFields(initialFields);
    error.hidden = true;
    trigger.focus({preventScroll: true});
  });

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (save.disabled) return;
    save.disabled = cancel.disabled = true;
    save.textContent = "Сохраняем…";
    error.hidden = true;
    try {
      const response = await fetch(form.action, {
        method: "POST", body: new FormData(form), headers: {"X-Requested-With": "XMLHttpRequest"},
      });
      if (response.redirected || (!response.ok && response.status !== 422)) throw new Error();
      const {html} = await response.json();
      if (response.status === 422) {
        showFields(html);
        (fields.querySelector('[aria-invalid="true"]') || title).focus();
        return;
      }
      const result = document.createElement("template");
      result.innerHTML = html;
      document.getElementById("experience").replaceWith(result.content);
      trigger = document.querySelector("[data-add-workplace]");
      trigger.setAttribute("aria-haspopup", "dialog");
      dialog.close();
      // The native dialog opener was replaced along with the updated workplace list.
      trigger.focus({preventScroll: true});
      status.textContent = "Место работы добавлено.";
    } catch {
      error.textContent = "Не удалось получить ответ о сохранении. Проверьте список мест работы.";
      error.hidden = false;
    } finally {
      save.textContent = "Сохранить";
      save.disabled = cancel.disabled = false;
    }
  });
})();
