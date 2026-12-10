const pendingPhotos = new WeakSet();

async function retryPendingPhoto(image, needed = () => image.isConnected) {
  const url = image.currentSrc || image.src;
  if (!url || new URL(url).origin !== location.origin || !url.endsWith(".webp")) return false;
  const status = performance.getEntriesByName(url, "resource").at(-1)?.responseStatus;
  if (status && status !== 503) return false;
  if (pendingPhotos.has(image)) return true;
  pendingPhotos.add(image);
  try {
    // HEAD distinguishes a worker's active lease from a persistent 404 even on browsers
    // without responseStatus. The ordinary image GET still checks the current viewer.
    for (const delay of [1000, 2000, 4000, 8000, 16000, 16000]) {
      await new Promise(resolve => setTimeout(resolve, delay));
      if (!needed() || image.src !== url) return true;
      const state = await fetch(url, {method: "HEAD", cache: "no-store"});
      if (state.ok && !state.redirected && state.headers.get("Content-Type") === "image/webp") {
        if (needed() && image.src === url) image.src = url;
        return true;
      }
      if (state.status !== 503 || !state.headers.has("Retry-After")) break;
    }
  } catch {
    // Keep the existing fallback if the connection itself failed.
  } finally {
    pendingPhotos.delete(image);
  }
  return false;
}

async function hideMissingPhoto(image) {
  if (!image.matches?.(".member-photo, .card-photo, .account-photo, .project-cover img, .storefront-art img, .spotlight-wide-image")) return;
  if (await retryPendingPhoto(image)) return;
  if (image.matches(".project-cover img")) image.parentElement.hidden = true;
  else image.hidden = true;
}
document.addEventListener("error", event => hideMissingPhoto(event.target), true);
function showLoadedAvatar(image) {
  if (image.matches?.(".member-photo, .account-photo") && image.naturalWidth) {
    image.hidden = false;
    image.classList.add("photo-ready");
  }
}
document.addEventListener("load", event => showLoadedAvatar(event.target), true);
document.querySelectorAll("img.member-photo, .account-photo, .project-cover img, .storefront-art img, .spotlight-wide-image").forEach(image => {
  if (!image.complete) return;
  if (image.naturalWidth) showLoadedAvatar(image);
  else hideMissingPhoto(image);
});
