/* Grafik riwayat sensor aktual (Chart.js), diperbarui berkala tanpa reload. */
(function () {
  "use strict";
  const root = document.getElementById("dt-root");
  if (!root || typeof Chart === "undefined") return;
  const url = root.dataset.historyUrl + "?n=60";
  const $ = (id) => document.getElementById(id);
  let envChart, soilChart, lastLoad = 0;

  const base = { responsive: true, maintainAspectRatio: false, animation: false,
    interaction: { mode: "index", intersect: false },
    plugins: { legend: { position: "bottom", labels: { boxWidth: 12, font: { size: 11 } } } },
    scales: { x: { ticks: { maxTicksLimit: 6, maxRotation: 0, autoSkip: true, font: { size: 10 } } } } };

  function make() {
    envChart = new Chart($("chart-env"), { type: "line",
      data: { labels: [], datasets: [
        { label: "Suhu (°C)", data: [], borderColor: "#d9402f", backgroundColor: "#d9402f", yAxisID: "y", pointRadius: 0, tension: .25, borderWidth: 2 },
        { label: "Kelembapan udara (%)", data: [], borderColor: "#2a7ab8", backgroundColor: "#2a7ab8", yAxisID: "y2", pointRadius: 0, tension: .25, borderWidth: 2 } ] },
      options: { ...base, scales: { ...base.scales,
        y: { position: "left", title: { display: true, text: "°C", font: { size: 10 } } },
        y2: { position: "right", grid: { drawOnChartArea: false }, title: { display: true, text: "%", font: { size: 10 } } } } } });
    soilChart = new Chart($("chart-soil"), { type: "line",
      data: { labels: [], datasets: [ { label: "ADC tanah (mentah)", data: [], borderColor: "#7a5a3a", backgroundColor: "#7a5a3a", pointRadius: 0, tension: .25, borderWidth: 2 } ] },
      options: base });
  }

  async function load() {
    try {
      const r = await fetch(url, { cache: "no-store", credentials: "same-origin" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      const d = await r.json();
      if (!envChart) make();
      const pts = d.points, labels = pts.map((p) => p.time.split(" ")[1] || p.time);   // jam saja
      envChart.data.labels = labels;
      envChart.data.datasets[0].data = pts.map((p) => p.temperature);
      envChart.data.datasets[1].data = pts.map((p) => p.air_humidity);
      soilChart.data.labels = labels;
      soilChart.data.datasets[0].data = pts.map((p) => p.soil_adc);
      envChart.update("none"); soilChart.update("none");
      $("chart-note").textContent = d.count
        ? d.count + " pembacaan terakhir (data telemetry aktual, bukan simulasi)."
        : "Belum ada data telemetry untuk ditampilkan.";
      lastLoad = Date.now();
    } catch (e) {
      $("chart-note").textContent = "Gagal memuat riwayat sensor.";
    }
  }

  load();
  // Muat ulang tiap ~30 detik mengikuti denyut polling sensor (tanpa timer tambahan).
  document.addEventListener("dt:sensor", (e) => {
    if (Date.now() - lastLoad > 30000) load();
    const s = $("src-sensor"), c = e.detail.connection;
    if (s) s.textContent = "· " + c.label.toLowerCase();
  });
})();
