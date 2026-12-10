/* Grafik sensor dengan garis ambang, diperbarui lewat fetch (tanpa reload). */
(function () {
  "use strict";
  const root = document.getElementById("monitoring-charts");
  if (!root || typeof Chart === "undefined") return;
  const $ = (id) => document.getElementById(id);
  const RED = "#b3261e", AMBER = "#8a6500";
  const items = [];
  // Warna mengikuti sensor (tidak berubah saat garis lain disembunyikan).
  const SOIL_SERIES = [
    { key: "soil_1", label: "Sensor 1", color: "#2a78d6" },
    { key: "soil_2", label: "Sensor 2", color: "#eb6834" },
    { key: "soil_3", label: "Sensor 3", color: "#1baf7a" },
    { key: "soil_avg", label: "Rata-rata ADC", color: "#26352c", dash: [7, 4] },
  ];
  let busy = false, again = false;

  /* Pita rentang normal + garis batas berlabel. */
  const thresholdPlugin = {
    id: "thresholds",
    beforeDatasetsDraw(chart) {
      const t = chart.$limits;
      if (!t) return;
      const { ctx, chartArea: a, scales: { y } } = chart;
      const clamp = (v) => Math.min(a.bottom, Math.max(a.top, y.getPixelForValue(v)));
      ctx.save();
      ctx.fillStyle = "rgba(46,158,85,.10)";
      ctx.fillRect(a.left, clamp(t.max), a.width, clamp(t.min) - clamp(t.max));
      ctx.font = "10px Arial";
      let above = 0, below = 0;
      [["max", AMBER, t.max_label, [6, 4]], ["min", AMBER, t.min_label, [6, 4]],
       ["critical_max", RED, "Kritis", [2, 3]], ["critical_min", RED, "Kritis", [2, 3]]]
        .forEach(([key, color, label, dash]) => {
          const v = t[key];
          if (v === null || v === undefined) return;
          ctx.fillStyle = color;
          const text = label + " " + v;
          if (v > y.max) { ctx.textAlign = "left"; ctx.fillText("↑ " + text + " (di luar skala)", a.left + 4, a.top + 10 + 11 * above++); return; }
          if (v < y.min) { ctx.textAlign = "left"; ctx.fillText("↓ " + text + " (di luar skala)", a.left + 4, a.bottom - 4 - 11 * below++); return; }
          const py = y.getPixelForValue(v);
          ctx.strokeStyle = color; ctx.lineWidth = 1; ctx.setLineDash(dash);
          ctx.beginPath(); ctx.moveTo(a.left, py); ctx.lineTo(a.right, py); ctx.stroke();
          ctx.textAlign = "right";
          ctx.fillText(text, a.right - 3, py - 3 < a.top + 8 ? py + 11 : py - 3);
        });
      ctx.restore();
    },
  };

  const outside = (v, t) => v !== null && v !== undefined && (v < t.min || v > t.max);

  function status(v, t) {
    if (v === null || v === undefined) return ["unknown", "Tidak ada data"];
    const soil = t.min_label !== "Min";
    if (v > t.max) {
      const crit = soil || (t.critical_max !== null && v > t.critical_max);
      return [crit ? "bad" : "warn", "▲ Di atas " + t.max_label.toLowerCase() + " " + t.max];
    }
    if (v < t.min) {
      const crit = t.critical_min !== null && v < t.critical_min;
      return [crit ? "bad" : "warn", "▼ Di bawah " + t.min_label.toLowerCase() + " " + t.min];
    }
    return ["ok", "✓ Normal"];
  }

  const fmt = (v) => (v === null || v === undefined ? "--" : Number.isInteger(v) ? String(v) : v.toFixed(1));

  function build(card) {
    const d = card.dataset, multi = d.key === "soil_all";
    const series = multi ? SOIL_SERIES : [{ key: d.key, label: d.title, color: d.color }];
    card.innerHTML = '<div class="mon-card-head"><h4></h4></div><div class="mon-values"></div>' +
      '<div class="mon-canvas' + (multi ? " tall" : "") + '"><canvas role="img"></canvas></div>';
    card.querySelector("h4").textContent = d.title;
    const values = card.querySelector(".mon-values");
    series.forEach((s) => {
      const el = document.createElement("div");
      el.className = "mon-latest";
      el.innerHTML = '<div class="mon-name"><i></i><span></span></div><strong>--</strong> <span class="mon-unit"></span>' +
        '<small></small><span class="mon-badge unknown">Memuat…</span>';
      const key = el.querySelector("i");
      if (multi) key.style.borderTop = "3px " + (s.dash ? "dashed " : "solid ") + s.color;
      else key.remove();
      el.querySelector(".mon-name span").textContent = multi ? s.label : "Nilai terbaru";
      el.querySelector(".mon-unit").textContent = d.unit;
      values.appendChild(el);
      s.el = el;
    });
    const canvas = card.querySelector("canvas");
    canvas.setAttribute("aria-label", "Grafik " + d.title);
    const chart = new Chart(canvas, {
      type: "line",
      data: { labels: [], datasets: series.map((s) => ({ label: s.label, data: [], borderColor: s.color, backgroundColor: s.color,
        borderWidth: 2, borderDash: s.dash || [], tension: 0.2, spanGaps: false, pointRadius: [], pointStyle: [],
        pointBackgroundColor: [], pointBorderColor: [], pointHoverRadius: 6 })) },
      options: { responsive: true, maintainAspectRatio: false, animation: false,
        interaction: { mode: "index", intersect: false },
        // Legenda bawaan Chart.js: klik untuk menyembunyikan/menampilkan satu garis.
        plugins: { legend: { display: multi, position: "top",
          labels: { boxWidth: 28, boxHeight: 0, padding: 18, font: { size: 12 } },
          onHover: (e) => { e.native.target.style.cursor = "pointer"; },
          onLeave: (e) => { e.native.target.style.cursor = "default"; } } },
        scales: { x: { ticks: { maxTicksLimit: 6, maxRotation: 0, autoSkipPadding: 14, font: { size: 10 } }, grid: { display: false },
                       title: { display: true, text: "Waktu", font: { size: 10 } } },
                  y: { grace: "8%", ticks: { font: { size: 10 } }, grid: { color: "#eef2ef" },
                       title: { display: true, text: d.unit, font: { size: 10 } } } } },
      plugins: [thresholdPlugin],
    });
    items.push({ card, chart, series, multi, limits: d.limits, title: d.title });
  }

  function update(data) {
    const pts = data.points, zoom = $("mon-zoom").checked, alerts = [], last = pts.length - 1;
    const severity = { unknown: 0, ok: 1, warn: 2, bad: 3 };
    items.forEach((it) => {
      const t = data.thresholds[it.limits];
      it.chart.$limits = t;
      it.chart.data.labels = pts.map((p) => p.time.split(" ")[1]);
      let worst = "unknown";
      it.series.forEach((s, n) => {
        const values = pts.map((p) => p[s.key]), ds = it.chart.data.datasets[n];
        // Hanya data diganti, sehingga pilihan tampil/sembunyi di legenda tetap bertahan.
        ds.data = values;
        // Satu garis: setiap titik di luar batas diberi segitiga merah. Multi-garis: warna
        // sensor dipertahankan, hanya titik terbaru yang ditandai.
        const isolated = (i) => values[i - 1] == null && values[i + 1] == null;
        const flag = (v, i) => outside(v, t) && (!it.multi || i === last);
        ds.pointStyle = values.map((v, i) => (flag(v, i) ? "triangle" : "circle"));
        ds.pointRadius = values.map((v, i) => (i === last ? 5 : flag(v, i) ? 3 : isolated(i) ? 3 : 0));
        ds.pointBackgroundColor = values.map((v, i) => (flag(v, i) && !it.multi ? RED : s.color));
        ds.pointBorderColor = values.map((v, i) => (flag(v, i) ? RED : s.color));

        const latest = last >= 0 ? values[last] : null;
        const [level, label] = latest === null && s.key === "soil_avg" && last >= 0
          ? ["unknown", "Sensor tidak lengkap"] : status(latest, t);
        s.el.querySelector("strong").textContent = fmt(latest);
        s.el.querySelector("small").textContent = last >= 0 ? "terbaru · " + pts[last].time : "";
        const badge = s.el.querySelector(".mon-badge");
        badge.className = "mon-badge " + level;
        badge.textContent = label;
        if (severity[level] > severity[worst]) worst = level;
        if (level === "warn" || level === "bad") alerts.push((it.multi ? s.label : it.title) + ": " + fmt(latest) + " — " + label);
      });
      const y = it.chart.options.scales.y;
      const limits = [t.min, t.max, t.critical_min, t.critical_max].filter((v) => v !== null);
      y.suggestedMin = zoom ? undefined : Math.min(...limits);
      y.suggestedMax = zoom ? undefined : Math.max(...limits);
      it.chart.options.plugins.tooltip = { callbacks: { title: (c) => pts[c[0].dataIndex].time } };
      it.chart.update("none");
      it.card.className = "mon-card lv-" + worst;
    });
    const box = $("mon-alert");
    box.hidden = alerts.length === 0;
    const text = alerts.length ? "⚠ Pembacaan terakhir di luar batas — " + alerts.join("; ") : "";
    if (box.textContent !== text) box.textContent = text;
    $("mon-note").textContent = pts.length
      ? pts.length + " pembacaan telemetry aktual, data terakhir " + pts[last].time + "."
      : "Belum ada data telemetry untuk ditampilkan.";
  }

  async function load() {
    if (document.hidden) return;
    if (busy) { again = true; return; }
    busy = true;
    try {
      const url = root.dataset.historyUrl + "?n=" + $("mon-range").value;
      const r = await fetch(url, { cache: "no-store", credentials: "same-origin" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      update(await r.json());
    } catch (e) {
      $("mon-note").textContent = "Gagal memuat riwayat sensor; mencoba lagi otomatis.";
    } finally {
      busy = false;
      if (again) { again = false; load(); }
    }
  }

  root.querySelectorAll(".mon-card").forEach(build);
  $("mon-range").addEventListener("change", load);
  $("mon-zoom").addEventListener("change", load);
  document.addEventListener("visibilitychange", load);
  load();
  setInterval(load, parseInt(root.dataset.pollMs, 10) || 5000);
})();
