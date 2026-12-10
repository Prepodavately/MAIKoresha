document.getElementById("invitation-copy").addEventListener("click", async () => {
  const field = document.getElementById("invitation-url");
  const status = document.getElementById("copy-status");
  try {
    await navigator.clipboard.writeText(field.value);
    status.textContent = "Ссылка скопирована.";
  } catch {
    field.select();
    status.textContent = "Ссылка выделена. Скопируйте её вручную.";
  }
});
