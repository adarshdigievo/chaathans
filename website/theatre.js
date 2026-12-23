// The shadow play at the top of the home page. Puppets, tree and scales are drawn as SVG,
// and each scroll scene gives every piece a position to move towards.
(() => {
  const L = "#ffd27a", D = "#1d0a07";
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  let calm = motion.matches;
  const dots = (d, w = 4, g = 9) => `<path d="${d}" fill="none" stroke="${L}" stroke-width="${w}" stroke-linecap="round" stroke-dasharray="0 ${g}"/>`;
  const gem = (x, y, r) => `<path d="M${x} ${y - r}L${x + r * 0.62} ${y}L${x} ${y + r}L${x - r * 0.62} ${y}Z" fill="${L}"/>`;
  const ring = (x, y, r, w = 4, g = 9) => dots(`M${x - r} ${y}a${r} ${r} 0 1 0 ${2 * r} 0a${r} ${r} 0 1 0 ${-2 * r} 0`, w, g);
  // a leather medallion: scalloped edge, punched rings
  const medal = (x, y, r, c = D) => {
    const n = 12;
    let s = "";
    for (let i = 0; i < n; i++) {
      const a = i / n * 6.2832;
      s += `<circle cx="${(x + Math.cos(a) * r * 0.86).toFixed(1)}" cy="${(y + Math.sin(a) * r * 0.86).toFixed(1)}" r="${(r * 0.26).toFixed(1)}"/>`;
    }
    return `<g fill="${c}"><circle cx="${x}" cy="${y}" r="${r * 0.9}"/>${s}</g>${ring(x, y, r * 0.74, r * 0.11, r * 0.3)}${ring(x, y, r * 0.46, r * 0.09, r * 0.24)}${gem(x, y, r * 0.27)}`;
  };
  const leaf = (x, y, a, s = 1) => `<g transform="translate(${x} ${y}) rotate(${a}) scale(${s})"><path d="M0 0C-13-12-11-32 0-44 11-32 13-12 0 0z" fill="${D}"/><path d="M0-11v-20" stroke="${L}" stroke-width="3" stroke-linecap="round" stroke-dasharray="0 6.500"/></g>`;
  function tree(fresh) {
    const arms = [[-78, 118, -52, 31], [-138, 92, -58, 29], [-194, 58, -52, 25]];
    let s = `<path d="M-17 0C-9-70-9-190-5-262H5C9-190 9-70 17 0z" fill="${D}"/>`;
    for (const [y, x, up, r] of arms) for (const k of [-1, 1]) {
      s += `<path d="M0 ${y}C${k * x * 0.5} ${y + 8} ${k * x} ${y + 6} ${k * x} ${y + up}" fill="none" stroke="${D}" stroke-width="${r * 0.36}" stroke-linecap="round"/>` + leaf(k * x * 0.42, y + 3, k * -22, 0.8) + leaf(k * x * 0.62, y + 6, k * 168, 0.72) + leaf(k * x * 0.84, y, k * 118, 0.78) + medal(k * x, y + up - r * 0.5, r);
    }
    s += medal(0, -286, 33) + leaf(-30, -250, -62, 0.8) + leaf(30, -250, 62, 0.8);
    for (const y of [-78, -138, -194, -232]) s += `<circle cy="${y}" r="5.500" fill="${L}"/>`;
    s += `<path d="M-62 0h124l-12 16h-100zM-74 16h148v16h-148z" fill="${D}"/>` + dots("M-64 24H66", 5, 10);
    if (fresh) s += `<g id="fresh" transform="translate(0 -108) scale(0)"><path d="M0 0C60 12 168 24 172-52" fill="none" stroke="#a3161a" stroke-width="12" stroke-linecap="round"/>${medal(172, -70, 33, "#a3161a")}</g>`;
    return s;
  }
  const arm = () => `<path d="M-11-6Q0-17 11-6L9 58Q0 68-9 58z" fill="${D}"/>` + dots("M0 6V52", 4, 9);
  const fore = () => `<path d="M-9-4Q0-12 9-4L6 46-6 46z" fill="${D}"/><path d="M-13 40h26v9h-26z" fill="${D}"/><path d="M-9 48C-13 62-9 74-3 84L0 70 4 86C11 74 12 62 9 48z" fill="${D}"/>` + dots("M-9 44.500H11", 3.5, 6);
  const HEAD = "M5 4.5l10 6.3a22 22 0 0 1 10 0L35 4.5l-1 13.6c1 2.4 1.2 6.3.4 9.800C33.2 33.2 27.5 36 20 36S6.800 33.2 5.6 27.9c-.8-3.5-.6-7.4.4-9.800Z", EYE = "M10.300 22.300c2.900-4.100 6.200-5.700 10.200-5.700 3.900 0 7.400 1.900 9.700 5.500-2.600 3.900-6.200 5.800-10.100 5.800-3.700 0-7.100-1.800-9.800-5.600Z";
  const heads = {
    imp: `<g transform="translate(-68 -268) scale(3.4)"><path d="${HEAD}" fill="${D}"/><path d="${EYE}" fill="${L}"/><circle class="pu" cx="21.400" cy="22.200" r="2.900" fill="${D}"/></g>` + dots("M-42-236L-19-222", 3.5, 7.5) + dots("M42-236L19-222", 3.5, 7.5) + dots("M-38-170Q0-146 38-170", 4, 9),
    king: `<path d="M-44-176C-52-222-34-240 0-240S52-222 44-176C40-152 22-142 0-142S-40-152-44-176zM-50-222L-40-262-24-240 0-306 24-240 40-262 50-222z" fill="${D}"/><path d="M-30-190Q0-216 30-190 0-166-30-190z" fill="${L}"/><circle class="pu" cy="-190" r="9" fill="${D}"/>` + dots("M-40-228Q0-242 42-228", 4.5, 10) + gem(0, -266, 13) + dots("M-28-162Q0-150 28-162", 4, 9),
    bird: `<path d="M-42-178C-46-224-28-244 2-244 34-244 44-222 46-206L104-178C84-172 62-172 44-172 38-152 22-142 0-142S-38-152-42-178zM-34-232C-50-262-40-284-16-296-18-276-2-268 2-240z" fill="${D}"/><path d="M-22-196Q4-222 32-196 4-174-22-196z" fill="${L}"/><circle class="pu" cx="8" cy="-196" r="9" fill="${D}"/>` + dots("M-28-164Q0-150 26-164", 4, 9) + dots("M-24-256L-12-276", 4, 8)
  };
  const puppet = (id, h) => `<g id="${id}"><g class="rods" stroke="${D}" stroke-width="3.500" opacity=".75"><line class="rl"/><line class="rr"/><line x1="0" y1="40" x2="0" y2="420"/></g>
   <path d="M-46 40L-18 46-24 112-30 124-74 124Q-72 110-50 106zM46 40L18 46 24 112 30 124 74 124Q72 110 50 106z" fill="${D}"/>${dots("M-35 58L-40 104", 4, 9)}${dots("M35 58L40 104", 4, 9)}
   <path d="M-11-152h22v36h-22z" fill="${D}"/><path d="M-42-126Q0-142 42-126L30-52Q0-40-30-52z" fill="${D}"/>
   <path d="M-31-58Q0-46 31-58C62-12 80 22 88 56Q66 46 44 60 22 46 0 62-22 46-44 60-66 46-88 56C-80 22-62-12-31-58z" fill="${D}"/>
   ${dots("M-30-118Q0-86 30-118", 4.5, 9)}${dots("M-22-118Q0-102 22-118", 3.5, 7.5)}${gem(0, -76, 11)}${dots("M-29-50Q0-38 30-50", 4.5, 9)}${dots("M-46-12Q0 8 46-12", 4.5, 10)}${dots("M-66 22Q0 42 66 22", 5, 11)}${[-40, 0, 40].map((x) => gem(x, x ? 8 : 14, 9)).join("")}
   <g class="al" transform="translate(-38 -116)">${arm()}<g class="fl" transform="translate(0 58)">${fore()}</g></g><g class="ar" transform="translate(38 -116)">${arm()}<g class="fr" transform="translate(0 58)">${fore()}</g></g>${heads[h]}</g>`;
  const pillar = (x) => `<g transform="translate(${x} 0)"><path d="M-34-10H34V560H-34z" fill="${D}"/>${dots("M-20 0V560", 5, 12)}${dots("M20 0V560", 5, 12)}${[90, 200, 310, 420].map((y) => medal(0, y, 29)).join("")}</g>`;
  const text = (x, y, t) => `<text x="${x}" y="${y}" text-anchor="middle" font-family="Rozha One" font-size="25" fill="${D}">${t}</text>`;
  const stage = document.getElementById("stage");
  stage.innerHTML = `<defs><radialGradient id="glow" gradientUnits="userSpaceOnUse" cx="720" cy="430" r="800" gradientTransform="translate(0 0)"><stop offset="0" stop-color="#fff0bd"/><stop offset=".26" stop-color="#ffd176"/><stop offset=".55" stop-color="#f39a35"/><stop offset=".8" stop-color="#b9481a"/><stop offset="1" stop-color="#5a180f"/></radialGradient>
   <pattern id="weave" width="5" height="5" patternUnits="userSpaceOnUse"><path d="M0 .5h5M.5 0v5" stroke="#7a2c0a" stroke-opacity=".13"/></pattern><filter id="soft" x="-5%" y="-5%" width="110%" height="110%"><feGaussianBlur stdDeviation=".75"/></filter><filter id="blur"><feGaussianBlur stdDeviation="9"/></filter></defs>
   <rect x="-800" y="-800" width="3040" height="1360" fill="url(#glow)"/>
   <g filter="url(#blur)">${Array.from({ length: 21 }, (_, i) => `<ellipse class="lamp" style="animation-delay:${-(i * 0.73 % 2.3).toFixed(2)}s" cx="${60 + i * 66}" cy="536" rx="13" ry="30" fill="#fffbe0"/>`).join("")}</g>
   <g filter="url(#soft)"><g id="far">${pillar(70)}${pillar(1370)}</g>
   <g id="tree">${tree(1)}</g><g id="copy">${tree()}</g>
   <g id="scale"><path d="M-9 0L-5-330H5L9 0zM-80 0H80V18H-80z" fill="${D}"/>${dots("M-70 9H72", 5, 11)}${medal(0, -336, 25)}<g id="beam"><path d="M-176-5Q0-22 176-5V6Q0-4-176 6z" fill="${D}"/>${dots("M-160 0Q0-13 162 0", 4, 10)}</g>
    ${["pa", "pb"].map((p, i) => `<g id="${p}"><path d="M0 0L-62 150M0 0L62 150" stroke="${D}" stroke-width="3"/><path d="M-74 150H74Q52 190 0 190T-74 150z" fill="${D}"/>${dots("M-52 164Q0 184 54 164", 4.5, 10)}<g transform="translate(0 138) scale(.38)">${tree()}</g>${i ? medal(44, 104, 15, "#a3161a") : ""}${text(0, 222, i ? "New code" : "Old code")}</g>`).join("")}</g>
   ${puppet("king", "king")}${puppet("birdman", "bird")}${puppet("imp", "imp")}
   <g id="scroll"><path d="M-62-84H62V84H-62z" fill="${D}"/><path d="M-76-98H76V-80H-76zM-76 80H76V98H-76z" fill="${D}"/><circle cx="-80" cy="-89" r="11" fill="${D}"/><circle cx="80" cy="-89" r="11" fill="${D}"/><circle cx="-80" cy="89" r="11" fill="${D}"/><circle cx="80" cy="89" r="11" fill="${D}"/>${dots("M-30-56H50", 6, 11)}${dots("M-30-30H34", 6, 11)}${dots("M-30-4H46", 6, 11)}${dots("M-30 22H16", 6, 11)}${dots("M-30 48H40", 6, 11)}<path d="M-51-30h11M-51-4h11M-45.500-9.500v11" stroke="${L}" stroke-width="3.500"/></g>
   <g id="bird"><path d="M-58 0L-118-26-104-4-124 14-98 10-104 30z" fill="${D}"/><path d="M-62 2C-40-32 18-38 46-18L80-10 50 2C28 30-30 28-62 2z" fill="${D}"/><g id="wing"><path d="M-26-12C-40-70 0-104 46-116 34-84 40-40 18-12z" fill="${D}"/>${dots("M-14-26C-16-62 8-86 32-98", 4.5, 10)}${dots("M2-24C2-50 16-66 28-78", 4, 9)}</g><circle cx="42" cy="-12" r="4.500" fill="${L}"/>${dots("M-44 4Q-8 22 26 8", 4.5, 10)}<path d="M76-8L92 8" stroke="${D}" stroke-width="3"/><g transform="translate(98 34) rotate(7)"><path d="M-28-28H28V30H-6L-18 44V30H-28z" fill="${D}"/>${dots("M-16-14H18", 5, 10)}${dots("M-16 0H18", 5, 10)}${dots("M-16 14H8", 5, 10)}</g></g></g>
   <rect x="-800" y="-800" width="3040" height="1360" fill="url(#weave)"/>`;
  // scenes: every actor gets a target, the loop eases towards it
  const $ = (i) => document.getElementById(i);
  const base = { imp: { x: 560, y: 398, s: 1, al: 38, fl: -62, ar: -72, fr: -48, look: 1.5 }, tree: { x: 900, y: 528, s: 1.34, o: 1 }, copy: { x: 900, y: 528, s: 1.34, o: 0 }, bird: { x: -700, y: 70, s: 1 }, king: { x: 2160, y: 412, s: 0.92, al: 30, fl: -70, ar: -30, fr: 70, look: -3 }, birdman: { x: -720, y: 412, s: 0.92, al: 30, fl: -70, ar: -40, fr: -60, look: 3 }, scroll: { x: 700, y: 640, s: 0.7, o: 0 }, scale: { x: 720, y: 1010, s: 1, t: 0 } };
  const S = [
    {},
    { bird: { x: 690, y: 150, s: 1 }, imp: { x: 500, ar: -128, fr: -26, al: 30, fl: -40, look: 2.5 }, tree: { x: 960 } },
    { tree: { x: 1075, o: 0.5 }, copy: { x: 735, s: 0.94, o: 1 }, imp: { x: 500, ar: -74, fr: -34, al: 24, fl: -96 }, bird: { x: 2200, y: -40 } },
    { scale: { y: 532, t: 1 }, imp: { x: 350, ar: -66, fr: -30, look: 2 }, tree: { x: 1200, s: 1, o: 0.4 }, copy: { x: 1200, s: 1, o: 0 }, bird: { x: 2200, y: -40 } },
    { imp: { x: 540, ar: -84, fr: -58, al: 20, fl: -30 }, scroll: { x: 722, y: 262, s: 1, o: 1 }, king: { x: 905, al: 72, fl: 40 }, birdman: { x: 330, ar: -58, fr: -70 }, tree: { x: 1200, s: 1, o: 0.35 }, copy: { x: 1200, s: 1 }, bird: { x: 2200, y: -40 } },
    { imp: { x: 520, ar: -88, fr: -46, al: 30, fl: -64 }, scroll: { x: 712, y: 250, s: 1.22, o: 1 }, tree: { x: 968, s: 1.2 }, copy: { x: 968, s: 1.2 }, bird: { x: 2200, y: -40 } }
  ];
  const now = JSON.parse(JSON.stringify(base));
  now.fresh = 0;
  let slim = false, act = 0, done = 0, mx = 0, my = 0;
  const rot = (a, l) => {
    const r = a * Math.PI / 180;
    return [-Math.sin(r) * l, Math.cos(r) * l];
  };
  function pose(id, p, t, k) {
    const g = $(id), w = calm ? 0 : Math.sin(t / 900 + k * 2) * 2.4, v = calm ? 0 : Math.sin(t / 640 + k) * 3;
    g.setAttribute("transform", `translate(${p.x + mx * 14} ${p.y + w}) rotate(${w * 0.5}) scale(${p.s})`);
    for (const [a, f, sx, r] of [["al", "fl", -38, "rl"], ["ar", "fr", 38, "rr"]]) {
      const A = p[a] + v, F = p[f] - v;
      g.querySelector("." + a).setAttribute("transform", `translate(${sx} -116) rotate(${A})`);
      g.querySelector("." + f).setAttribute("transform", `translate(0 58) rotate(${F})`);
      const e = rot(A, 58), h = rot(A + F, 60), l = g.querySelector("." + r), x = sx + e[0] + h[0], y = -116 + e[1] + h[1];
      l.setAttribute("x1", x);
      l.setAttribute("y1", y);
      l.setAttribute("x2", x * 0.75);
      l.setAttribute("y2", 420);
    }
    g.querySelector(".pu").style.transform = `translateX(${(id === "imp" ? 1 : 3) * (p.look * 0.7 + mx * 1.5)}px)`;
  }
  function frame(time) {
    const t = Math.min(time, animateUntil);
    const e = calm || t >= animateUntil ? 1 : 0.075;
    for (const n in base) {
      const T = { ...base[n], ...S[act][n] || {} };
      if (done && act === S.length - 1) {
        if (n === "scroll") T.o = 0, T.y = 420;
        if (done === 1 && slim) {
          if (n === "tree") T.x = 775, T.s = 1.04;
          if (n === "imp") T.x = 500;
        }
      }
      for (const k in T) now[n][k] += (T[k] - now[n][k]) * e;
    }
    const showBranch = done === 1 && act === S.length - 1;
    now.fresh += ((showBranch ? 1 : 0) - now.fresh) * e;
    pose("imp", now.imp, t, 0);
    pose("king", now.king, t, 1);
    pose("birdman", now.birdman, t, 2);
    const put = (id, p, dx = 0, dy = 0) => {
      const g = $(id);
      g.setAttribute("transform", `translate(${p.x + dx} ${p.y + dy}) scale(${p.s})`);
      if ("o" in p) g.setAttribute("opacity", p.o.toFixed(3));
    };
    put("tree", now.tree, mx * 7);
    put("copy", now.copy, mx * 10);
    put("scroll", now.scroll, mx * 16, calm ? 0 : Math.sin(t / 900) * 3);
    put("bird", now.bird, mx * 20, calm ? 0 : Math.sin(t / 420) * 8);
    put("scale", now.scale, mx * 8);
    $("wing").setAttribute("transform", `translate(-4 -12) scale(1 ${calm ? 1 : 0.72 + Math.sin(t / 150) * 0.38}) translate(4 12)`);
    $("fresh").setAttribute("transform", `translate(0 -108) scale(${now.fresh.toFixed(3)})`);
    const b = -8 * now.scale.t + (calm ? 0 : Math.sin(t / 700) * 1.6), q = rot(b, 176);
    $("beam").setAttribute("transform", `translate(0 -300) rotate(${b})`);
    $("pa").setAttribute("transform", `translate(${-q[1]} ${-300 + q[0]})`);
    $("pb").setAttribute("transform", `translate(${q[1]} ${-300 - q[0]})`);
    $("far").setAttribute("transform", `translate(${mx * 4} 0)`);
    $("glow").setAttribute("gradientTransform", `translate(${((now.imp.x + 720) / 2 - 660) * 0.8 - mx * 60} ${-my * 26})`);
    if (!calm && inView && t < animateUntil) requestAnimationFrame(frame);
    else running = false;
  }
  let inView = true, running = false, animateUntil = 0;
  function redraw() {
    // Let the scene settle instead of animating indefinitely while someone reads.
    animateUntil = performance.now() + 3000;
    requestFrame();
  }
  function requestFrame() {
    if (inView && !running) {
      running = true;
      requestAnimationFrame(frame);
    }
  }
  new IntersectionObserver(([entry]) => {
    inView = entry.isIntersecting;
    redraw();
  }).observe(stage);
  const caps = [...document.querySelectorAll(".cap")], play = $("play");
  const names = ["Start", "A review comes in", "Working on a copy", "Trying an idea", "A second check", "You decide"];
  const touch = matchMedia("(pointer: coarse)");
  const zoomed = () => window.visualViewport?.scale > 1;
  const goTo = (i) => {
    if (touch.matches) {
      if (!zoomed()) play.scrollIntoView({ block: "start", behavior: "instant" });
      showScene(i);
      return;
    }
    const progress = i ? (i + 0.5) / caps.length : 0;
    scrollTo({ top: play.offsetTop + (play.offsetHeight - innerHeight) * progress, behavior: calm ? "instant" : "smooth" });
  };
  $("cues").innerHTML = names.map((n) => `<button tabindex="0" aria-label="${n}" title="${n}"></button>`).join("");
  const cues = [...$("cues").children];
  cues.forEach((b, i) => b.onclick = () => goTo(i));
  // A scroll can carry the focused cue completely off screen. Resume tabbing
  // at the visible section instead of returning to controls above it.
  function focusReadingPosition() {
    const sections = ["get", "reasons", "needs"].map($);
    const current = sections.find(section => section.getBoundingClientRect().top < innerHeight / 2);
    if (!current) return;
    current.tabIndex = -1;
    current.focus({ preventScroll: true });
  }
  play.addEventListener("keydown", event => {
    if (event.key === "Tab" && play.getBoundingClientRect().bottom <= 0) focusReadingPosition();
  });
  // Save the reader’s place before a rotation changes the caption layout.
  const blocks = [...document.querySelectorAll("#needs .t, #needs .item, #reasons h2, #grid article, #get h2, #get .own, #get .os a, #get .cli, #get footer")];
  let readingScene = -1, readingBlock = null;
  function setAct() {
    const staged = play.classList.contains("staged");
    if (touch.matches) {
      if (staged !== tall.matches || zoomed()) return;
      const middle = innerHeight / 2;
      readingScene = -1;
      readingBlock = null;
      if (play.getBoundingClientRect().bottom <= middle) {
        // Prefer a complete row near the top over a sliver of the previous one.
        const edge = innerHeight / 10;
        const block = blocks.find(node => {
          const top = node.getBoundingClientRect().top;
          return top >= edge && top <= middle;
        }) || blocks.find(node => node.getBoundingClientRect().bottom > edge);
        if (block) readingBlock = { block, top: block.getBoundingClientRect().top };
      } else if (!staged) {
        readingScene = caps.findIndex(caption => caption.getBoundingClientRect().bottom > middle);
      }
      return;
    }
    if (!staged) return;
    const progress = (scrollY - play.offsetTop) / (play.offsetHeight - innerHeight);
    showScene(Math.max(0, Math.min(caps.length - 1, Math.floor(progress * caps.length))));
  }
  function showScene(next) {
    if (next === act && cues[act].hasAttribute("aria-current")) return;
    // Scrolling can replace a caption while one of its links or buttons has focus.
    if (caps.some((caption, i) => i !== next && caption.contains(document.activeElement))) {
      cues[next].focus({ preventScroll: true });
    }
    act = next;
    updateTouchAction();
    caps.forEach((caption, i) => {
      caption.inert = i !== act;
      caption.classList.toggle("on", i === act);
    });
    cues.forEach((cue, i) => i === act ? cue.setAttribute("aria-current", "true") : cue.removeAttribute("aria-current"));
    redraw();
  }
  const tall = matchMedia("(min-height: 600px)");
  // On a touchscreen the scene is independent of scroll position, so native
  // momentum (including a flick back from below) cannot skip through the play.
  function updateTouchAction() {
    play.classList.toggle("swipe", touch.matches && tall.matches && !zoomed() && act < caps.length - 1);
  }
  window.visualViewport?.addEventListener("resize", updateTouchAction);
  const tapSlop = 10, swipeThreshold = 32;
  let gesture = null;
  play.addEventListener("touchstart", event => {
    gesture = null;
    if (!touch.matches || !tall.matches || event.touches.length !== 1 || zoomed()) return;
    const { clientX, clientY } = event.touches[0];
    gesture = { x: clientX, y: clientY, scene: act, captured: false, moved: false };
  }, { passive: true });
  play.addEventListener("touchmove", event => {
    if (!gesture || gesture.nativeExit) return;
    if (!event.cancelable || event.touches.length !== 1 || zoomed()) {
      gesture = null;
      return;
    }
    if (gesture.moved) {
      event.preventDefault();
      return;
    }
    const { clientX, clientY } = event.touches[0];
    const dy = gesture.y - clientY;
    const next = gesture.scene + Math.sign(dy);
    const across = Math.abs(clientX - gesture.x);
    // Keep taps native. Once dragging, contain diagonal movement until we
    // know which way the finger is travelling.
    if (Math.hypot(across, dy) < tapSlop) return;
    const vertical = Math.abs(dy) >= swipeThreshold && Math.abs(dy) > across;
    // Let even a slow exit scroll naturally from its first movement.
    // Track a small upward wobble in case the user reverses direction.
    if (!gesture.captured && gesture.scene === caps.length - 1 && dy > across) {
      if (dy >= swipeThreshold || scrollY > 1) gesture = null;
      else gesture.nativeExit = true;
      return;
    }
    if (!gesture.captured && vertical && next < 0 && scrollY <= 1) {
      gesture = null;
      return;
    }
    event.preventDefault();
    gesture.captured = true;
    if (!vertical) return;
    gesture.moved = true;
    if (next >= caps.length) {
      // A curved start already cancelled native scrolling for this touch.
      $("needs").scrollIntoView({ behavior: calm ? "instant" : "smooth" });
    } else {
      goTo(Math.max(0, next));
    }
  }, { passive: false });
  play.addEventListener("touchend", event => {
    const start = gesture;
    gesture = null;
    // Once a native pan starts, never move the page. Only a reversal that
    // finishes back at the top can change the last scene on release.
    if (!start?.nativeExit || event.touches.length || zoomed() || scrollY > 1 || act !== start.scene) return;
    const { clientX, clientY } = event.changedTouches[0];
    const down = clientY - start.y;
    if (down >= swipeThreshold && down > Math.abs(clientX - start.x)) showScene(act - 1);
  }, { passive: true });

  // When the stage would crowd out the text, read all captions in normal page flow.
  function layout() {
    gesture = null;
    const focusedCue = cues.indexOf(document.activeElement);
    const anchor = touch.matches && !zoomed() ? readingBlock : null;
    const leavingStage = touch.matches && !zoomed() && play.classList.contains("staged");
    play.classList.toggle("staged", tall.matches);
    updateTouchAction();
    if (!tall.matches) {
      caps.forEach(caption => { caption.inert = false; });
      cues.forEach(cue => cue.removeAttribute("aria-current"));
      if (focusedCue >= 0) {
        const caption = caps[touch.matches ? act : focusedCue];
        caption.tabIndex = -1;
        caption.focus({ preventScroll: true });
        if (!touch.matches) caption.scrollIntoView({ block: "center", behavior: "instant" });
      }
      if (leavingStage && !anchor) caps[act].scrollIntoView({ block: "center", behavior: "instant" });
    } else if (touch.matches) {
      if (readingScene >= 0) goTo(readingScene);
      else showScene(act);
    }
    if (anchor) {
      const top = Math.min(anchor.top, innerHeight / 2);
      scrollBy({ top: anchor.block.getBoundingClientRect().top - top, behavior: "instant" });
    }
    setAct();
    redraw();
  }
  const fit = () => {
    const b = stage.getBoundingClientRect();
    if (!b.width || !b.height) return;
    const q = b.width / b.height;
    slim = q < 1.2;
    stage.setAttribute("viewBox", slim ? `410 ${560 - 620 / q} 620 ${620 / q}` : "0 0 1440 560");
    stage.setAttribute("preserveAspectRatio", "xMidYMax " + (q > 2.6 ? "meet" : "slice"));
    redraw();
  };
  play.classList.add("ready");
  layout();
  fit();
  new ResizeObserver(fit).observe(stage);
  tall.addEventListener("change", layout);
  touch.addEventListener("change", layout);
  addEventListener("resize", setAct);
  addEventListener("scroll", setAct, { passive: true });
  motion.addEventListener("change", () => {
    calm = motion.matches;
    if (calm) mx = my = 0;
    redraw();
  });
  addEventListener("pointermove", (e) => {
    if (!calm && e.pointerType === "mouse") {
      mx = e.clientX / innerWidth * 2 - 1;
      my = e.clientY / innerHeight * 2 - 1;
      requestFrame();
    }
  }, { passive: true });
  const line = $("line"), first = line.textContent;
  line.setAttribute("aria-live", "polite");
  function decide(d) {
    if (done) {
      done = 0;
      line.textContent = first;
      $("ok").lastElementChild.textContent = "Apply the fix";
      $("no").hidden = $("ok").firstElementChild.hidden = false;
      if (tall.matches) {
        cues[0].focus({ preventScroll: true });
        goTo(0);
      } else {
        act = 0;
        caps[0].querySelector("a").focus();
      }
      redraw();
      return;
    }
    done = d;
    line.textContent = d === 1 ? "Applied. It will ask you again before it commits, and again before it pushes." : "Declined. Nothing in your project changed.";
    $("ok").lastElementChild.textContent = "Play it again";
    $("no").hidden = $("ok").firstElementChild.hidden = true;
    $("ok").focus({ preventScroll: true });
    redraw();
  }
  $("ok").onclick = () => decide(1);
  $("no").onclick = () => decide(2);
})();
