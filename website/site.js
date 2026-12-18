// Matchbox-style labels for the reasons, and the sample Needs you list.
(() => {
  const R = "#b5201a", Y = "#ffb938", G = "#7d1418", B = "#34120b", P = "#f08a3c", K = "#1d0a07", W = "#fff3d6";
  const burst = (cx, cy, r, n, c, o = 0) => Array.from({ length: n }, (_, i) => {
    const a = i / n * 2 * Math.PI + o, h = Math.PI / n / 2, q = (t) => `${(cx + r * Math.cos(t)).toFixed(1)} ${(cy + r * Math.sin(t)).toFixed(1)}`;
    return `<path d="M${cx} ${cy}L${q(a - h)}L${q(a + h)}Z" fill="${c}"/>`;
  }).join("");
  const imp = (x, y, s, c, eye = W, pu = R, flip = "", lid = 1) => `<g transform="translate(${x} ${y}) scale(${s}) ${flip}"><use href="#l-head" fill="${c}"/><g transform="translate(0 ${22.3 * (1 - lid)}) scale(1 ${lid})"><use href="#l-eye" fill="${eye}"/></g><circle cx="21.4" cy="22.2" r="2.9" fill="${pu}"/></g>`;
  const star = (x, y, r, c) => `<path fill="${c}" d="M${Array.from({ length: 10 }, (_, i) => {
    const a = i * Math.PI / 5 - Math.PI / 2, q = i % 2 ? r * 0.42 : r;
    return (x + q * Math.cos(a)).toFixed(1) + " " + (y + q * Math.sin(a)).toFixed(1);
  }).join("L")}Z"/>`;
  const key = (x, y, c, bits) => `<g transform="translate(${x} ${y})"><path fill="${K}" transform="translate(4 4)" d="M0-42a30 30 0 0 1 9 58v98H-9V16a30 30 0 0 1 9-58z"/><path fill="${c}" fill-rule="evenodd" d="M0-42a30 30 0 0 1 9 58v98H-9V16a30 30 0 0 1 9-58zm0 17a13 13 0 1 0 0 26 13 13 0 0 0 0-26z"/>${bits.map((b) => `<path fill="${c}" d="M9 ${b}h17v11H9z"/>`).join("")}</g>`;
  const mark = {
    codex: "assets/codex.svg",
    claude: "assets/claudecode.svg",
    copilot: "assets/copilot-black.svg",
    antigravity: "assets/antigravity.svg"
  };
  // Each label: title, colours for the frame, field and banner, then the picture in a 300 by 270 field.
  const L = [
    ["Night Watch", B, Y, R, () => burst(150, 150, 260, 20, "#ffd27a") + `<circle cx="150" cy="140" r="98" fill="${W}"/>` + imp(62, 48, 4.4, B) + `<g><path d="M232 92v26" stroke="${K}" stroke-width="5"/><path d="M214 118h36l8 70h-52z" fill="${R}"/><path d="M222 130h20l5 46h-30z" fill="${Y}"/><path d="M206 188h52v10h-52z" fill="${K}"/><path d="M218 92h28" stroke="${K}" stroke-width="5"/></g>`],
    ["Safe Copy", R, W, G, () => `<path d="M150 0h150v270H150z" fill="${Y}"/>` + imp(8, 62, 3.5, B, W, R) + imp(292, 62, 3.5, R, W, K, "scale(-1 1)") + `<path d="M150 14v242" stroke="${K}" stroke-width="5" stroke-dasharray="11 9"/><path d="M28 222h94M178 222h94" stroke="${K}" stroke-width="8" stroke-linecap="round"/><path d="M28 240h60M178 240h60" stroke="${K}" stroke-width="8" stroke-linecap="round"/>`],
    ["Fair Test", G, W, B, () => `<path d="M0 206h300v64H0z" fill="${P}"/><path d="M144 46h12v180h-12z" fill="${K}"/><path d="M96 226h108v14H96z" fill="${K}"/><g transform="rotate(9 150 66)"><path d="M40 60h220v11H40z" fill="${K}"/></g><circle cx="150" cy="60" r="15" fill="${Y}" stroke="${K}" stroke-width="5"/><path d="M46 52 18 136h62zM254 84l-30 80h62z" fill="none" stroke="${K}" stroke-width="3.500"/><path d="M8 136h82a41 34 0 0 1-82 0z" fill="${R}"/><path d="M212 164h86a43 34 0 0 1-86 0z" fill="${G}"/>` + star(255, 138, 24, Y) + `<circle cx="49" cy="120" r="15" fill="${B}"/>`],
    ["Second Opinion", Y, B, R, () => burst(150, 300, 400, 18, "#4d1d10") + imp(-6, 66, 3.7, P) + imp(158, 66, 3.7, Y) + imp(62, 92, 4.4, R, W, K)],
    ["Ship in a Bottle", R, G, Y, () => `<path d="M0 214h300v56H0z" fill="${Y}"/><path d="M26 82h168c26 0 34 22 54 22h36v52h-36c-20 0-28 22-54 22H26c-14 0-20-12-20-24v-48c0-14 6-24 20-24z" fill="#ffe9b8" stroke="${K}" stroke-width="5"/><path d="M276 98h22v64h-22z" fill="#b97a3c" stroke="${K}" stroke-width="4"/><path d="M12 150c20-9 32 9 52 0s32 9 52 0 32 9 52 0 24 5 34 1l-8 16c-6 6-12 8-20 8H28c-10 0-16-10-16-25z" fill="${B}"/><path d="M58 138h92l-14 18H72z" fill="${R}"/><path d="M100 94v44" stroke="${K}" stroke-width="4"/><path d="M104 92c22 10 26 26 24 40h-24zM96 98c-18 8-22 22-20 34h20z" fill="${W}"/><path d="M66 178l-12 38h152l-12-38" fill="none" stroke="${K}" stroke-width="6"/>` + star(48, 42, 17, Y) + star(252, 48, 13, P)],
    ["Three Keys", B, R, G, () => burst(150, 135, 260, 12, "#cc3a2c", 0.2) + key(64, 92, Y, [78, 96]) + key(150, 74, W, [88]) + key(236, 92, P, [70, 90]) + `<path d="M0 226h300v44H0z" fill="${K}"/><g font-family="Mukta" font-weight="700" font-size="22" fill="${W}" text-anchor="middle"><text x="64" y="256">Stage</text><text x="150" y="256">Commit</text><text x="236" y="256">Push</text></g>`],
    ["Your Own Agents", G, P, B, () => `<circle cx="150" cy="290" r="200" fill="${W}"/>` + [[-32, "codex", Y], [-11, "claude", W], [11, "copilot", Y], [32, "antigravity", W]].map(([a, m, c]) => `<g transform="rotate(${a} 150 290)"><path d="M141 120h18v170h-18z" fill="#e5b46c" stroke="${K}" stroke-width="3"/><circle cx="150" cy="92" r="35" fill="${c}" stroke="${K}" stroke-width="5"/>${`<image href="${mark[m]}" x="129" y="71" width="42" height="42" transform="rotate(${-a} 150 92)"/>`}</g>`).join("")],
    ["Tonight", Y, K, R, () => `<path d="M196 34a92 92 0 1 0 62 152A104 104 0 0 1 196 34z" fill="${Y}" transform="translate(-28 0)"/>` + imp(124, 88, 3.9, R, W, K, "", 0.45) + star(46, 46, 15, W) + star(262, 48, 20, P) + star(34, 212, 12, P) + star(112, 26, 9, Y) + `<path d="M0 238h300v32H0z" fill="${G}"/>`]
  ];
  document.querySelectorAll("#grid .lbl").forEach((el, i) => {
    const [t, fr, fi, bn, pic] = L[i];
    const tc = bn === Y ? K : W;
    el.insertAdjacentHTML("afterbegin", `<svg viewBox="0 0 360 440" aria-hidden="true" style="--c2:${fr === Y ? R : Y}">
   <rect width="360" height="440" fill="${W}"/><rect x="9" y="9" width="342" height="422" fill="${fr}"/>
   <clipPath id="c${i}"><rect x="30" y="30" width="300" height="270"/></clipPath><g clip-path="url(#c${i})"><g transform="translate(30 30)"><rect width="300" height="270" fill="${fi}"/>${pic()}</g></g>
   <rect class="off" x="30" y="30" width="300" height="270" fill="none" stroke="${K}" stroke-width="5"/>
   <path d="M18 312h324l-16 46 16 46H18l16-46z" fill="${K}" class="off" transform="translate(4 4)"/><path d="M18 312h324l-16 46 16 46H18l16-46z" fill="${bn}"/>
   <text x="180" y="${t.length > 12 ? 368 : t.length > 8 ? 371 : 375}" text-anchor="middle" font-family="Rozha One" font-size="${t.length > 12 ? 33 : t.length > 8 ? 41 : 52}" fill="${tc}">${t}</text>
   ${[[22, 22], [338, 22], [22, 418], [338, 418]].map(([x, y]) => `<use href="#l-ros" x="${x}" y="${y}" fill="${W}"/>`).join("")}
   </svg>`);
  });
})();

