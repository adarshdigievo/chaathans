(() => {
  "use strict";
  const one = (selector) => document.querySelector(selector);
  const all = (selector) => [...document.querySelectorAll(selector)];
  const listen = (selector, handler) => all(selector).forEach((el) => el.addEventListener("click", handler));
  const pressed = (el, value) => el.setAttribute("aria-pressed", String(value));

  const toggle = one(".mobile-menu");
  const links = one("#main-links");
  function menu(visible) {
    links.classList.toggle("open", visible);
    toggle.setAttribute("aria-expanded", String(visible));
  }
  toggle.addEventListener("click", () => {
    menu(!links.classList.contains("open"));
    if (links.classList.contains("open")) links.querySelector("a").focus();
  });
  document.addEventListener("click", (e) => {
    if (!toggle.contains(e.target)) menu(false);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && links.classList.contains("open")) {
      menu(false);
      toggle.focus();
    }
  });
  document.addEventListener("focusin", (e) => {
    if (!e.target.closest(".masthead")) menu(false);
  });
  matchMedia("(max-width:740px)").addEventListener("change", () => menu(false));

  const morning = () => document.documentElement.dataset.sky === "dawn";
  const draft = one("#draft");
  const ticket = one("#pending-ticket");
  const pending = ticket.parentElement;
  let replyState = "";
  function refreshScene() {
    const day = morning();
    const time = one("#event time");
    time.textContent = day ? "7:30 AM" : "2:14 AM";
    time.dateTime = day ? "07:30" : "02:14";
    one(".event-message").textContent = day
      ? replyState || "PR #42 needs your review"
      : "Testing a fix for PR #42";
    one("#preview span").textContent = day ? "Morning review" : "See it in action";
    one("#preview i").dataset.icon = day ? "inbox" : "play";
    one("#preview i").classList.toggle("filled", !day);
    renderIcons(one("#preview"));
    one('meta[name="theme-color"]').content = day ? "#b9d9ff" : "#0c1039";
  }
  listen("[data-time]", (e) => {
    const time = e.currentTarget.dataset.time;
    document.documentElement.dataset.sky = time;
    all("[data-time]").forEach((el) => pressed(el, el.dataset.time === time));
    refreshScene();
  });

  const moments = all(".moments article");
  const play = one("#play");
  const next = one("#next");
  const last = moments.length - 1;
  let step = 0;
  let progress;
  function playback(playing) {
    // One clock drives both the visible progress and the next step.
    if (playing && !progress) {
      progress = one("#elapsed").animate({ transform: ["scaleX(0)", "scaleX(1)"] }, 7500);
      progress.onfinish = () => showStep(step + 1, true);
    } else if (playing) {
      progress.play();
    } else {
      progress?.pause();
    }
    play.setAttribute(
      "aria-label",
      playing ? "Pause walkthrough" : step === last ? "Replay walkthrough" : "Play walkthrough",
    );
    play.firstElementChild.dataset.icon = playing ? "pause" : step === last ? "rotate-ccw" : "play";
    play.firstElementChild.classList.toggle("filled", step !== last);
    renderIcons(play);
  }
  function showStep(index, playing = false) {
    if (progress) {
      progress.onfinish = null;
      progress.cancel();
      progress = null;
    }
    step = index;
    moments.forEach((moment, i) => (moment.hidden = i !== index));
    all(".timeline [data-step]").forEach((el) => pressed(el, Number(el.dataset.step) === index));
    one("#position").textContent = index + 1 + " of " + moments.length;
    one("#phase").textContent = ["Watching", "Investigating", "Patch ready", replyState || "Needs you"][
      index
    ];
    one("#back").disabled = index === 0;
    next.querySelector("span").textContent = index === last ? "Try Kanban" : "Next";
    playback(playing && index < last);
  }
  function goTo(target) {
    const section = one(target);
    section.tabIndex = -1;
    section.focus({ preventScroll: true });
    section.scrollIntoView({ block: "start" });
  }
  function jumpToReview(index) {
    showStep(index);
    goTo("#how");
  }
  listen("#preview", () => showStep(morning() ? last : 0, !morning()));
  listen("#event", () => showStep(morning() ? last : 2));
  listen("[data-step]", (e) => {
    const fromReply = e.currentTarget.classList.contains("inline-link");
    showStep(Number(e.currentTarget.dataset.step));
    if (fromReply) next.focus();
  });
  listen("#back", () => showStep(step - 1));
  next.addEventListener("click", () => {
    if (step < last) showStep(step + 1);
    else {
      view("board");
      goTo("#workspace");
    }
  });
  play.addEventListener("click", () => {
    if (step === last) showStep(0, true);
    else playback(progress?.playState !== "running");
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && progress) playback(false);
  });
  new IntersectionObserver((entries) => {
    if (!entries[0].isIntersecting && progress) playback(false);
  }).observe(one(".shift"));

  function syncBoard() {
    const answered = Boolean(replyState);
    one("#reply").hidden = answered;
    one("#receipt").hidden = !answered;
    ticket.querySelector("em").textContent = replyState || "PR #42";
    ticket.querySelector("span").textContent = answered ? "Reply to Maya" : "Review reply to Maya";
    if (answered) one("#results").append(ticket);
    else pending.insertBefore(ticket, one("#empty"));
    updateLanes();
    if (step === last) one("#phase").textContent = replyState || "Needs you";
    refreshScene();
  }
  function decide(approve) {
    replyState = approve ? "Reply approved" : "Reply declined";
    one("#receipt strong").textContent = replyState + " in this example.";
    one("#receipt p").textContent = approve
      ? "“" + draft.value.trim() + "”"
      : "The draft stays unsent. The patch is still available for review.";
    syncBoard();
    one("#retry").focus({ preventScroll: true });
  }
  draft.addEventListener("input", () => draft.setCustomValidity(""));
  one("#reply").addEventListener("submit", (e) => {
    e.preventDefault();
    if (!draft.value.trim()) {
      draft.setCustomValidity("Write a reply before approving it.");
      draft.reportValidity();
      return;
    }
    decide(true);
  });
  listen("#decline", () => decide(false));
  listen("#retry", () => {
    replyState = "";
    syncBoard();
    draft.focus({ preventScroll: true });
  });
  ticket.addEventListener("click", () => jumpToReview(last));

  const bench = one(".workbench");
  // Only these guided examples run in the browser. No messages leave the page.
  const examples = {
    board: {
      title: "Create a Kanban board",
      question: "Which tasks should I put on the board? I can show all your repos or just trail-docs.",
      starters: {
        "All repos": "Add a Kanban board for all my repos. Put tasks that need my approval first.",
        "Just trail-docs": "Make a Kanban board for trail-docs only.",
      },
      approve: "Add board",
    },
    notes: {
      title: "Create a notebook extension",
      question: "What should I call your notebook? Choose a name below or type your own in the message.",
      starters: {
        "Team reports": "Add a notebook extension to my sidebar called Team reports.",
        "Release notes": "Create a notebook for weekly reports called Release notes.",
      },
      approve: "Add extension",
    },
    theme: {
      title: "Change the workspace colors",
      question: "Which colors would you like to try? I’ll show you how they look in this workspace.",
      starters: {
        Light: "Give my workspace a light background and purple buttons.",
        Teal: "Make the workspace dark teal with mint highlights.",
        "Dark blue": "Switch to a dark blue theme with lavender buttons.",
      },
      approve: "Keep theme",
    },
  };
  const prompt = one("#prompt");
  const pageNote = one("#page-note");
  const ask = one("#ask");
  const requests = {};
  let current;
  function updateLanes() {
    const project = requests.board?.proposal?.project;
    all(".lanes > div").forEach((lane) => {
      const cards = [...lane.querySelectorAll(".ticket")];
      for (const card of cards)
        card.hidden = !!project && card.querySelector("small").textContent !== project;
      const count = cards.filter((card) => !card.hidden).length;
      lane.querySelector("h4 span").textContent = count;
      lane.querySelector("p").hidden = count > 0;
    });
  }
  function palette(color, message = "") {
    bench.dataset.palette = color;
    all("[data-color]").forEach((el) => pressed(el, el.dataset.color === color));
    one("#theme-message").textContent = message;
  }
  function describe(name, message) {
    if (name === "board" && /\b(kanban|board)\b/i.test(message)) {
      const project = message
        .toLowerCase()
        .match(/\b(trail-docs|tide-api|maintainer-lab|field-notes)\b/)?.[0];
      return {
        project,
        reply:
          "Here’s a board for " +
          (project || "all your repos") +
          ". The first column shows decisions waiting for you.",
      };
    }
    if (name === "notes" && /\b(notebook|extension|report)\b/i.test(message)) {
      const label =
        message
          .match(/\b(?:called|named)\s+(.+)/i)?.[1]
          .replace(/^[“"]|[.”"]+$/g, "")
          .trim() || "Team reports";
      if (label.length > 40) return;
      return {
        label,
        text: requests.notes.saved?.text || "",
        reply:
          "Try the weekly report page in “" + label + "”. Add the extension to set up a recurring report.",
      };
    }
    if (name === "theme") {
      const color = /\b(teal|lagoon|mint)\b/i.test(message)
        ? "lagoon"
        : /\b(light|paper|white)\b/i.test(message)
          ? "paper"
          : /\b(dark|blue|midnight)\b/i.test(message)
            ? "midnight"
            : null;
      if (color)
        return {
          color,
          reply: "I’ve changed the colors for this preview. Keep the theme or try another one below.",
        };
    }
  }
  function showChat(name) {
    const example = examples[name];
    const chat = (requests[name] ??= { draft: Object.values(example.starters)[0] });
    const { proposal, saved } = chat;
    const applied = proposal && proposal === saved;
    one("#request-title").textContent = example.title;
    one("#prompt-help").textContent = "";
    one("#sent").hidden = !proposal;
    one("#sent").textContent = proposal?.message || "";
    one("#answer").textContent = applied ? proposal.confirmation : proposal?.reply || example.question;
    ask.hidden = !!proposal;
    one(".request-actions").hidden = !proposal;
    if (!proposal) {
      one("#cancel-edit").hidden = !saved;
      prompt.value = chat.draft;
      one("#suggestions").replaceChildren(
        ...Object.entries(example.starters).map(([label, text]) => {
          const button = document.createElement("button");
          button.type = "button";
          button.textContent = label;
          button.onclick = () => {
            prompt.value = chat.draft = text;
            one("#prompt-help").textContent = "";
            prompt.focus();
          };
          return button;
        }),
      );
      return;
    }
    one("#keep").hidden = applied;
    one("#keep").textContent = example.approve;
    one("#revise").textContent = applied ? "Change in chat" : "Edit request";
    one("#discard").hidden = applied;
    if (name === "board") {
      one("#board-name").textContent = proposal.project ? "Kanban · " + proposal.project : "Kanban";
      updateLanes();
    } else if (name === "notes") {
      one("#notebook-name").textContent = proposal.label;
      pageNote.value = proposal.text;
      schedule.hidden = !applied || chat.reviewing;
      review.hidden = !applied || !chat.reviewing;
    } else {
      palette(proposal.color);
    }
  }
  function view(name, focus = false) {
    current = name;
    palette(requests.theme?.saved?.color || "midnight");
    one("#request").hidden = !examples[name];
    if (examples[name]) showChat(name);
    const composing = examples[name] && !requests[name].proposal;
    const themeSaved = name === "theme" && requests.theme.proposal === requests.theme.saved;
    all("[data-pane]").forEach((el) => (el.hidden = composing || themeSaved || el.dataset.pane !== name));
    all("[data-view]").forEach((el) => pressed(el, el.dataset.view === name));
    if (focus) {
      const heading = one(".desk-main section:not([hidden]) h3");
      heading.tabIndex = -1;
      heading.focus();
    }
  }
  prompt.addEventListener("input", () => {
    requests[current].draft = prompt.value;
    one("#prompt-help").textContent = "";
  });
  prompt.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      ask.requestSubmit();
    }
  });
  ask.addEventListener("submit", (e) => {
    e.preventDefault();
    const message = prompt.value.trim();
    const proposal = describe(current, message);
    if (!proposal) {
      one("#prompt-help").textContent =
        current === "notes"
          ? "Ask for a notebook with a name up to 40 characters long."
          : "This demo understands the options above. Choose one to fill in the message.";
      prompt.focus();
      return;
    }
    requests[current].proposal = { ...proposal, message };
    view(current, true);
  });
  pageNote.addEventListener("input", () => {
    requests.notes.proposal.text = pageNote.value;
  });
  listen("#keep", () => {
    const chat = requests[current];
    const choice = chat.proposal;
    choice.confirmation =
      current === "board"
        ? "I added the board to your sidebar."
        : current === "notes"
          ? "I added “" + choice.label + "” to this project. You can now schedule a weekly report."
          : "I saved the " +
            one('[data-color="' + choice.color + '"]').textContent +
            " theme. Open another tab to try it.";
    chat.saved = choice;
    chat.reviewing = false;
    view(current, true);
  });
  listen("#revise", () => {
    requests[current].proposal = null;
    view(current);
    prompt.focus();
  });
  listen("#discard, #cancel-edit", () => {
    const chat = requests[current];
    chat.proposal = chat.saved;
    chat.draft = chat.saved?.message || Object.values(examples[current].starters)[0];
    view(current, true);
  });
  listen("[data-view]", (e) => view(e.currentTarget.dataset.view));
  listen("[data-open]", (e) => {
    const name = e.currentTarget.dataset.open;
    if (name === "initiative") one("#trial").open = true;
    view(name, true);
  });
  function initiative(level) {
    all("[data-level]").forEach((el) => pressed(el, el.dataset.level === level));
    all("[data-example]").forEach((el) => (el.hidden = el.dataset.example !== level));
    one("#paused").hidden = level !== "off";
    one("#trial").open = level === "high";
  }
  listen("[data-level]", (e) => initiative(e.currentTarget.dataset.level));
  function tool(name) {
    all("[data-detail]").forEach((el) => (el.hidden = el.dataset.detail !== name));
    all(".segmented [data-tool]").forEach((el) => pressed(el, el.dataset.tool === name));
  }
  listen("[data-tool]", (e) => {
    tool(e.currentTarget.dataset.tool);
    if (e.currentTarget === one(".ticket[data-tool]")) view("tools", true);
  });
  listen("[data-color]", (e) => {
    requests.theme.proposal.color = e.currentTarget.dataset.color;
    palette(requests.theme.proposal.color, "Previewing " + e.currentTarget.textContent);
  });

  const result = one("#watch-result");
  const schedule = one("#schedule");
  const review = one("#schedule-review");
  function setWatch(el, running) {
    el.textContent = running ? "Pause" : "Resume";
    el.setAttribute("aria-label", el.textContent + " " + el.dataset.watch);
    el.dataset.running = String(running);
  }
  all(".toggle-watch").forEach((el) => {
    setWatch(el, true);
    el.addEventListener("click", () => {
      const running = el.dataset.running !== "true";
      setWatch(el, running);
      result.textContent = el.dataset.watch + (running ? " resumed." : " paused.");
    });
  });
  const sample = one("#schema-test");
  function toggleSample(open) {
    result.textContent = "";
    sample.hidden = !open;
    one("#schema").setAttribute("aria-expanded", String(open));
    one("#schema").textContent = open ? "Close" : "Try a check";
    if (open) one("#example").focus();
  }
  listen("#schema", () => toggleSample(sample.hidden));
  sample.addEventListener("input", () => {
    result.textContent = "";
  });
  sample.addEventListener("submit", (e) => {
    e.preventDefault();
    let data;
    try {
      data = JSON.parse(one("#example").value);
    } catch {
      result.textContent = "Invalid JSON. Check your quotes and commas.";
      return;
    }
    if (!data || typeof data !== "object" || Array.isArray(data)) {
      result.textContent = "Check failed. Expected a JSON object.";
      return;
    }
    const missing = ["id", "status"].filter((field) => !Object.hasOwn(data, field));
    result.textContent = missing.length
      ? "Check failed. Missing " + missing.join(" and ") + "."
      : "Check passed. The response includes both required fields, id and status.";
  });
  const cadence = () => one("#weekday").value + "s at " + one("#hour").value + " · UTC";
  function reviewing(active) {
    requests.notes.reviewing = active;
    schedule.hidden = active;
    review.hidden = !active;
  }
  schedule.addEventListener("submit", (e) => {
    e.preventDefault();
    one("#schedule-review p").textContent =
      "Update the weekly report? " +
      cadence() +
      ". Save open reviews and failed checks to " +
      requests.notes.saved.label +
      " / Weekly report.";
    reviewing(true);
    one("#confirm-schedule").focus();
  });
  listen("#edit-schedule", () => {
    reviewing(false);
    one("#weekday").focus();
  });
  listen("#confirm-schedule", () => {
    one("#schedule-time").textContent = cadence();
    reviewing(false);
    view("watches", true);
    result.textContent =
      "Weekly report updated. Results go to " + requests.notes.saved.label + " / Weekly report.";
  });

  listen("#reset", () => {
    for (const name of Object.keys(requests)) delete requests[name];
    initiative("high");
    tool("output");
    sample.reset();
    toggleSample(false);
    schedule.reset();
    one("#schedule-time").textContent = cadence();
    all(".toggle-watch").forEach((el) => setWatch(el, true));
    one("#reply").reset();
    draft.setCustomValidity("");
    replyState = "";
    showStep(0);
    syncBoard();
    view("board");
  });
  view("board");

  let copiedTimer;
  listen("#copy", async () => {
    const code = one("#install");
    const feedback = one("#copied");
    clearTimeout(copiedTimer);
    try {
      await navigator.clipboard.writeText(code.textContent);
      feedback.textContent = "Commands copied.";
    } catch {
      const range = document.createRange();
      range.selectNodeContents(code);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      feedback.textContent = "Commands selected. Use your device’s Copy action.";
    }
    copiedTimer = setTimeout(() => {
      feedback.textContent = "";
    }, 4500);
  });
})();
