// Fragments stay in the browser. Exchange the secret in a CSRF-protected POST.
const inviteForm = document.getElementById("invitation-link");
inviteForm.elements.token.value = location.hash.slice(1);
history.replaceState(null, "", location.pathname);
inviteForm.submit();
