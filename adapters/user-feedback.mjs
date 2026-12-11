// Mount at a first-party page section; the product supplies its own same-origin server callback.
export function mountFeedback(container, { port, labels, reasons, submit }) {
  const doc = container.ownerDocument;
  const form = doc.createElement("form");
  form.setAttribute("aria-label", labels.title);
  const select = doc.createElement("select");
  select.setAttribute("aria-label", labels.reason);
  select.required = true;
  const placeholder = doc.createElement("option");
  placeholder.value = "";
  placeholder.textContent = labels.reason;
  select.append(placeholder);
  for (const [id, name] of Object.entries(reasons)) {
    const option = doc.createElement("option");
    option.value = id;
    option.textContent = name;
    select.append(option);
  }
  const button = doc.createElement("button");
  button.textContent = labels.send;
  const status = doc.createElement("p");
  status.setAttribute("role", "status");
  form.append(select, button, status);
  container.append(form);
  let last = null;
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!select.value || button.disabled) return;
    button.disabled = true;
    select.disabled = true;
    try {
      if (last?.reason !== select.value) {
        last = { id: globalThis.crypto.randomUUID(), port, reason: select.value };
      }
      await submit(last);
      select.value = "";
      last = null;
      status.textContent = labels.done;
    } catch {
      status.textContent = labels.retry;
    } finally {
      select.disabled = false;
      button.disabled = false;
    }
  });
  return () => form.remove();
}