(() => {
  // The sample Needs you list
  const words = ["Nothing", "One thing", "Two things", "Three things", "Four things", "Five things"].map((w, i) => w + "<br>" + (i < 2 ? "needs" : "need") + " you.");
  let shown = 5;
  const items = [...document.querySelectorAll(".item")], num = document.getElementById("num"), count = document.getElementById("count"), hint = document.getElementById("hint"), reset = document.getElementById("reset");
  const needs = document.getElementById("needs");
  function open(it) {
    // Animate decisions, not the initial collapse above a Download fragment.
    if (needs.classList.contains("interactive")) needs.classList.add("animate");
    items.forEach((i) => {
      const o = i === it;
      i.classList.toggle("open", o);
      i.querySelector(".panel").inert = !o;
      i.querySelector(".row").setAttribute("aria-expanded", o);
    });
  }
  function tally(result) {
    const n = items.filter((i) => !i.classList.contains("done")).length;
    needs.dataset.left = n;
    count.textContent = n;
    if (shown !== n) {
      shown = n;
      num.innerHTML = words[n];
      num.classList.remove("swap");
      void num.offsetWidth;
      num.classList.add("swap");
    }
    hint.textContent = n === 5 ? "Sample list" : n ? "" : "All done";
    reset.hidden = n === 5;
    document.getElementById("sample-status").textContent = result + " " + n + " remaining.";
  }
  items.forEach((it, i) => {
    const panel = it.querySelector(".panel");
    panel.id = "sample-" + i;
    it.querySelector(".row").setAttribute("aria-controls", panel.id);
    it.querySelector(".row").onclick = () => {
      if (!it.classList.contains("done")) open(it.classList.contains("open") ? null : it);
    };
    it.querySelectorAll(".act").forEach((b) => b.onclick = () => {
      if (it.classList.contains("done")) return;
      it.classList.add("done");
      it.querySelector(".row").disabled = true;
      it.querySelector(".out").textContent = it.dataset[b.dataset.d];
      const next = items.find((i) => !i.classList.contains("done"));
      open(next || null);
      tally(it.querySelector(".what").textContent + ". " + it.dataset[b.dataset.d]);
      (next ? next.querySelector(".row") : reset).focus();
    });
  });
  reset.onclick = () => {
    items.forEach((i) => {
      i.classList.remove("done");
      i.querySelector(".row").disabled = false;
      i.querySelector(".out").textContent = "";
    });
    open(items[0]);
    tally("Sample list reset.");
    items[0].querySelector(".row").focus();
  };
  open(items[0]);
  for (const item of items) item.querySelector(".row").disabled = false;
  needs.classList.add("interactive");
})();
