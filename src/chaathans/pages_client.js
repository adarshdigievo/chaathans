(() => {
  const { port1, port2 } = new MessageChannel();
  const pending = new Map();
  let sequence = 0;
  let waitingForPaint = false;
  function revealActions(root) {
    if (waitingForPaint || root.hasAttribute("data-chaathans-actions-ready")) return;
    waitingForPaint = true;
    // A sandboxed document can run animation frames before Chromium starts routing
    // pointer input into its surface. Wait for visible content in this frame.
    const observer = new IntersectionObserver(entries => {
      if (!entries.some(entry => entry.isIntersecting && entry.isVisible !== false)) return;
      observer.disconnect();
      requestAnimationFrame(() => { root.dataset.chaathansActionsReady = ""; });
    }, "isVisible" in IntersectionObserverEntry.prototype ? {trackVisibility:true, delay:100} : {});
    observer.observe(root);
  }
  port1.onmessage = ({ data }) => {
    if (data?.type === "theme") {
      const root = document.documentElement;
      if (data.mode === "light" || data.mode === "dark") {
        root.dataset.theme = data.mode;
        root.style.colorScheme = data.mode;
      }
      revealActions(root);
      for (const [key, value] of Object.entries(data.variables)) {
        if (value) root.style.setProperty(key, value);
      }
      return;
    }
    const task = pending.get(data?.id);
    if (!task) return;
    clearTimeout(task.timer);
    pending.delete(data.id);
    if (data.error) task.reject(Object.assign(new Error(data.error), { status: data.status }));
    else task.resolve(data.result);
  };

  function call(request) {
    const id = ++sequence;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(id);
        reject(new Error("The notebook did not receive a reply. Reopen it and check the saved page."));
      }, 30000);
      pending.set(id, { resolve, reject, timer });
      port1.postMessage({ id, request });
    });
  }

  const capabilities = JSON.parse(document.getElementById("chaathans-capabilities").textContent);
  const actions = new Map(Object.entries(capabilities.actions));
  function showFeedback(anchor, text, role) {
    let status = document.getElementById("chaathans-action-feedback");
    if (!status) {
      status = document.createElement("p");
      status.id = "chaathans-action-feedback";
      status.className = "chaathans-action-feedback";
    }
    status.setAttribute("role", role);
    const group = anchor.closest(".chaathans-project-actions");
    if (group) group.append(status);
    else anchor.after(status);
    status.textContent = text;
    status.scrollIntoView({block:"nearest", inline:"nearest"});
  }

  if (actions.size) {
    document.addEventListener("DOMContentLoaded", () => {
      const controls = document.createElement("nav");
      controls.setAttribute("aria-label", "Project actions");
      for (const [key, label] of actions) {
        const provided = document.querySelector('button[data-chaathans-action="' + key + '"]');
        if (provided) {
          if (capabilities.notebook && provided.parentElement === document.body) controls.append(provided);
          continue;
        }
        const button = document.createElement("button");
        button.type = "button";
        button.className = "standard";
        button.dataset.chaathansAction = key;
        button.textContent = label;
        controls.append(button);
      }
      if (controls.childElementCount) {
        controls.className = "chaathans-project-actions";
        document.body.prepend(controls);
      }
    });
    document.addEventListener("click", event => {
      const button = event.target instanceof Element && event.target.closest("button[data-chaathans-action]");
      if (!event.isTrusted || !button || button.disabled || !actions.has(button.dataset.chaathansAction)) return;
      event.preventDefault();
      call({operation:"hostAction", action:button.dataset.chaathansAction})
        .then(result => { if (result?.preview) showFeedback(button, result.preview, "status"); })
        .catch(error => showFeedback(button, error.message, "alert"));
    }, true);
  }
  if (capabilities.pages) window.chaathans = Object.freeze({ preview: capabilities.preview, pages: Object.freeze({
    list: () => call({ operation: "list" }),
    get: id => call({ operation: "get", page_id: id }),
    create: fields => call({ ...fields, operation: "create" }),
    update: (id, revision, fields) => call({ ...fields, operation: "update", page_id: id, revision }),
    append: (id, markdown) => call({ operation: "append", page_id: id, markdown }),
    delete: (id, revision) => call({ operation: "delete", page_id: id, revision }),
    renderMarkdown: markdown => call({ operation: "renderMarkdown", markdown }),
    requestLink: async url => {
      const anchor = document.activeElement;
      const result = await call({ operation: "requestLink", url });
      if (result?.preview && anchor instanceof HTMLElement) showFeedback(anchor, result.preview, "status");
    },
    getSelection: () => call({ operation: "getSelection" }),
    setSelection: page_id => call({ operation: "setSelection", page_id }),
    getDraft: () => call({ operation: "getDraft" }),
    setDraft: draft => call({ operation: "setDraft", draft }),
  }) });
  const key = new URLSearchParams(location.hash.slice(1)).get("bridge");
  parent.postMessage({ type: "chaathans.pages.connect", key }, "*", [port2]);
})();
