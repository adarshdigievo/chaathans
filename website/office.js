// The toy office: start() draws the homepage, cinema() draws the audience on the story page.
// Both throw when the browser has no 3D support or can only draw it in software. The pages then use pictures.
window.Office =
  window.THREE &&
  (() => {
    const { RoundedBoxGeometry, RoomEnvironment, mergeGeometries } = THREE;

    const TAU = Math.PI * 2;
    const stationary = () => !document.documentElement.classList.contains("motion");
    let calm = stationary();
    addEventListener("motionchange", () => { calm = stationary(); });
    const COL = {
      teal: "#1f9384",
      clay: "#e0703f",
      coal: "#3d4363",
      plum: "#8d4f9b",
      cream: "#fff3e0",
      wood: "#e0a068",
      wood2: "#c98348",
      sun: "#ffc233",
      red: "#ee4e3a",
      sky: "#6bb8e8",
      pink: "#f79ab0",
      leaf: "#3fa36a",
      white: "#ffffff",
      steel: "#d8e0ea",
      dark: "#242a45",
    };
    const mats = {};
    const mat = (c, o = {}) =>
      (mats[c + JSON.stringify(o)] ??= new THREE.MeshPhysicalMaterial({
        color: c,
        roughness: 0.42,
        clearcoat: 0.5,
        clearcoatRoughness: 0.35,
        ...o,
      }));

    /* ---------- the character, from the logo's own outline ---------- */
    const S = 0.027,
      X = (x) => (x - 20) * S,
      Y = (y) => (20 - y) * S;
    const headShape = new THREE.Shape();
    headShape.moveTo(X(5), Y(4.5));
    headShape.lineTo(X(15), Y(10.8));
    headShape.quadraticCurveTo(X(20), Y(9.65), X(25), Y(10.8));
    headShape.lineTo(X(35), Y(4.5));
    headShape.lineTo(X(34), Y(18.1));
    headShape.bezierCurveTo(X(35), Y(20.5), X(35.2), Y(24.4), X(34.4), Y(27.9));
    headShape.bezierCurveTo(X(33.2), Y(33.2), X(27.5), Y(36), X(20), Y(36));
    headShape.bezierCurveTo(X(12.5), Y(36), X(6.8), Y(33.2), X(5.6), Y(27.9));
    headShape.bezierCurveTo(X(4.8), Y(24.4), X(5), Y(20.5), X(6), Y(18.1));
    const eyeShape = new THREE.Shape();
    eyeShape.moveTo(X(10.3), Y(22.3));
    eyeShape.bezierCurveTo(X(13.2), Y(18.2), X(16.5), Y(16.6), X(20.5), Y(16.6));
    eyeShape.bezierCurveTo(X(24.4), Y(16.6), X(27.9), Y(18.5), X(30.2), Y(22.1));
    eyeShape.bezierCurveTo(X(27.6), Y(26), X(24), Y(27.9), X(20.1), Y(27.9));
    eyeShape.bezierCurveTo(X(16.4), Y(27.9), X(13), Y(26.1), X(10.3), Y(22.3));
    const G = {
      head: new THREE.ExtrudeGeometry(headShape, {
        depth: 0.26,
        bevelEnabled: true,
        bevelThickness: 0.12,
        bevelSize: 0.075,
        bevelOffset: -0.06,
        bevelSegments: 6,
        curveSegments: 14,
      }).translate(0, 0, -0.13),
      eye: new THREE.ExtrudeGeometry(eyeShape, {
        depth: 0.02,
        bevelEnabled: true,
        bevelThickness: 0.025,
        bevelSize: 0.012,
        bevelSegments: 3,
        curveSegments: 14,
      }).translate(0, 0, 0.245),
      pupil: new THREE.SphereGeometry(0.095, 20, 16).scale(1, 1, 0.4),
      body: new THREE.CapsuleGeometry(0.235, 0.24, 6, 20).scale(1, 1, 0.86),
      leg: new THREE.CapsuleGeometry(0.07, 0.16, 4, 10),
      foot: new THREE.SphereGeometry(0.13, 16, 12).scale(1, 0.55, 1.35),
      arm: new THREE.CapsuleGeometry(0.062, 0.3, 4, 10).translate(0, -0.19, 0),
      hand: new THREE.SphereGeometry(0.09, 14, 12).translate(0, -0.4, 0),
      tail: new THREE.TubeGeometry(
        new THREE.CatmullRomCurve3(
          [
            [0, 0, 0],
            [0.12, -0.1, -0.2],
            [0.32, -0.02, -0.38],
            [0.38, 0.22, -0.42],
          ].map((p) => new THREE.Vector3(...p)),
        ),
        16,
        0.042,
        8,
      ),
      tip: new THREE.ConeGeometry(0.1, 0.17, 12).translate(0.385, 0.3, -0.42),
    };
    const mesh = (g, m, x = 0, y = 0, z = 0) => {
      const o = new THREE.Mesh(g, m);
      o.position.set(x, y, z);
      o.castShadow = o.receiveShadow = true;
      return o;
    };
    const HEADY = 1.2,
      imps = [];
    function imp(color, x, z, turn = 0, s = 1) {
      const g = new THREE.Group(),
        m = mat(color, { roughness: 0.3, clearcoat: 0.9, clearcoatRoughness: 0.2 });
      g.position.set(x, 0, z);
      g.rotation.y = turn;
      g.scale.setScalar(s);
      const head = new THREE.Group();
      head.position.y = HEADY;
      head.add(mesh(G.head, m), mesh(G.eye, mat("#ffffff", { roughness: 0.25 })));
      const pupil = mesh(G.pupil, mat("#141830", { roughness: 0.12, clearcoat: 1 }), 0, Y(22.3), 0.3);
      pupil.castShadow = false;
      head.add(pupil);
      const top = new THREE.Group();
      top.add(head, mesh(G.body, m, 0, 0.54, 0));
      const tail = mesh(G.tail, m, 0.1, 0.42, -0.12);
      top.add(tail, mesh(G.tip, m, 0.1, 0.42, -0.12));
      const arm = (sx) => {
        const a = new THREE.Group();
        a.position.set(sx * 0.21, 0.72, 0);
        a.add(mesh(G.arm, m), mesh(G.hand, m));
        a.rotation.z = sx * 0.45;
        top.add(a);
        return a;
      };
      const L = arm(-1),
        R = arm(1);
      g.add(
        top,
        mesh(G.leg, m, -0.11, 0.2, 0),
        mesh(G.leg, m, 0.11, 0.2, 0),
        mesh(G.foot, m, -0.12, 0.07, 0.05),
        mesh(G.foot, m, 0.12, 0.07, 0.05),
      );
      const o = { g, head, top, L, R, pupil, hop: 0, look: null };
      g.traverse((k) => (k.userData.imp = o));
      imps.push(o);
      return o;
    }
    const skin = mergeGeometries(
      [
        [G.head, 0, HEADY, 0],
        [G.body, 0, 0.54, 0],
        [G.tail, 0.1, 0.42, -0.12],
        [G.tip, 0.1, 0.42, -0.12],
        [G.leg, -0.11, 0.2, 0.06],
        [G.leg, 0.11, 0.2, -0.06],
        [G.foot, -0.12, 0.07, 0.12],
        [G.foot, 0.12, 0.07, -0.05],
      ]
        .map(([g, x, y, z]) => {
          const c = g.index ? g.toNonIndexed() : g.clone();
          return c.translate(x, y, z);
        })
        .concat(
          [-1, 1].map((s) => {
            const a = mergeGeometries([G.arm.toNonIndexed(), G.hand.toNonIndexed()]);
            return a.rotateZ(s * 2.6).translate(s * 0.2, 0.74, 0);
          }),
        ),
    );
    const eyes = mergeGeometries([G.eye.clone().translate(0, HEADY, 0)]),
      pups = G.pupil.clone().translate(0, HEADY + Y(22.3), 0.3);

    /* ---------- scene ---------- */
    function start(canvas, keys, hooks) {
      const R = new THREE.WebGLRenderer({
        canvas,
        antialias: true,
        alpha: true,
        powerPreference: "high-performance",
        failIfMajorPerformanceCaveat: true,
      });
      R.toneMapping = THREE.NeutralToneMapping;
      R.toneMappingExposure = 1.05;
      R.shadowMap.enabled = true;
      R.shadowMap.type = THREE.PCFSoftShadowMap;
      const scene = new THREE.Scene(),
        pm = new THREE.PMREMGenerator(R);
      scene.environment = pm.fromScene(new RoomEnvironment(), 0.04).texture;
      const cam = new THREE.PerspectiveCamera(24, 1, 2, 400);
      const sun = new THREE.DirectionalLight("#fff4e2", 2.5);
      sun.position.set(9, 17, 11);
      sun.castShadow = true;
      sun.shadow.mapSize.set(2048, 2048);
      Object.assign(sun.shadow.camera, { left: -14, right: 14, top: 13, bottom: -13, near: 2, far: 48 });
      sun.shadow.radius = 5;
      sun.shadow.bias = -0.0004;
      sun.shadow.normalBias = 0.03;
      const hemi = new THREE.HemisphereLight("#ffffff", "#ffd9b0", 0.55);
      scene.add(sun, hemi);
      const W = new THREE.Group();
      scene.add(W);
      const box = (w, h, d, c, x, y, z, r = 0.08, p = W, o) => {
        const b = mesh(
          new RoundedBoxGeometry(w, h, d, 4, Math.min(r, w / 2.01, h / 2.01, d / 2.01)),
          mat(c, o),
          x,
          y,
          z,
        );
        p.add(b);
        return b;
      };
      const cyl = (a, b, h, c, x, y, z, p = W, o, n = 36) => {
        const k = mesh(new THREE.CylinderGeometry(a, b, h, n), mat(c, o), x, y, z);
        p.add(k);
        return k;
      };
      const ball = (r, c, x, y, z, p = W, o) => {
        const k = mesh(new THREE.SphereGeometry(r, 24, 18), mat(c, o), x, y, z);
        p.add(k);
        return k;
      };

      // room
      const wallA = mat("#ffb99a"),
        wallB = mat("#ffd0b8");
      box(17.6, 0.7, 13, COL.cream, 0, -0.35, 0, 0.3);
      box(17.6, 0.3, 13, COL.wood, 0, -0.85, 0, 0.15);
      box(0.34, 4.3, 13, "#ffb99a", -8.63, 2.1, 0, 0.12);
      box(17.6, 4.3, 0.34, "#ffd0b8", 0, 2.1, -6.33, 0.12);
      box(0.12, 0.3, 12.4, COL.white, -8.4, 0.15, 0, 0.05);
      box(16.9, 0.3, 0.12, COL.white, 0, 0.15, -6.1, 0.05);
      const panes = [];
      const win = (x, z, side) => {
        const g = new THREE.Group();
        g.position.set(x, 2.55, z);
        if (side) g.rotation.y = Math.PI / 2;
        W.add(g);
        box(2.3, 1.8, 0.14, COL.white, 0, 0, 0, 0.08, g);
        const m = new THREE.MeshStandardMaterial({
          color: "#9ddcff",
          emissive: "#8fd4ff",
          emissiveIntensity: 0.55,
          roughness: 0.4,
        });
        const p = mesh(new THREE.BoxGeometry(2, 1.5, 0.06), m, 0, 0, 0.07);
        p.castShadow = false;
        g.add(p);
        panes.push(m);
        box(0.09, 1.5, 0.1, COL.white, 0, 0, 0.1, 0.02, g);
        box(2, 0.09, 0.1, COL.white, 0, 0, 0.1, 0.02, g);
        box(2.6, 0.14, 0.4, COL.white, 0, -0.95, 0.14, 0.05, g);
      };
      win(-8.43, 2.2, 1);
      win(-1.1, -6.13);
      win(6.4, -6.13);
      const rug = cyl(1.95, 1.95, 0.05, COL.pink, -4.8, 0.025, 2.2, W, { roughness: 0.95, clearcoat: 0 }, 64);
      cyl(1.55, 1.55, 0.06, "#fbb8c7", -4.8, 0.03, 2.2, W, { roughness: 0.95, clearcoat: 0 }, 64);
      const plant = (x, z, s = 1) => {
        const g = new THREE.Group();
        g.position.set(x, 0, z);
        g.scale.setScalar(s);
        W.add(g);
        cyl(0.36, 0.27, 0.55, COL.red, 0, 0.28, 0, g);
        for (let i = 0; i < 7; i++) {
          const l = mesh(
            new THREE.SphereGeometry(0.3, 16, 12).scale(0.36, 1.5, 0.13).translate(0, 0.42, 0),
            mat(COL.leaf),
            0,
            0.5,
            0,
          );
          l.rotation.set(Math.cos(i * 0.9) * 0.6, i * 0.9, Math.sin(i * 0.9) * 0.6);
          g.add(l);
        }
      };
      plant(-7.7, -5.5, 1.25);
      plant(7.9, -5.6, 1.1);
      plant(-7.8, 5.6, 1);
      plant(7.9, 5.7, 0.85);
      // clock
      const clock = new THREE.Group();
      clock.position.set(2.65, 3.2, -6.1);
      W.add(clock);
      const cf = cyl(0.52, 0.52, 0.1, COL.white, 0, 0, 0, clock);
      cf.rotation.x = Math.PI / 2;
      const cr = mesh(new THREE.TorusGeometry(0.52, 0.07, 12, 40), mat(COL.red), 0, 0, 0.03);
      clock.add(cr);
      const hh = new THREE.Group(),
        mh = new THREE.Group();
      hh.add(mesh(new THREE.BoxGeometry(0.06, 0.26, 0.03).translate(0, 0.12, 0), mat(COL.dark)));
      mh.add(mesh(new THREE.BoxGeometry(0.045, 0.4, 0.03).translate(0, 0.18, 0), mat(COL.dark)));
      hh.position.z = 0.08;
      mh.position.z = 0.1;
      clock.add(hh, mh);

      // 1 post: letters fall down a tube
      const P = new THREE.Group();
      P.position.set(-5.9, 0, -4.5);
      W.add(P);
      box(2.7, 0.16, 1.4, COL.wood, 0, 1.02, 0, 0.06, P);
      for (const [x, z] of [
        [-1.15, -0.5],
        [1.15, -0.5],
        [-1.15, 0.5],
        [1.15, 0.5],
      ])
        box(0.16, 0.95, 0.16, COL.wood2, x, 0.48, z, 0.04, P);
      const glass = new THREE.MeshPhysicalMaterial({
        color: "#cfeffa",
        transparent: true,
        opacity: 0.28,
        roughness: 0.05,
        clearcoat: 1,
        side: THREE.DoubleSide,
        depthWrite: false,
      });
      const tube = mesh(new THREE.CylinderGeometry(0.42, 0.42, 2.1, 36, 1, true), glass, -0.3, 3.25, 0);
      tube.castShadow = false;
      P.add(tube);
      for (const y of [2.2, 3.25, 4.3]) {
        const t = mesh(new THREE.TorusGeometry(0.43, 0.055, 10, 40), mat(COL.red), -0.3, y, 0);
        t.rotation.x = Math.PI / 2;
        P.add(t);
      }
      box(1.1, 0.1, 0.85, COL.sky, -0.3, 1.15, 0, 0.04, P);
      box(1.1, 0.24, 0.07, COL.sky, -0.3, 1.24, 0.42, 0.03, P);
      box(0.07, 0.24, 0.85, COL.sky, -0.83, 1.24, 0, 0.03, P);
      box(0.07, 0.24, 0.85, COL.sky, 0.23, 1.24, 0, 0.03, P);
      const letter = (c) => {
        const g = new THREE.Group();
        box(0.52, 0.36, 0.05, COL.white, 0, 0, 0, 0.02, g, { roughness: 0.8, clearcoat: 0 });
        const f = mesh(
          new THREE.ConeGeometry(0.2, 0.05, 3)
            .rotateX(Math.PI / 2)
            .rotateZ(Math.PI)
            .scale(1.3, 0.75, 1),
          mat("#e6ebf2"),
          0,
          0.07,
          0.03,
        );
        g.add(f);
        const s = ball(0.055, c, 0, -0.02, 0.05, g);
        s.scale.z = 0.5;
        P.add(g);
        return g;
      };
      const letters = [COL.red, COL.sun, COL.sky, COL.leaf].map(letter);
      for (let i = 0; i < 4; i++) {
        const l = letter([COL.sky, COL.red, COL.leaf, COL.sun][i]);
        l.position.set(-0.3 + (i % 2) * 0.1 - 0.05, 1.22 + i * 0.055, 0);
        l.rotation.set(-Math.PI / 2, 0, i * 0.3 - 0.4);
      }
      const postImp = imp(COL.teal, -3.95, -3.7, -0.15);
      postImp.L.rotation.z = -2.5;
      postImp.R.rotation.z = 2.3;

      // 2 bench: your project roped off, a copy being worked on
      const crate = (c, x, z, y) => {
        const g = new THREE.Group();
        g.position.set(x, y, z);
        W.add(g);
        box(1.12, 1.0, 1.12, c, 0, 0.5, 0, 0.09, g);
        box(1.16, 0.2, 0.26, COL.white, 0, 0.94, 0, 0.04, g);
        box(0.26, 0.6, 0.03, COL.white, 0, 0.72, 0.565, 0.01, g);
        box(0.5, 0.3, 0.03, COL.white, 0.18, 0.24, 0.565, 0.01, g);
        return g;
      };
      cyl(0.95, 1.02, 0.26, COL.white, -1.9, 0.13, -4.7);
      crate(COL.sky, -1.9, -4.7, 0.26);
      for (const [x, z] of [
        [-2.95, -3.65],
        [-0.85, -3.65],
      ]) {
        cyl(0.19, 0.22, 0.08, COL.sun, x, 0.04, z);
        cyl(0.045, 0.045, 0.86, COL.sun, x, 0.45, z);
        ball(0.09, COL.sun, x, 0.92, z);
      }
      const rope = new THREE.CatmullRomCurve3(
        [
          [-2.95, 0.8, -3.65],
          [-2.4, 0.6, -3.6],
          [-1.9, 0.54, -3.58],
          [-1.4, 0.6, -3.6],
          [-0.85, 0.8, -3.65],
        ].map((p) => new THREE.Vector3(...p)),
      );
      W.add(mesh(new THREE.TubeGeometry(rope, 30, 0.05, 10), mat(COL.red, { roughness: 0.8 })));
      box(2.7, 0.5, 1.5, COL.wood, 0.6, 0.25, -4.6, 0.08);
      const copy = crate(COL.sky, 1.2, -4.6, 0.5);
      const smith = imp(COL.teal, -0.22, -4.3, 1.12);
      smith.g.position.y = 0.5;
      const ham = new THREE.Group();
      ham.position.y = -0.4;
      ham.rotation.x = Math.PI / 2;
      cylTo(ham);
      function cylTo(g) {
        cyl(0.04, 0.04, 0.8, COL.wood2, 0, 0.3, 0, g, {}, 12);
        const h = cyl(0.14, 0.14, 0.4, COL.steel, 0, 0.7, 0, g, { metalness: 0.4 }, 20);
        h.rotation.x = Math.PI / 2;
      }
      smith.R.add(ham);
      const sparks = new THREE.InstancedMesh(
        new THREE.OctahedronGeometry(0.07),
        new THREE.MeshBasicMaterial({ color: COL.sun }),
        10,
      );
      sparks.frustumCulled = false;
      W.add(sparks);

      // 3 race
      const T = new THREE.Group();
      T.position.set(5, 0, -3.6);
      W.add(T);
      box(6, 0.16, 2.5, "#4b5174", 0, 0.08, 0, 0.08, T);
      box(6.1, 0.2, 0.12, COL.white, 0, 0.12, -1.25, 0.04, T);
      box(6.1, 0.2, 0.12, COL.white, 0, 0.12, 1.25, 0.04, T);
      for (let i = 0; i < 11; i++) box(0.3, 0.02, 0.06, COL.white, -2.6 + i * 0.5, 0.17, 0, 0.005, T);
      for (let i = 0; i < 2; i++)
        for (let j = 0; j < 9; j++)
          box(0.2, 0.02, 0.26, (i + j) % 2 ? COL.white : COL.dark, 2.15 + i * 0.2, 0.17, -1.05 + j * 0.262, 0.003, T);
      const arch = new THREE.Group();
      arch.position.set(2.25, 0, 0);
      T.add(arch);
      cyl(0.07, 0.07, 1.8, COL.red, 0, 0.9, -1.38, arch);
      cyl(0.07, 0.07, 1.8, COL.red, 0, 0.9, 1.38, arch);
      box(0.16, 0.42, 2.95, COL.red, 0, 1.86, 0, 0.06, arch);
      const car = (c, z, sleek) => {
        const g = new THREE.Group();
        g.position.set(-2.4, 0.16, z);
        T.add(g);
        if (sleek) {
          box(1.05, 0.24, 0.56, c, 0, 0.24, 0, 0.12, g);
          box(0.3, 0.2, 0.5, COL.dark, 0.05, 0.42, 0, 0.09, g);
          box(0.09, 0.26, 0.66, COL.sun, -0.5, 0.46, 0, 0.03, g);
        } else {
          box(1.05, 0.48, 0.62, c, 0, 0.36, 0, 0.06, g);
          box(0.6, 0.36, 0.56, "#c4cad8", -0.12, 0.74, 0, 0.06, g);
        }
        const w = [];
        for (const [x, q] of [
          [-0.32, -0.3],
          [0.32, -0.3],
          [-0.32, 0.3],
          [0.32, 0.3],
        ]) {
          const k = cyl(0.15, 0.15, 0.13, COL.dark, x, 0.15, q, g, {}, 20);
          k.rotation.x = Math.PI / 2;
          w.push(k);
        }
        return g;
      };
      const oldCar = car("#98a0b5", -0.6),
        newCar = car(COL.teal, 0.6, 1);
      const marshal = imp(COL.sun, 2.45, -1.75, 0.9, 0.92);
      marshal.g.position.set(3.1, 0, -5.4);
      marshal.g.rotation.y = 0.55;
      const watch = cyl(0.17, 0.17, 0.07, COL.white, 0, -0.5, 0.05, marshal.R);
      watch.rotation.x = Math.PI / 2;
      const lampG = new THREE.Group();
      lampG.position.set(5, 0, -5.65);
      W.add(lampG);
      cyl(0.32, 0.36, 0.09, COL.dark, 0, 0.05, 0, lampG);
      cyl(0.045, 0.045, 3.2, COL.dark, 0, 1.6, 0, lampG);
      const shade = mesh(
        new THREE.ConeGeometry(0.62, 0.6, 36, 1, true),
        new THREE.MeshPhysicalMaterial({
          color: COL.sun,
          side: THREE.DoubleSide,
          emissive: "#ffb224",
          emissiveIntensity: 0,
        }),
        0,
        3.3,
        0.3,
      );
      lampG.add(shade);
      const lamp = new THREE.PointLight("#ffc97a", 0, 17, 1.4);
      lamp.position.set(5, 3.3, -4.1);
      scene.add(lamp);
      const lamp2 = new THREE.PointLight("#8fb4ff", 0, 22, 1.3);
      lamp2.position.set(-5, 4, 3);
      scene.add(lamp2);

      // 4 second opinion
      cyl(0.95, 0.95, 0.13, COL.white, -4.8, 0.92, 2.2, W, {}, 56);
      cyl(0.13, 0.17, 0.86, COL.steel, -4.8, 0.43, 2.2);
      cyl(0.52, 0.56, 0.08, COL.steel, -4.8, 0.05, 2.2);
      const page = new THREE.Group();
      page.position.set(-4.8, 1.0, 2.25);
      page.rotation.x = -0.12;
      W.add(page);
      box(0.86, 0.03, 1.08, "#fffdf6", 0, 0, 0, 0.01, page, { roughness: 0.9, clearcoat: 0 });
      for (let i = 0; i < 7; i++)
        box(
          [0.6, 0.44, 0.56, 0.3, 0.52, 0.6, 0.36][i],
          0.012,
          0.055,
          i === 2 || i === 3 ? COL.leaf : "#b8c0d0",
          -0.32 + [0.6, 0.44, 0.56, 0.3, 0.52, 0.6, 0.36][i] / 2,
          0.02,
          -0.4 + i * 0.13,
          0.005,
          page,
        );
      const judge = imp(COL.clay, -6.15, 2.2, 1.05),
        maker = imp(COL.coal, -3.45, 2.2, -1.05);
      const lens = new THREE.Group();
      lens.position.set(0, -0.46, 0);
      lens.rotation.x = 1.2;
      const ring = mesh(new THREE.TorusGeometry(0.2, 0.04, 12, 32), mat(COL.sun), 0, 0.42, 0);
      lens.add(ring);
      const lg = mesh(new THREE.CircleGeometry(0.19, 28), glass, 0, 0.42, 0);
      lg.castShadow = false;
      lens.add(lg);
      cyl(0.035, 0.035, 0.26, COL.dark, 0, 0.1, 0, lens, {}, 12);
      judge.R.add(lens);

      // 5 glass box
      const J = new THREE.Group();
      J.position.set(0.5, 0, 1.7);
      W.add(J);
      const cube = new THREE.Group();
      J.add(cube);
      cyl(1.55, 1.62, 0.12, COL.sun, 0, 0.06, 0, J, {}, 56);
      box(2.1, 0.14, 2.1, COL.white, 0, 0.2, 0, 0.05, cube);
      box(2.1, 0.14, 2.1, COL.white, 0, 2.42, 0, 0.05, cube);
      for (const [x, z] of [
        [-0.98, -0.98],
        [0.98, -0.98],
        [-0.98, 0.98],
        [0.98, 0.98],
      ])
        box(0.09, 2.15, 0.09, COL.white, x, 1.3, z, 0.03, cube);
      const gl = mesh(new THREE.BoxGeometry(1.98, 2.1, 1.98), glass, 0, 1.3, 0);
      gl.castShadow = false;
      gl.renderOrder = 2;
      cube.add(gl);
      const guest = imp(COL.plum, 0, 0, 0.5, 0.92);
      guest.g.position.y = 0.27;
      cube.add(guest.g);
      const bin = new THREE.Group();
      bin.position.set(2.75, 0, 0.7);
      W.add(bin);
      cyl(0.44, 0.35, 0.85, COL.steel, 0, 0.43, 0, bin, { metalness: 0.2 });
      const rim = mesh(new THREE.TorusGeometry(0.44, 0.05, 10, 36), mat(COL.white), 0, 0.86, 0);
      rim.rotation.x = Math.PI / 2;
      bin.add(rim);

      // 6 your desk
      const D = new THREE.Group();
      D.position.set(5.9, 0, 3.2);
      W.add(D);
      box(3, 1.06, 1, COL.sun, 0, 0.53, 0, 0.12, D);
      box(3.2, 0.14, 1.2, COL.white, 0, 1.12, 0, 0.05, D);
      box(2.2, 0.36, 0.04, COL.white, 0, 0.58, 0.51, 0.02, D);
      for (let i = 0; i < 3; i++) {
        const p = box(
          0.62,
          0.3,
          0.5,
          [COL.sky, COL.pink, COL.leaf][i],
          -1.0 + (i === 2 ? 0.1 : 0),
          1.34 + i * 0.3,
          -0.02,
          0.05,
          D,
        );
        p.rotation.y = i * 0.25 - 0.2;
        const r = box(0.64, 0.31, 0.1, COL.white, p.position.x, p.position.y, -0.02, 0.02, D);
        r.rotation.y = p.rotation.y;
      }
      cyl(0.42, 0.46, 0.13, COL.dark, 0.85, 1.25, 0.05, D, {}, 44);
      const btn = mesh(
        new THREE.SphereGeometry(0.34, 32, 16, 0, TAU, 0, Math.PI / 2).scale(1, 0.72, 1),
        new THREE.MeshPhysicalMaterial({
          color: COL.red,
          roughness: 0.2,
          clearcoat: 1,
          emissive: COL.red,
          emissiveIntensity: 0.15,
        }),
        0.85,
        1.3,
        0.05,
      );
      D.add(btn);
      btn.userData.press = true;
      const clerk = imp(COL.teal, 5.75, 2.3, 0.1);
      clerk.g.position.y = 0.35;
      box(0.9, 0.35, 0.7, COL.wood, 5.75, 0.17, 2.25, 0.05);
      const conf = new THREE.InstancedMesh(
        new THREE.BoxGeometry(0.13, 0.02, 0.09),
        new THREE.MeshStandardMaterial({ roughness: 0.6 }),
        110,
      );
      conf.frustumCulled = false;
      const CP = [];
      for (let i = 0; i < 110; i++) {
        conf.setColorAt(i, new THREE.Color([COL.red, COL.sun, COL.teal, COL.sky, COL.pink][i % 5]));
        CP.push({ p: new THREE.Vector3(0, -9, 0), v: new THREE.Vector3(), r: Math.random() * 9 });
      }
      W.add(conf);

      for (const o of imps) if (!o.g.parent) W.add(o.g);

      // your role: four shelves for four kinds of work
      const SH = new THREE.Group();
      SH.position.set(-8.05, 1.9, -1.75);
      SH.rotation.y = Math.PI / 2;
      W.add(SH);
      box(3.3, 2.5, 0.16, COL.wood2, 0, 0, -0.2, 0.05, SH);
      for (const y of [-1.24, 0, 1.24]) box(3.44, 0.14, 0.72, COL.wood, 0, y, 0.1, 0.04, SH);
      for (const x of [-1.66, 0, 1.66]) box(0.14, 2.5, 0.72, COL.wood, x, 0, 0.1, 0.04, SH);
      const slots = [
        [-0.83, 0.62, COL.leaf],
        [0.83, 0.62, COL.sky],
        [-0.83, -0.62, COL.red],
        [0.83, -0.62, COL.sun],
      ].map(([x, y, c]) => {
        const g = new THREE.Group();
        g.position.set(x, y - 0.52, 0.12);
        SH.add(g);
        for (let i = 0; i < 4; i++) {
          const l = box(0.62, 0.8, 0.09, COL.white, -0.36 + i * 0.24, 0.42, 0, 0.03, g, {
            roughness: 0.8,
            clearcoat: 0,
          });
          l.rotation.y = 0.95;
          l.rotation.z = (i - 1.5) * 0.05;
          const k = box(0.63, 0.24, 0.1, c, -0.36 + i * 0.24, 0.62, 0, 0.03, g);
          k.rotation.copy(l.rotation);
        }
        g.userData.on = 1;
        return g;
      });
      // initiative: a lever with three positions
      const LVR = new THREE.Group();
      LVR.position.set(-1.75, 0, 3.75);
      W.add(LVR);
      box(2.3, 1.02, 1, COL.dark, 0, 0.51, 0, 0.14, LVR);
      box(2.42, 0.12, 1.12, COL.white, 0, 1.06, 0, 0.05, LVR);
      const cv = document.createElement("canvas");
      cv.width = 768;
      cv.height = 230;
      const cx = cv.getContext("2d"),
        plate = new THREE.CanvasTexture(cv);
      plate.colorSpace = THREE.SRGBColorSpace;
      plate.anisotropy = 8;
      let lev = 1;
      const sign = () => {
        cx.fillStyle = "#242a45";
        cx.fillRect(0, 0, 768, 230);
        ["Off", "Medium", "High"].forEach((n, i) => {
          const on = i === lev,
            x = 128 + i * 256;
          cx.fillStyle = on ? ["#c9d2e2", "#4fd1a5", "#ffc233"][i] : "#3b4367";
          cx.beginPath();
          cx.arc(x, 64, 30, 0, 7);
          cx.fill();
          cx.fillStyle = on ? "#fff" : "#98a2c4";
          cx.font = '800 62px "Baloo Chettan 2",sans-serif';
          cx.textAlign = "center";
          cx.fillText(n, x, 178);
        });
        plate.needsUpdate = true;
      };
      sign();
      document.fonts?.ready.then(sign);
      const pl = mesh(
        new THREE.PlaneGeometry(2.16, 0.647),
        new THREE.MeshBasicMaterial({ map: plate }),
        0,
        0.53,
        0.506,
      );
      pl.castShadow = pl.receiveShadow = false;
      LVR.add(pl);
      const arm = new THREE.Group();
      arm.position.set(0, 1.1, 0);
      LVR.add(arm);
      cyl(0.05, 0.06, 0.92, COL.steel, 0, 0.46, 0, arm, { metalness: 0.4 }, 16);
      ball(0.17, COL.red, 0, 0.98, 0, arm);
      cyl(0.3, 0.34, 0.12, COL.steel, 0, 1.14, 0, LVR);
      const pilot = imp(COL.plum, -3.35, 3.9, 0.5);
      W.add(pilot.g);
      // party hats, for when you ask
      const hatG = new THREE.ConeGeometry(0.2, 0.46, 20).translate(0, 0.62, 0),
        hats = [];
      imps.forEach((o, i) => {
        const h = new THREE.Group();
        h.add(
          mesh(hatG, mat([COL.red, COL.sun, COL.sky, COL.pink][i % 4])),
          mesh(new THREE.SphereGeometry(0.07, 12, 10).translate(0, 0.87, 0), mat(COL.white)),
        );
        h.scale.setScalar(0);
        o.head.add(h);
        hats.push(h);
      });
      let pace = 1,
        want = 1,
        hatK = 0,
        skin2 = {};
      const cA = new THREE.Color("#ffb99a"),
        cB = new THREE.Color("#ffd0b8"),
        bA = new THREE.Color("#5b9be0"),
        bB = new THREE.Color("#8cc1f2");

      // the crowd
      const MAX = 70,
        crowdC = [COL.teal, COL.clay, COL.coal, COL.plum, COL.sun, COL.red, COL.sky];
      const cm = (o) => {
        o.castShadow = true;
        o.frustumCulled = false;
        o.count = 0;
        W.add(o);
        return o;
      };
      const cs = cm(new THREE.InstancedMesh(skin, mat("#ffffff", { roughness: 0.3, clearcoat: 0.9 }), MAX)),
        ce = cm(new THREE.InstancedMesh(eyes, mat("#ffffff", { roughness: 0.25 }), MAX)),
        cp = cm(new THREE.InstancedMesh(pups, mat("#141830", { roughness: 0.12, clearcoat: 1 }), MAX)),
        cb = cm(new THREE.InstancedMesh(new RoundedBoxGeometry(0.52, 0.3, 0.42, 3, 0.05), mat("#ffffff"), MAX)),
        ch = cm(new THREE.InstancedMesh(hatG.clone().translate(0, HEADY, 0), mat("#ffffff"), MAX));
      const path = new THREE.CatmullRomCurve3(
        [
          [-7.2, -1.6],
          [-3, -1.9],
          [1, -1.7],
          [4.5, -1.3],
          [7.5, -1],
          [7.3, 0.7],
          [4.4, 1],
          [3.5, 2.6],
          [3.4, 4.7],
          [0, 5.2],
          [-4, 5.3],
          [-7.3, 5.1],
          [-7.7, 2],
        ].map(([x, z]) => new THREE.Vector3(x, 0, z)),
        true,
        "catmullrom",
        0.5,
      );
      const PL = path.getLength();
      const crowd = [];
      const join = (drop) => {
        if (crowd.length >= MAX) return false;
        const i = crowd.length;
        crowd.push({
          u: (i * 0.618 + 0.05) % 1,
          off: (((i * 7) % 5) - 2) * 0.17,
          v: 0.75 + ((i * 13) % 7) * 0.07,
          y: drop ? 9 : 0,
          vy: 0,
          s: 0.8 + ((i * 5) % 4) * 0.05,
          ph: i * 1.7,
        });
        cs.setColorAt(i, new THREE.Color(crowdC[(i * 3) % 7]));
        ch.setColorAt(i, new THREE.Color([COL.red, COL.sun, COL.sky, COL.pink][i % 4]));
        ch.instanceColor.needsUpdate = true;
        cb.setColorAt(i, new THREE.Color([COL.wood, COL.sky, COL.pink, COL.white, COL.leaf][(i * 2) % 5]));
        cs.instanceColor.needsUpdate = cb.instanceColor.needsUpdate = true;
        return true;
      };
      for (let i = 0; i < 6; i++) join();

      /* ---------- motion ---------- */
      const ground = mesh(new THREE.PlaneGeometry(80, 80), new THREE.ShadowMaterial({ opacity: 0.16 }), 0, -1.01, 0);
      ground.rotation.x = -Math.PI / 2;
      ground.castShadow = false;
      scene.add(ground);
      const cur = {
          t: new THREE.Vector3(...keys[0].t),
          d: keys[0].d * 1.25,
          az: keys[0].az - 14,
          el: keys[0].el + 8,
          sx: 0,
          sy: 0,
          n: 0,
        },
        bg = new THREE.Color(keys[0].bg),
        nightBg = new THREE.Color("#1d2548"),
        tmpC = new THREE.Color();
      let w = 0,
        h = 0,
        night = 0,
        forced = 0,
        phone = false,
        px = 0,
        py = 0,
        sharp = 2,
        quiet = 0;
      const wake = () => {
        quiet = 0;
      };
      // The canvas keeps its size while a phone hides or shows its address bar, so compare before resizing.
      const size = () => {
        const a = canvas.clientWidth,
          b = canvas.clientHeight;
        wake();
        phone = hooks.phone();
        if (!a || !b || (a === w && b === h)) return;
        w = a;
        h = b;
        R.setPixelRatio(Math.min(devicePixelRatio, sharp, phone ? 1.75 : 2));
        R.setSize(w, h, false);
        cam.aspect = w / h;
      };
      size();
      addEventListener("resize", size);
      addEventListener("scroll", wake, { passive: true });
      addEventListener("motionchange", wake);
      addEventListener(
        "pointermove",
        (e) => {
          px = (e.clientX / w) * 2 - 1;
          py = 1 - (e.clientY / h) * 2;
        },
        { passive: true },
      );
      const q = new THREE.Quaternion(),
        e3 = new THREE.Euler(),
        v3 = new THREE.Vector3(),
        m4 = new THREE.Matrix4(),
        sc = new THREE.Vector3(),
        tan = new THREE.Vector3(),
        v2 = new THREE.Vector3();
      const ease = (x) => x * x * (3 - 2 * x),
        mix = (a, b, f) => a + (b - a) * f;
      let clk = 20,
        raceT = 0,
        boom = 0,
        press = 0,
        last = performance.now(),
        first = true;
      const ray = new THREE.Raycaster();
      canvas.addEventListener("click", (e) => {
        ray.setFromCamera(v2.set((e.clientX / w) * 2 - 1, 1 - (e.clientY / h) * 2, 0), cam);
        wake();
        const hit = ray
          .intersectObjects(W.children, true)
          .find((k) => k.object.userData.imp || k.object.userData.press);
        if (!hit) return;
        if (hit.object.userData.press) hooks.press?.();
        else hit.object.userData.imp.hop = 1;
      });
      const api = {
        wake,
        night: (v) => {
          forced = v;
          wake();
        },
        role: (n) => {
          wake();
          slots.forEach((s, i) => (s.userData.on = i < n ? 1 : 0));
        },
        level(v) {
          wake();
          want = v;
          lev = v;
          sign();
          pilot.hop = v ? 1 : 0;
        },
        paint(l) {
          wake();
          skin2 = { ...l };
        },
        join: () => {
          wake();
          return join(true);
        },
        count: () => crowd.length,
        cheer() {
          wake();
          press = 1;
          clerk.hop = 1;
          for (const c of CP) {
            c.p.set(5.9 + (Math.random() - 0.5), 1.9, 3.2);
            c.v.set((Math.random() - 0.5) * 7, 5 + Math.random() * 6, (Math.random() - 0.5) * 7);
          }
        },
        toss() {
          wake();
          if (!boom) boom = 0.001;
        },
        project(x, y, z) {
          v3.set(x, y, z).project(cam);
          return [((v3.x + 1) / 2) * w, ((1 - v3.y) / 2) * h];
        },
      };
      const far = (K) => K.d * (phone ? (K.fit ?? 1.2) : 1);
      let slow = 0,
        fast = 0;
      function frame(now) {
        if (canvas.hidden) return;
        if (!hooks.stop) requestAnimationFrame(frame);
        // With reduced motion, draw only after something changed.
        if (calm && quiet++ > 4) {
          last = now;
          return;
        }
        const gap = now - last;
        let dt = Math.max(0, Math.min(0.05, gap / 1000));
        last = now;
        // Draw fewer pixels on a device that cannot keep up.
        if (gap < 250 && sharp > 1) {
          gap > 26 ? slow++ : fast++;
          if (slow + fast >= 90) {
            if (slow > 45) {
              sharp = Math.max(1, Math.min(sharp, R.getPixelRatio()) - 0.35);
              R.setPixelRatio(sharp);
              R.setSize(w, h, false);
            }
            slow = fast = 0;
          }
        }
        const near = Math.abs(hooks.at() - hooks.levelAt) < 0.55,
          L0 = near ? [0, 1, 2.1][want] : 1;
        pace += (L0 - pace) * (calm ? 1 : 1 - Math.exp(-dt * 4));
        clk += dt * pace;
        const t = calm ? 0 : clk,
          rdt = dt;
        dt *= pace;
        // camera follows the page
        const f = hooks.at(),
          i = Math.min(keys.length - 1, Math.floor(f)),
          j = Math.min(keys.length - 1, i + 1),
          u = ease(Math.max(0, Math.min(1, (f - i - 0.18) / 0.64))),
          A = keys[i],
          B = keys[j];
        const k = first || calm ? 1 : 1 - Math.exp(-rdt * 5.5);
        const fit = phone ? Math.max(1, (1.02 / (w / h)) * 0.62) : Math.max(1, 1.62 / (w / h));
        cur.t.lerp(v3.set(mix(A.t[0], B.t[0], u), mix(A.t[1], B.t[1], u), mix(A.t[2], B.t[2], u)), k);
        cur.d += (mix(far(A), far(B), u) * fit - cur.d) * k;
        cur.az += (mix(A.az, B.az, u) - cur.az) * k;
        cur.el += (mix(A.el, B.el, u) - cur.el) * k;
        cur.sx += ((phone ? 0 : mix(A.sx ?? 0.2, B.sx ?? 0.2, u)) - cur.sx) * k;
        cur.sy += ((phone ? mix(A.my ?? 0.23, B.my ?? 0.23, u) : mix(A.sy ?? 0, B.sy ?? 0, u)) - cur.sy) * k;
        night +=
          (Math.max(mix(A.n || 0, B.n || 0, u), forced, skin2.dark ? 1 : 0, near && want === 0 ? 0.55 : 0) - night) *
          (first || calm ? 1 : 1 - Math.exp(-rdt * 3));
        first = false;
        const az = ((cur.az + (phone || calm ? 0 : px * 2.2)) * Math.PI) / 180,
          el = ((cur.el - (phone || calm ? 0 : py * 1.3)) * Math.PI) / 180;
        cam.position.set(
          cur.t.x + cur.d * Math.sin(az) * Math.cos(el),
          cur.t.y + cur.d * Math.sin(el),
          cur.t.z + cur.d * Math.cos(az) * Math.cos(el),
        );
        cam.lookAt(cur.t);
        cam.setViewOffset(w, h, -cur.sx * w, cur.sy * h, w, h);
        bg.set(A.bg).lerp(tmpC.set(B.bg), u).lerp(nightBg, night);
        document.body.style.backgroundColor = "#" + bg.getHexString();
        document.body.classList.toggle("night", night > 0.5);
        sun.intensity = mix(2.5, 0.16, night);
        hemi.intensity = mix(0.55, 0.1, night);
        scene.environmentIntensity = mix(0.62, 0.13, night);
        lamp.intensity = night * 85;
        lamp2.intensity = night * 26;
        shade.material.emissiveIntensity = night * 1.7;
        for (const p of panes) {
          p.emissiveIntensity = mix(0.55, 0.12, night);
          p.color.set("#9ddcff").lerp(tmpC.set("#24336e"), night);
        }
        ground.material.opacity = mix(0.16, 0.34, night);
        mh.rotation.z = -t * 0.6;
        hh.rotation.z = -t * 0.05 - 2;
        // what you asked for, the shelf and the lever
        const e6 = calm ? 1 : 1 - Math.exp(-rdt * 6);
        wallA.color.lerp(skin2.blue ? bA : cA, e6);
        wallB.color.lerp(skin2.blue ? bB : cB, e6);
        hatK += ((skin2.hats ? 1 : 0) - hatK) * e6;
        hats.forEach((h) => h.scale.setScalar(Math.max(0.001, hatK)));
        slots.forEach((s, i) => {
          const v = s.userData;
          v.k = (v.k ?? 1) + (v.on - (v.k ?? 1)) * e6;
          s.scale.setScalar(Math.max(0.001, v.k));
        });
        arm.rotation.z += ((1 - lev) * 0.72 - arm.rotation.z) * e6;
        pilot.R.rotation.set(-0.6, 0, 1.35 + (1 - lev) * -0.25);
        pilot.L.rotation.z = -0.5 - (pace > 1.4 ? 1.6 + Math.sin(t * 5) * 0.3 : 0);
        const doze = near && want === 0 ? 1 : 0;
        for (const o of imps) {
          o.doze = (o.doze || 0) + (doze - (o.doze || 0)) * e6;
          o.top.rotation.x = o.doze * 0.2;
          o.pupil.scale.y = 1 - o.doze * 0.92;
        }
        // letters
        letters.forEach((l, n) => {
          const p = (t * 0.33 + n / 4) % 1,
            y = p < 0.72 ? 4.5 - (p / 0.72) ** 1.6 * 3.05 : 1.45;
          l.position.set(-0.3, y, 0.02);
          l.rotation.set(p < 0.72 ? p * 5 : -Math.PI / 2, p * 4, n);
          l.scale.setScalar(p < 0.06 ? p / 0.06 : p > 0.9 ? (1 - p) / 0.1 : 1);
        });
        postImp.L.rotation.z = -2.5 + Math.sin(t * 6) * 0.16;
        postImp.R.rotation.z = 2.3 - Math.sin(t * 6) * 0.16;
        // hammer
        const hp = (t * 1.25) % 1,
          sw = hp < 0.62 ? ease(hp / 0.62) : 1 - ((hp - 0.62) / 0.1 > 1 ? 1 : (hp - 0.62) / 0.1);
        smith.R.rotation.set(-1.15 - sw * 1.5, 0, 0.1);
        smith.L.rotation.set(-0.9, 0, -0.25);
        const hit = hp > 0.7 ? Math.exp(-(hp - 0.7) * 16) : 0;
        copy.scale.set(1 + hit * 0.06, 1 - hit * 0.1, 1 + hit * 0.06);
        for (let n = 0; n < 10; n++) {
          const a = (hp - 0.7) * 3.2,
            o = (n / 10) * TAU;
          m4.compose(
            v3.set(
              0.95 + Math.cos(o) * a * 1.1,
              1.62 + a * (1.5 + (n % 3) * 0.4) - a * a * 3,
              -4.4 + Math.sin(o) * a * 1.1,
            ),
            q.identity(),
            sc.setScalar(hp > 0.7 && !calm ? Math.max(0, 1 - a * 1.25) : 0),
          );
          sparks.setMatrixAt(n, m4);
        }
        sparks.instanceMatrix.needsUpdate = true;
        // race: old takes 94 units, new takes 31
        raceT = (raceT + (calm ? 0 : dt)) % 6.4;
        const ro = Math.min(1, raceT / 4.7),
          rn = Math.min(1, raceT / 1.55);
        oldCar.position.x = calm ? -0.8 : -2.4 + ro * 4.7;
        newCar.position.x = calm ? 2.4 : -2.4 + rn * 4.75;
        oldCar.position.y = 0.16 + (ro < 1 ? Math.abs(Math.sin(t * 22)) * 0.02 : 0);
        newCar.rotation.z = rn < 1 && rn > 0 ? 0.05 : 0;
        marshal.R.rotation.set(-1.5, 0, 0.2);
        marshal.top.position.y = rn >= 1 && raceT < 3.4 && !calm ? Math.abs(Math.sin(raceT * 8)) * 0.22 : 0;
        // two at the table
        judge.R.rotation.set(-1.25 + Math.sin(t * 1.3) * 0.12, 0, 0.1);
        judge.head.rotation.x = 0.2 + Math.sin(t * 1.3) * 0.07;
        maker.head.rotation.z = Math.sin(t * 1.7) * 0.09;
        maker.L.rotation.set(-1.1 + Math.sin(t * 3) * 0.2, 0, -0.2);
        // the box, thrown away and replaced
        guest.top.position.y = Math.abs(Math.sin(t * 5)) * 0.07;
        guest.L.rotation.z = -1.9 + Math.sin(t * 9) * 0.4;
        guest.R.rotation.z = 1.9 + Math.sin(t * 9) * 0.4;
        if (boom) {
          boom = calm ? 2 : boom + rdt;
          const b = boom;
          if (b < 0.95) {
            const p = b / 0.95;
            cube.position.set(2.25 * ease(p), Math.sin(p * Math.PI) * 2.4 + p * 0.5, -1 * ease(p));
            cube.scale.setScalar(1 - ease(p) * 0.86);
            cube.rotation.set(p * 3, p * 5, 0);
            bin.scale.setScalar(1);
          } else if (b < 1.25) {
            cube.visible = false;
            const p = (b - 0.95) / 0.3;
            bin.scale.set(
              1 + Math.sin(p * Math.PI) * 0.2,
              1 - Math.sin(p * Math.PI) * 0.16,
              1 + Math.sin(p * Math.PI) * 0.2,
            );
          } else if (b < 2) {
            cube.visible = true;
            const p = (b - 1.25) / 0.75,
              y = p < 0.6 ? 9 * (1 - (p / 0.6) ** 2) : Math.abs(Math.sin(((p - 0.6) / 0.4) * Math.PI)) * 0.45 * (1 - p);
            cube.position.set(0, y, 0);
            cube.rotation.set(0, 0, 0);
            cube.scale.setScalar(1);
          } else {
            // Pausing mid-throw can skip the entire replacement phase.
            cube.visible = true;
            cube.position.set(0, 0, 0);
            cube.rotation.set(0, 0, 0);
            cube.scale.setScalar(1);
            bin.scale.setScalar(1);
            boom = 0;
            hooks.fresh?.();
          }
        }
        // your desk
        clerk.R.rotation.z = 2.5 + Math.sin(t * 7) * 0.32;
        press = calm ? 0 : Math.max(0, press - rdt * 2.4);
        btn.scale.y = 1 - Math.sin(press * Math.PI) * 0.5;
        btn.material.emissiveIntensity = 0.15 + (calm ? 0 : 0.3 + 0.3 * Math.sin(t * 4));
        CP.forEach((c, n) => {
          if (calm) {
            c.p.y = -9;
            c.v.set(0, 0, 0);
          } else if (c.p.y > -1) {
            c.v.y -= 11 * rdt;
            c.v.multiplyScalar(1 - rdt * 1.1);
            c.p.addScaledVector(c.v, rdt);
            // A particle that misses the floor will no longer be integrated.
            if (c.p.y <= -1) c.v.set(0, 0, 0);
            if (c.p.y < 0.03 && Math.abs(c.p.x) < 8.7 && Math.abs(c.p.z) < 6.4) {
              c.p.y = 0.03;
              c.v.set(0, 0, 0);
            }
          }
          e3.set(c.r + t * (c.v.y ? 6 : 0), c.r * 2, c.r);
          m4.compose(c.p, q.setFromEuler(c.v.y ? e3 : e3.set(0, c.r, 0)), sc.setScalar(c.p.y > -1 ? 1 : 0));
          conf.setMatrixAt(n, m4);
        });
        conf.instanceMatrix.needsUpdate = true;
        // crowd
        crowd.forEach((c, n) => {
          if (calm) {
            c.y = c.vy = 0;
          } else if (c.y > 0) {
            c.vy -= 26 * rdt;
            c.y += c.vy * rdt;
            if (c.y <= 0) {
              if (c.vy < -4) ((c.vy *= -0.36), (c.y = 0.001));
              else c.y = 0;
            }
          } else c.u = (c.u + (c.v * dt) / PL) % 1;
          path.getPointAt(c.u, v3);
          path.getTangentAt(c.u, tan);
          const step = t * c.v * 9 + c.ph,
            bob = calm || c.y > 0 ? 0 : Math.abs(Math.sin(step)) * 0.12;
          e3.set(0, Math.atan2(tan.x, tan.z), calm ? 0 : Math.sin(step) * 0.08);
          q.setFromEuler(e3);
          v3.x += tan.z * c.off * 2.2;
          v3.z -= tan.x * c.off * 2.2;
          v3.y = c.y + bob;
          m4.compose(v3, q, sc.setScalar(c.s));
          cs.setMatrixAt(n, m4);
          ce.setMatrixAt(n, m4);
          cp.setMatrixAt(n, m4);
          v3.y += 1.88 * c.s + bob * 0.3;
          m4.compose(v3, q, sc.setScalar(n % 3 === 2 ? 0 : c.s * (1 - hatK)));
          cb.setMatrixAt(n, m4);
          v3.y -= 1.88 * c.s + bob * 0.3;
          m4.compose(v3, q, sc.setScalar(c.s * hatK));
          ch.setMatrixAt(n, m4);
        });
        for (const o of [cs, ce, cp, cb, ch]) {
          o.count = crowd.length;
          o.instanceMatrix.needsUpdate = true;
        }
        // everyone glances at the pointer, and hops when clicked
        for (const o of imps) {
          o.head.getWorldPosition(v3).project(cam);
          const dx = px - v3.x,
            dy = py - v3.y,
            L = Math.hypot(dx, dy) || 1,
            g = Math.min(1, L * 2.4);
          o.pupil.position.x +=
            ((phone ? Math.sin(t * 0.7 + o.g.position.x) * 0.09 : (dx / L) * 0.115 * g) - o.pupil.position.x) * 0.16;
          o.pupil.position.y += (Y(22.3) + (phone ? 0 : (dy / L) * 0.045 * g) - o.pupil.position.y) * 0.16;
          if (o.hop > 0) {
            o.base ??= [o.g.position.y, o.g.rotation.y];
            o.hop = calm ? 0 : Math.max(0, o.hop - rdt * 1.7);
            o.g.position.y = o.base[0] + Math.sin(o.hop * Math.PI) * 0.9;
            o.g.rotation.y = o.base[1] - ease(o.hop) * TAU;
          }
        }
        R.render(scene, cam);
        hooks.frame?.(api);
      }
      requestAnimationFrame(frame);
      return api;
    }

    /* ---------- film night, for the story page ---------- */
    function cinema(canvas) {
      const R = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, failIfMajorPerformanceCaveat: true });
      R.toneMapping = THREE.NeutralToneMapping;
      R.shadowMap.enabled = true;
      R.shadowMap.type = THREE.PCFSoftShadowMap;
      const scene = new THREE.Scene();
      scene.environment = new THREE.PMREMGenerator(R).fromScene(new RoomEnvironment(), 0.04).texture;
      scene.environmentIntensity = 0.5;
      const cam = new THREE.PerspectiveCamera(20, 1, 1, 60);
      const sun = new THREE.DirectionalLight("#ffe9c9", 2.1);
      sun.position.set(-4, 8, 9);
      sun.castShadow = true;
      Object.assign(sun.shadow.camera, { left: -12, right: 12, top: 6, bottom: -4 });
      sun.shadow.mapSize.set(2048, 1024);
      const glow = new THREE.PointLight("#8fb0ff", 0, 30, 1.2);
      glow.position.set(0, 4.5, -4);
      scene.add(sun, glow);
      const who = [
        [COL.sky, 0.86],
        [COL.clay, 1],
        [COL.plum, 0.8],
        [COL.teal, 1.12],
        [COL.coal, 0.9],
        [COL.pink, 0.74],
        [COL.sun, 1.02],
        [COL.red, 0.84],
        [COL.leaf, 0.94],
      ].map(([c, s], i) => {
        const o = imp(c, (i - 4) * 1.62, (i % 2) * 0.28, 0, s);
        o.g.position.y = 0.02;
        scene.add(o.g);
        o.R.rotation.z = 0.5;
        return o;
      });
      const seat = mesh(new RoundedBoxGeometry(15.4, 0.5, 2, 4, 0.16), mat(COL.wood), 0, -0.27, 0.1);
      scene.add(seat);
      // popcorn for the big one
      const pop = new THREE.Group();
      pop.add(mesh(new THREE.CylinderGeometry(0.25, 0.19, 0.42, 20), mat(COL.red)));
      for (let i = 0; i < 14; i++)
        pop.add(
          mesh(
            new THREE.SphereGeometry(0.085, 10, 8),
            mat("#fff3c4", { clearcoat: 0, roughness: 0.9 }),
            (Math.cos(i * 2.4) * 0.16 * (i % 3)) / 1.4,
            0.24 + (i % 4) * 0.05,
            (Math.sin(i * 2.4) * 0.16 * (i % 3)) / 1.4,
          ),
        );
      pop.position.set(0, 0.62, 0.47);
      who[3].top.add(pop);
      who[3].L.rotation.set(-1.05, 0, 0.35);
      who[3].R.rotation.set(-1.05, 0, -0.35);
      let want = 0,
        hop = 0,
        px = 0,
        py = 0.4,
        last = 0,
        seen = true,
        dirty = true;
      const size = () => {
        const w = canvas.clientWidth,
          h = canvas.clientHeight;
        if (!w || !h) return;
        R.setPixelRatio(Math.min(devicePixelRatio, 2));
        R.setSize(w, h, false);
        cam.aspect = w / h;
        const need = w < 700 ? 5.4 : 13.6,
          d = Math.max(2.35 / (2 * Math.tan(Math.PI / 18)), need / (2 * Math.tan(Math.PI / 18) * cam.aspect));
        cam.position.set(0, 1.5 + d * 0.09, d + 1);
        cam.lookAt(0, 0.86, 0);
        cam.updateProjectionMatrix();
        dirty = true;
      };
      addEventListener("motionchange", () => { dirty = true; });
      new ResizeObserver(size).observe(canvas);
      size();
      new IntersectionObserver((e) => (seen = e[0].isIntersecting)).observe(canvas);
      addEventListener("pointermove", (e) => {
        const r = canvas.getBoundingClientRect();
        px = ((e.clientX - r.left) / r.width - 0.5) * 2;
        py = 1 - ((e.clientY - r.top - r.height / 2) / innerHeight) * 2 - 1;
      });
      const k = who.map(() => 0);
      requestAnimationFrame(function f(now) {
        if (canvas.hidden) return;
        requestAnimationFrame(f);
        const dt = Math.max(0, Math.min(0.05, (now - last) / 1000));
        last = now;
        if (!seen || (calm && !dirty && !hop)) return;
        dirty = false;
        const t = calm ? 0 : now / 1000;
        if (hop) hop = calm ? 0 : Math.max(0, hop - dt * 0.5);
        who.forEach((o, i) => {
          const w = want ? 1 : 0;
          k[i] += (w - k[i]) * (calm ? 1 : 1 - Math.exp(-dt * (2.6 + ((i * 37) % 5))));
          o.g.rotation.y = k[i] * Math.PI * (i % 2 ? 1 : -1) + Math.sin(t * 0.6 + i * 2) * 0.1;
          o.g.position.y = 0.02 + (hop ? Math.abs(Math.sin(hop * 22 + i)) * 0.34 : 0);
          o.head.rotation.z = Math.sin(t * 0.9 + i * 1.7) * 0.07;
          o.head.rotation.x = k[i] * -0.3;
          const x = (i - 4) / 4.4;
          o.pupil.position.x += (Math.max(-0.115, Math.min(0.115, (px - x) * 0.12)) - o.pupil.position.x) * 0.15;
          o.pupil.position.y += (Y(22.3) + Math.max(-0.03, Math.min(0.045, py * 0.05)) - o.pupil.position.y) * 0.15;
        });
        // Reduced motion draws one frame per state change.
        const screenLight = want ? 90 : 26, sunlight = want ? 0.55 : 2.1;
        glow.intensity = calm ? screenLight : glow.intensity + (screenLight - glow.intensity) * 0.06;
        sun.intensity = calm ? sunlight : sun.intensity + (sunlight - sun.intensity) * 0.05;
        R.render(scene, cam);
      });
      return {
        watch(v) {
          want = v;
          dirty = true;
        },
        cheer() {
          want = 0;
          hop = 1;
          dirty = true;
        },
      };
    }
    return { start, cinema };
  })();
