/* Visualisasi 2D tampak samping + simulasi timelapse (estimasi berbasis HST). */
(function () {
  "use strict";
  const canvas = document.getElementById("canvas2d");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const pane = document.getElementById("pane-2d");
  const $ = (id) => document.getElementById(id);
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const lerp = (a, b, t) => a + (b - a) * t;
  const mix = (c1, c2, t) => "rgb(" + c1.map((v, i) => Math.round(lerp(v, c2[i], t))).join(",") + ")";

  function rng(seed) { // mulberry32: acak deterministik agar tampilan stabil
    let a = seed >>> 0;
    return function () {
      a = (a + 0x6D2B79F5) >>> 0;
      let t = a;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  // Rumpun: posisi relatif, jumlah batang, variasi tinggi.
  const CLUMPS = [
    { x: 0.14, culms: 3, hf: 0.93, seed: 11 },
    { x: 0.32, culms: 4, hf: 1.0, seed: 23 },
    { x: 0.50, culms: 3, hf: 0.97, seed: 37 },
    { x: 0.68, culms: 4, hf: 1.03, seed: 41 },
    { x: 0.86, culms: 3, hf: 0.95, seed: 59 },
  ];
  const VIEW_MAX_CM = 215;   // tinggi yang muat di kanvas
  const NODE_CM = 14;        // jarak antar-buku (estimasi)

  let W = 0, H = 0, dirty = true;

  function resize() {
    const r = canvas.getBoundingClientRect();
    if (!r.width || !r.height) return;
    const dpr = window.devicePixelRatio || 1;
    W = r.width; H = r.height;
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    dirty = true;
  }

  // ---------- latar: langit, tanah, media tanam ----------
  function drawBackground(g) {
    const sky = ctx.createLinearGradient(0, 0, 0, g.y0);
    sky.addColorStop(0, "#cfe8f5"); sky.addColorStop(1, "#f1f8ee");
    ctx.fillStyle = sky; ctx.fillRect(0, 0, W, g.y0);

    const mediaH = g.soilH * 0.42;
    ctx.fillStyle = "#4a3321"; ctx.fillRect(0, g.y0, W, mediaH);               // media tanam (kompos)
    ctx.fillStyle = "#7a5a3a"; ctx.fillRect(0, g.y0 + mediaH, W, g.soilH - mediaH); // tanah
    ctx.fillStyle = "#3a2817"; ctx.fillRect(0, g.y0 + mediaH - 1, W, 2);
    ctx.fillStyle = "#3f7a3a"; ctx.fillRect(0, g.y0 - 2, W, 3);                  // permukaan

    const r = rng(7);                                                             // butiran tekstur
    for (let i = 0; i < 160; i++) {
      const x = r() * W, y = g.y0 + 4 + r() * (g.soilH - 6);
      ctx.fillStyle = y < g.y0 + mediaH ? "rgba(120,90,55,.55)" : "rgba(60,40,22,.35)";
      ctx.fillRect(x, y, 2 + r() * 2, 1.5 + r() * 1.5);
    }
    ctx.font = "11px Arial"; ctx.textAlign = "right"; ctx.fillStyle = "rgba(255,255,255,.85)";
    ctx.fillText("Media tanam", W - 8, g.y0 + mediaH - 6);
    ctx.fillText("Tanah", W - 8, g.y0 + g.soilH - 6);

    // penggaris tinggi (cm)
    ctx.textAlign = "left"; ctx.font = "10px Arial";
    const step = [10, 20, 25, 50].find((st) => g.viewCm / st <= 5) || 50;
    for (let cm = 0; cm <= g.viewCm; cm += step) {
      const y = g.y0 - cm * g.pxPerCm;
      ctx.strokeStyle = "rgba(36,91,60,.35)"; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(cm === 0 ? 0 : 10, y); ctx.stroke();
      if (cm > 0) {
        ctx.setLineDash([3, 5]); ctx.beginPath(); ctx.moveTo(10, y); ctx.lineTo(W, y);
        ctx.strokeStyle = "rgba(36,91,60,.12)"; ctx.stroke(); ctx.setLineDash([]);
        ctx.fillStyle = "#4b6b57"; ctx.fillText(cm + " cm", 13, y - 3);
      }
    }
  }

  // ---------- akar (serabut + akar tunjang) ----------
  function drawRoots(g, x, day, seed, heightCm) {
    const age = clamp(day / 80, 0, 1);
    const depth = g.soilH * 0.88 * Math.pow(age, 0.6);
    if (day < 1) return;
    const r = rng(seed);
    ctx.strokeStyle = "#e8dcc4"; ctx.lineCap = "round";
    const n = 7 + Math.round(age * 7);
    for (let i = 0; i < n; i++) {
      const dir = (i / (n - 1) - 0.5) * 2;
      const len = depth * (0.55 + r() * 0.45);
      const spread = dir * (14 + 55 * age) * (0.6 + r() * 0.6);
      const x1 = x + spread * 0.5, y1 = g.y0 + len * 0.5;
      const x2 = x + spread, y2 = g.y0 + len;
      ctx.lineWidth = 1.6 - 0.8 * Math.abs(dir) * 0.5;
      ctx.beginPath(); ctx.moveTo(x + dir * 3, g.y0);
      ctx.quadraticCurveTo(x1 + (r() - 0.5) * 8, y1, x2, y2); ctx.stroke();
      if (age > 0.25) { // akar cabang halus
        ctx.lineWidth = 0.8;
        for (let k = 0; k < 2; k++) {
          const t = 0.45 + k * 0.25;
          const bx = lerp(x, x2, t), by = lerp(g.y0, y2, t);
          ctx.beginPath(); ctx.moveTo(bx, by);
          ctx.lineTo(bx + (r() < .5 ? -1 : 1) * (8 + r() * 14) * age, by + 6 + r() * 10); ctx.stroke();
        }
      }
    }
    if (heightCm > 60) { // akar tunjang di atas permukaan
      ctx.strokeStyle = "#b9a77f"; ctx.lineWidth = 1.6;
      for (let i = -1; i <= 1; i += 2) {
        ctx.beginPath(); ctx.moveTo(x + i * 3, g.y0 - 16 * g.scaleP);
        ctx.quadraticCurveTo(x + i * 10, g.y0 - 6, x + i * 12, g.y0 + 2); ctx.stroke();
      }
    }
  }

  // ---------- daun lanset lebar (mirip jagung, bukan padi) ----------
  function drawLeaf(x, y, side, lenPx, widPx, color, droop) {
    const ang = -Math.PI / 2 + side * 0.95;                // arah awal: miring ke samping-atas
    const ex = x + Math.cos(ang) * lenPx * 0.9 + side * lenPx * 0.1;
    const ey = y + Math.sin(ang) * lenPx * 0.55 + lenPx * droop;
    const cx = x + Math.cos(ang) * lenPx * 0.55, cy = y + Math.sin(ang) * lenPx * 0.95;
    ctx.fillStyle = color;
    ctx.beginPath(); ctx.moveTo(x, y);
    ctx.quadraticCurveTo(cx, cy - widPx, ex, ey);
    ctx.quadraticCurveTo(cx, cy + widPx * 0.6, x, y);
    ctx.fill();
    ctx.strokeStyle = "rgba(255,255,255,.35)"; ctx.lineWidth = 0.8;     // tulang daun
    ctx.beginPath(); ctx.moveTo(x, y); ctx.quadraticCurveTo(cx, cy - widPx * 0.2, ex, ey); ctx.stroke();
  }

  // ---------- malai: manik biji berselubung keras + bulir jantan ----------
  function drawMalai(x, y, side, scale, f, grain) {
    if (f <= 0) return;
    const stalk = 16 * scale * f;
    const sx = x + side * stalk * 0.6, sy = y - stalk * 0.6;
    ctx.strokeStyle = "#6f9a4a"; ctx.lineWidth = 1.4;
    ctx.beginPath(); ctx.moveTo(x, y); ctx.quadraticCurveTo(x + side * stalk * 0.3, y - stalk * 0.5, sx, sy); ctx.stroke();
    const n = 3;
    for (let i = 0; i < n; i++) {
      const bx = sx + side * i * 1.5 * scale, by = sy + i * 5.5 * scale * f;
      const rx = 2.6 * scale * f, ry = 3.8 * scale * f;
      ctx.fillStyle = grain; ctx.strokeStyle = "rgba(0,0,0,.25)"; ctx.lineWidth = 0.6;
      ctx.beginPath(); ctx.ellipse(bx, by, rx, ry, side * 0.15, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      ctx.fillStyle = "rgba(255,255,255,.35)";
      ctx.beginPath(); ctx.ellipse(bx - rx * .3, by - ry * .3, rx * .3, ry * .35, 0, 0, Math.PI * 2); ctx.fill();
    }
    ctx.strokeStyle = "#a8a36a"; ctx.lineWidth = 1;                     // bulir jantan di ujung
    ctx.beginPath(); ctx.moveTo(sx, sy); ctx.lineTo(sx + side * 3 * scale, sy - 7 * scale * f); ctx.stroke();
  }

  // ---------- satu batang ----------
  function drawCulm(g, x, hCm, day, seed, ph) {
    const hPx = hCm * g.pxPerCm;
    if (hCm <= 0.2) return;
    const r = rng(seed), lean = (r() - 0.5) * Math.min(24, hPx * 0.1);
    const top = { x: x + lean, y: g.y0 - hPx };
    const bend = (t) => ({ x: x + lean * t * t, y: g.y0 - hPx * t });
    const width = clamp(1.4 + hCm * 0.045, 1.4, 6.5);

    // batang
    ctx.strokeStyle = mix([96, 150, 70], [150, 150, 80], ph.senescence); ctx.lineWidth = width; ctx.lineCap = "round";
    ctx.beginPath(); ctx.moveTo(x, g.y0);
    ctx.quadraticCurveTo(x + lean * 0.1, g.y0 - hPx * 0.55, top.x, top.y); ctx.stroke();

    // daun pada tiap buku
    const nodes = Math.floor(hCm / NODE_CM);
    const leafCol = mix([62, 142, 66], [168, 156, 70], ph.senescence);
    const leafColDark = mix([46, 112, 52], [140, 126, 58], ph.senescence);
    for (let i = 0; i <= nodes; i++) {
      const nodeCm = i * NODE_CM + 4;
      const t = clamp(nodeCm / hCm, 0, 1);
      const p = bend(t);
      const lf = clamp((hCm - nodeCm) / 38, 0.12, 1);                  // daun muda di atas lebih kecil
      const posScale = 0.45 + 0.55 * Math.sin(Math.PI * clamp(0.15 + 0.85 * (1 - t) ** 0.7, 0, 1));
      const lenPx = Math.min(58, 6 + 0.55 * hCm) * lf * posScale * g.pxPerCm * 1.15;
      if (lenPx < 2) continue;
      const side = i % 2 ? 1 : -1;
      const widPx = Math.max(1.2, lenPx * 0.13);
      drawLeaf(p.x, p.y, side, lenPx, widPx, i % 3 ? leafCol : leafColDark, 0.28 + 0.2 * (1 - t) + ph.senescence * 0.2);
      if (ph.malai > 0 && t > 0.82) drawMalai(p.x, p.y, -side, 1.5, ph.malai, ph.grain); // malai di ketiak daun atas
    }
    if (ph.malai > 0) drawMalai(top.x, top.y + 2, 1, 1.7, ph.malai, ph.grain);
    if (hCm < 4) { // tunas awal
      ctx.fillStyle = "#6fb04f";
      ctx.beginPath(); ctx.ellipse(top.x, top.y - 2, 2.2, 4, 0, 0, Math.PI * 2); ctx.fill();
    }
  }

  // ---------- adegan ----------
  function render() {
    dirty = false;
    const DT = window.DT;
    if (!DT.ready || !W) return;
    ctx.clearRect(0, 0, W, H);
    const soilH = H * 0.27, y0 = H - soilH;
    const day = DT.day, base = DT.heightAt(day), vs = DT.visual(day);
    const ph = { malai: vs.malai, grain: "rgb(" + vs.grain.join(",") + ")", senescence: vs.senescence };
    // Skala mengikuti tinggi tanaman agar bibit tetap terlihat; penggaris ikut menyesuaikan.
    const viewCm = clamp(base * 1.3, 35, VIEW_MAX_CM);
    const g = { y0, soilH, viewCm, pxPerCm: (y0 - 22) / viewCm, scaleP: 1 };
    drawBackground(g);
    CLUMPS.forEach((c) => {
      const cx = c.x * W, r = rng(c.seed);
      const hc = base * c.hf;
      drawRoots(g, cx, day, c.seed, hc);
      for (let k = 0; k < c.culms; k++) {
        const off = (k - (c.culms - 1) / 2) * (10 + hc * 0.06) + (r() - 0.5) * 4;
        // anakan: batang sekunder tumbuh sedikit lebih lambat
        const hk = hc * (k === 0 ? 1 : 0.88 - 0.05 * k + r() * 0.05) * (day < 18 && k > 0 ? 0 : 1);
        drawCulm(g, cx + off, hk, day, c.seed * 13 + k, ph);
      }
    });
    updateInfo(day);
  }

  function updateInfo(day) {
    const DT = window.DT, ph = DT.phaseAt(day), h = DT.heightAt(day);
    $("tl-hst").textContent = Math.round(day);
    $("tl-week").textContent = Math.floor(day / 7);
    $("tl-phase").textContent = ph.name;
    $("tl-phase-desc").textContent = ph.description;
    $("tl-height").textContent = h.toFixed(0);
    $("tl-slider").value = Math.round(day);
    $("tl-slider").setAttribute("aria-valuetext", "HST " + Math.round(day) + ", fase " + ph.name);
  }

  // ---------- kontrol timelapse ----------
  let playing = false, last = 0;
  const playBtn = $("tl-play");

  function setPlaying(v) {
    playing = v;
    playBtn.textContent = v ? "⏸ Pause" : "▶ Play";
    playBtn.setAttribute("aria-pressed", String(v));
    if (v) {
      if (window.DT.day >= window.DT.model.max_day) window.DT.setDay(0);
      last = performance.now(); requestAnimationFrame(loop);
    }
  }
  function loop(now) {
    if (!playing) return;
    const speed = parseFloat($("tl-speed").value) || 7;
    const dt = Math.min(0.1, (now - last) / 1000); last = now;
    const DT = window.DT, next = DT.day + speed * dt;
    DT.setDay(next);
    if (next >= DT.model.max_day) { setPlaying(false); return; }
    requestAnimationFrame(loop);
  }

  function init() {
    const DT = window.DT, slider = $("tl-slider");
    slider.max = DT.model.max_day;
    DT.onDay(() => { dirty = true; schedule(); });
    playBtn.addEventListener("click", () => setPlaying(!playing));
    $("tl-reset").addEventListener("click", () => { setPlaying(false); DT.resetDay(); });
    slider.addEventListener("input", () => { setPlaying(false); DT.setDay(parseFloat(slider.value)); });
    const setNote = () => {
      const c = DT.current, has = c && c.hst !== null;
      $("tl-reset").title = has ? "Kembali ke umur tanaman saat ini (" + c.hst + " HST)" : "Kembali ke HST 0 (belum ada data tanam)";
      $("tl-note").textContent = has
        ? "Reset kembali ke umur tanaman saat ini (pot " + c.kode_pot + "): " + c.hst + " HST."
        : "Belum ada data tanggal tanam: Reset kembali ke 0 HST.";
    };
    setNote();
    document.addEventListener("dt:current", () => { setPlaying(false); setNote(); });
    resize(); schedule();
  }

  let raf = 0;
  function schedule() { if (!raf) raf = requestAnimationFrame(() => { raf = 0; if (dirty && !pane.hidden) render(); }); }

  new ResizeObserver(() => { resize(); schedule(); }).observe(canvas);
  document.addEventListener("dt:view", (e) => { if (e.detail === "2d") { resize(); dirty = true; schedule(); } else setPlaying(false); });
  document.addEventListener("dt:growth-ready", init);
  if (window.DT && window.DT.ready) init();
})();
