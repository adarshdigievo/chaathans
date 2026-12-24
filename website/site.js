// The homepage: the controls in each panel, and where the 3D camera goes while you scroll.
(() => {
  const root = document.documentElement;
  const $ = (selector) => document.querySelector(selector);
  const $$ = (selector) => [...document.querySelectorAll(selector)];
  const icon = (name) => `<svg class="i" aria-hidden="true"><use href="assets/icons.svg#${name}"/></svg>`;
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  const phone = matchMedia("(max-width: 819px), (max-aspect-ratio: 1/1), (max-height: 520px) and (pointer: coarse)");
  const barFolds = matchMedia("(max-width: 860px), (max-height: 520px)");
  let office = null;

  /* ---- panels ---- */
  const press = (button) => {
    for (const other of button.parentNode.children) other.setAttribute("aria-pressed", other === button);
  };
  // Each group of buttons shows one of the choices next to it.
  const choose = (group, change) => {
    $(group).addEventListener("click", (event) => {
      const button = event.target.closest("button");
      if (!button) return;
      press(button);
      change(button.value);
    });
  };
  const show = (stack, name) => {
    for (const choice of $(stack).children) choice.classList.toggle("on", choice.dataset.for === name);
  };
  const answer = (row, texts, then) => {
    $(row).addEventListener("click", (event) => {
      const button = event.target.closest("button");
      if (!button) return;
      const out = $(row + "-say");
      out.textContent = texts[button.value];
      out.hidden = false;
      $(row).hidden = true;
      out.focus({ preventScroll: true });
      if (button.value === "yes") then?.();
    });
  };

  function setRole(role) {
    $("#watches").classList.toggle("contributor", role === "contributor");
    show("#role-say", role);
    office?.role(role === "contributor" ? 2 : 4);
  }
  choose("#roles", setRole);

  let level = 1;
  function setLevel(value) {
    level = Number(value);
    show("#level-say", value);
    office?.level(level);
  }
  choose("#levels", setLevel);
  choose("#files", (value) => show("#code", value));
  choose("#seconds", () => {});

  const look = {};
  $("#says").addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.value) look[button.value] = !look[button.value];
    else for (const name in look) look[name] = false;
    for (const other of $$("#says button[aria-pressed]")) other.setAttribute("aria-pressed", !!look[other.value]);
    office?.paint(look);
  });

  answer("#keep", { yes: "Kept. It is in your project now.", no: "Skipped. It will remember that." });
  answer("#approve", { yes: "Done. The fix is in, and Ravi has an answer.", no: "OK. They wait here for you." }, () => office?.cheer());

  const toss = $("#toss"), tossSay = $("#toss-say");
  toss.addEventListener("click", () => {
    if (!office || toss.getAttribute("aria-disabled") === "true") return;
    office.toss();
    toss.setAttribute("aria-disabled", "true");
    tossSay.textContent = "The box is gone.";
  });
  const freshBox = () => {
    toss.removeAttribute("aria-disabled");
    tossSay.textContent = "Here is a new one.";
  };

  const names = ["Fix the login test", "Upgrade React", "Answer issue 301", "Write the release notes", "Find the memory leak", "Check every link", "Resize the images", "Translate to Malayalam", "Remove old flags", "Add a CSV export", "Move to pnpm", "Explain that crash", "Make search faster", "Clean up the tests", "Draft the changelog", "Dark mode for invoices"];
  const marks = ["codex", "claude", "copilot"];
  const MOST = 70;
  let made = 0, running = 6, pending = 0;
  function addRow() {
    const jobs = $("#jobs");
    jobs.insertAdjacentHTML("afterbegin", `<div>${icon(marks[made % 3])}${names[made++ % names.length]}${icon("i-loader-circle")}</div>`);
    while (jobs.children.length > 6) jobs.lastChild.remove();
  }
  for (let i = 0; i < 5; i++) addRow();
  function addJob() {
    pending--;
    office?.join();
    $("#n").textContent = ++running;
    addRow();
    // Announce a batch once, after the last animated row.
    if (!pending) $("#jobs-status").textContent = running + " chats running at once";
    if (running >= MOST) for (const button of $$("#more button")) button.setAttribute("aria-disabled", "true");
  }
  $("#more").addEventListener("click", (event) => {
    const count = Math.min(Number(event.target.closest("button")?.value ?? 0), MOST - running - pending);
    pending += count;
    for (let i = 0; i < count; i++) setTimeout(addJob, root.classList.contains("motion") ? i * 110 : 0);
  });

  new IntersectionObserver((entries) => $("#bars").classList.toggle("go", entries[0].isIntersecting), { threshold: 0.6 }).observe($("#bars"));

  const agent = navigator.userAgent;
  const mine = /Android|iPhone|iPad/.test(agent) ? null : /Mac/.test(agent) ? "mac" : /Win/.test(agent) ? "win" : /Linux/.test(agent) ? "linux" : null;
  if (mine) $(`#os [data-os=${mine}]`).classList.add("me");

  /* ---- camera stops, one for each section ----
     t: what to look at, d: distance, az and el: angles, bg: page colour, n: night,
     sx and sy: how far to move the subject from the centre of a wide window,
     room: how far to step back on a phone. */
  const stops = {
    top: { t: [0, 0.6, -0.2], d: 55, az: 36, el: 30, bg: "#c9efe3", sx: 0.19, sy: -0.075, room: 1.46 },
    post: { t: [-5, 1.7, -4.1], d: 14, az: 27, el: 25, bg: "#bfe2f6" },
    role: { t: [-7.6, 1.75, -1.7], d: 14, az: 66, el: 17, bg: "#ffe39a" },
    bench: { t: [0.2, 1.15, -4.4], d: 14, az: 33, el: 21, bg: "#ffdcae" },
    check: { t: [-4.8, 1, 2.2], d: 14.5, az: 12, el: 17, bg: "#f9ccd6" },
    level: { t: [-1.75, 1.1, 3.7], d: 15.5, az: 10, el: 20, bg: "#c4ecd2", room: 0.96 },
    race: { t: [4.5, 0.9, -3.6], d: 18.5, az: 34, el: 27, bg: "#1d2548", n: 1, room: 1.42 },
    paint: { t: [0, 0.9, 0.2], d: 38, az: 30, el: 27, bg: "#d5d0f7", sx: 0.18, room: 1.72 },
    glass: { t: [1.2, 1.3, 1.4], d: 14.5, az: 30, el: 20, bg: "#c4ecd2" },
    crowd: { t: [0, 0.2, 0.6], d: 43, az: 24, el: 44, bg: "#d5d0f7", sx: 0.175, room: 1.62 },
    desk: { t: [5.7, 1.35, 3], d: 14.5, az: 14, el: 13, bg: "#ffe39a" },
    get: { t: [0, 0.6, 0], d: 52, az: 56, el: 28, bg: "#c9efe3", sx: 0.19, room: 1.42 },
  };
  const sections = $$("main > section");
  const keys = sections.map((section) => stops[section.id]);
  const index = (id) => sections.findIndex((section) => section.id === id);
  const starts = [], ends = []; // scroll positions where each stop begins and ends
  let view = 0, wide = 0, reading = 0;
  const coarse = matchMedia("(pointer: coarse)");
  // Ignore the phone address bar opening and closing during a swipe.
  const resized = () => innerWidth !== wide || Math.abs(innerHeight - view) > (coarse.matches ? 130 : 0);

  // A tall panel still owns the scroll position at its lower edge, even
  // if the camera has already moved halfway towards the next scene.
  function readingStop() {
    for (let i = 0; i < starts.length - 1; i++) {
      if (scrollY < (ends[i] + starts[i + 1]) / 2) return i;
    }
    return starts.length - 1;
  }
  let linkTimer;
  function syncLink() {
    const linked = sections[index(location.hash.slice(1))];
    if (!linked) return;
    let current = sections[reading];
    if (!office) {
      const inset = barFolds.matches && root.classList.contains("folds") ? 78 : 20;
      // At the end the last panel may not be tall enough to reach the header.
      if (scrollY + innerHeight >= root.scrollHeight - 2) current = sections.at(-1);
      else {
        const linkedBox = linked.getBoundingClientRect();
        if (linkedBox.top <= inset + 1 && linkedBox.bottom > inset) return;
        // Ignore the previous panel's padding and subpixel overlap at the header.
        current = sections.find(section => {
          const box = section.firstElementChild.getBoundingClientRect();
          return box.bottom > inset + 1 && box.top < innerHeight;
        }) || linked;
      }
    }
    if (current !== linked) history.replaceState(history.state, "", "#" + current.id);
  }
  addEventListener("scroll", () => {
    // A shorter page can clamp scrollY before the resize event arrives.
    if (office) {
      if (resized()) return;
      reading = readingStop();
    }
    // WebKit can reapply a fragment on reload. Wait out smooth scrolling
    // before changing a section link, leaving unanchored URLs alone.
    clearTimeout(linkTimer);
    if (location.hash) linkTimer = setTimeout(syncLink, 150);
  }, { passive: true });

  // Find where each panel sits best. Links to a section, scroll snapping and the camera all use that position.
  function measure() {
    if (!root.classList.contains("room")) {
      for (const section of sections) section.style.scrollMarginTop = barFolds.matches && root.classList.contains("folds") ? "78px" : "20px";
      return;
    }
    const changed = resized();
    if (changed) { wide = innerWidth; view = innerHeight; }
    const top = barFolds.matches ? 80 : 24;
    const tall = $("#c").clientHeight || view;
    sections.forEach((section, i) => {
      const box = section.getBoundingClientRect();
      const panel = section.firstElementChild.getBoundingClientRect();
      const inside = panel.top - box.top;
      let rest = 0;
      if (i && phone.matches) rest = Math.min(box.height - view, inside - top);
      else if (i) rest = panel.height + 2 * top > view ? inside - top : (box.height - view) / 2;
      section.style.scrollMarginTop = -rest + "px";
      starts[i] = box.top + scrollY + rest;
      ends[i] = Math.max(starts[i], box.bottom + scrollY - view);
      if (!phone.matches) return;
      // On a phone, put the scene in the space that the text leaves free.
      const from = i ? top - 8 : inside + panel.height + 8;
      const to = i ? Math.max(from + 60, inside - rest - 8) : Math.max(view - 14, from + 60);
      keys[i].my = 0.5 - (from + to) / 2 / tall;
      keys[i].fit = Math.min(2.2, Math.max(1, (0.4 * tall) / (to - from))) * (keys[i].room ?? 1.1);
    });
    if (changed && office) {
      drag = null;
      touches++;
      scrollTo({ top: starts[reading], behavior: "instant" });
    }
    office?.wake();
  }
  function at() {
    if (scrollY <= starts[0]) return 0;
    for (let i = 0; i < starts.length - 1; i++) if (scrollY < starts[i + 1]) return i + (scrollY - starts[i]) / (starts[i + 1] - starts[i]);
    return starts.length - 1;
  }
  const near = (id, distance) => Math.abs(at() - index(id)) < distance;

  // The browser goes to #get before the panels are measured, so go there once more.
  const navigation = performance.getEntriesByType("navigation")[0]?.type;
  let moved = false;
  for (const type of ["wheel", "touchstart", "keydown", "pointerdown"]) addEventListener(type, () => { moved = true; }, { passive: true, once: true });
  function settle() {
    measure();
    if (!moved && navigation !== "back_forward" && location.hash) {
      const target = document.getElementById(location.hash.slice(1));
      target?.scrollIntoView({ behavior: "instant", block: "start" });
    }
    if (office) reading = readingStop();
  }

  // Some browsers spring back after slow drags or stop between panels
  // after a quick swipe. Check the final position after native scrolling.
  let drag = null, touches = 0;
  // The browser may still be springing back, so check the position again once the page is at rest.
  function goTo(top, quick) {
    const touch = touches, behavior = still.matches ? "instant" : "smooth";
    let last = scrollY, since = performance.now();
    if (!quick && !still.matches) scrollTo({ top, behavior });
    requestAnimationFrame(function check(now) {
      if (touch !== touches) return;
      if (scrollY !== last) { last = scrollY; since = now; }
      if (now - since < 160) requestAnimationFrame(check);
      else if (Math.abs(scrollY - top) > 2) scrollTo({ top, behavior });
    });
  }
  addEventListener("touchstart", (event) => {
    touches++;
    const zoomed = window.visualViewport?.scale > 1.01;
    drag = office && phone.matches && !zoomed && event.touches.length === 1 ? { from: scrollY, y: event.touches[0].clientY, time: event.timeStamp } : null;
  }, { passive: true });
  addEventListener("touchend", (event) => {
    if (!drag) return;
    const { from, y, time } = drag;
    drag = null;
    const moved = y - event.changedTouches[0].clientY;
    const quick = Math.abs(moved) / (event.timeStamp - time) > 0.9;
    if (Math.abs(moved) < 60 || Math.abs(scrollY - from) < 20) return;
    // Only from the edge of a stop. Going back into a tall panel shows its end.
    const edges = moved > 0 ? ends : starts;
    const i = edges.findIndex((edge) => Math.abs(edge - from) < 5);
    const top = moved > 0 ? starts[i + 1] : ends[i - 1];
    if (i >= 0 && top !== undefined) goTo(top, quick);
  }, { passive: true });
  addEventListener("touchcancel", () => { drag = null; }, { passive: true });

  /* ---- labels on the wide view of the office ---- */
  const pins = $$(".pin");
  let drawn = 0;
  function frame(scene) {
    if (++drawn === 30) idle();
    const on = at() < 0.22;
    $("#pins").classList.toggle("off", !on);
    if (!on) return;
    for (const pin of pins) {
      const [x, y] = scene.project(...pin.dataset.at.split(",").map(Number));
      pin.style.transform = `translate(${x}px, ${y}px) translate(-50%, -50%)`;
    }
  }

  // If nothing moves for eight seconds, the office goes to night work. On a phone, only where
  // there is room for the message.
  function idle() {
    let timer, on = false;
    const hush = $("#hush");
    function back() {
      if (!office) return;
      if (on) {
        on = false;
        office.night(0);
        setTimeout(() => { if (!on) hush.classList.remove("on"); }, phone.matches ? 0 : 2600);
      }
      clearTimeout(timer);
      timer = setTimeout(() => {
        if (!office || !root.classList.contains("motion") || document.hidden || ((phone.matches || barFolds.matches) && (at() > 0.1 || view < 760)) || near("race", 0.6) || (at() > 0.5 && (look.dark || near("level", 0.6)))) return;
        on = true;
        office.night(1);
        hush.innerHTML = icon("i-moon") + "Quiet time. It tests an improvement.";
        hush.classList.add("on");
      }, 8000);
    }
    addEventListener("motionchange", back);
    for (const type of ["pointermove", "pointerdown", "scroll", "keydown", "touchstart"]) addEventListener(type, back, { passive: true });
    back();
  }

  /* ---- start ---- */
  function showPicture() {
    // Preserve the current stop when the shorter static page replaces the tour.
    const current = office && sections[readingStop()];
    office = null;
    drag = null;
    touches++;
    $("#c").hidden = true;
    root.classList.remove("room");
    document.body.classList.remove("night", "ready");
    document.body.style.removeProperty("background-color");
    measure();
    current?.scrollIntoView({ behavior: "instant", block: "start" });
  }
  $("#c").addEventListener("webglcontextlost", showPicture, { once: true });
  measure();
  try {
    if (!root.classList.contains("room")) throw Error("the page started without it");
    office = window.Office.start($("#c"), keys, {
      at,
      frame,
      phone: () => phone.matches,
      levelAt: index("level"),
      press: () => { if ($("#approve").hidden) office.cheer(); else $("#approve [value=yes]").click(); },
      fresh: freshBox,
    });
    document.body.classList.add("ready");
  } catch (error) {
    console.info("Showing the page without 3D:", error.message);
    showPicture();
  }
  settle();
  document.fonts?.ready.then(settle);
  addEventListener("load", settle);
  addEventListener("resize", measure);
  const watch = new ResizeObserver(measure);
  for (const section of sections) watch.observe(section.firstElementChild);
})();
