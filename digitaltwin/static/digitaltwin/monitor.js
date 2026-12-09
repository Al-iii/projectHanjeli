/* Polling data sensor aktual (tanpa reload halaman). */
(function () {
  "use strict";
  const root = document.getElementById("dt-root");
  if (!root) return;
  const url = root.dataset.sensorUrl;
  const interval = parseInt(root.dataset.pollMs, 10) || 5000;
  const $ = (id) => document.getElementById(id);
  let inFlight = false;

  const fmt = (v, d) => (v === null || v === undefined ? "--" : Number(v).toFixed(d));

  function setCard(key, level, valueText, label, sub) {
    const card = $("card-" + key);
    card.className = "card lv-" + level;
    $("val-" + key).textContent = valueText;
    const badge = $("badge-" + key);
    badge.className = "badge " + level;
    badge.textContent = label;
    $("sub-" + key).textContent = sub;
  }

  function ageText(sec) {
    if (sec < 60) return sec + " detik lalu";
    if (sec < 3600) return Math.floor(sec / 60) + " menit lalu";
    if (sec < 86400) return Math.floor(sec / 3600) + " jam lalu";
    return Math.floor(sec / 86400) + " hari lalu";
  }

  function renderIrrigation(ir) {
    if (!ir) return;
    const badge = $("irr-badge");
    badge.className = "badge " + (ir.state === "on" ? "info" : ir.state === "off" ? "" : "warn");
    badge.textContent = ir.label;
    $("irr-detail").textContent = ir.detail;
  }

  function render(d) {
    window.DT_SENSOR = d;                 // dipakai 3D bila modulnya baru siap
    renderIrrigation(d.irrigation);
    const conn = $("conn");
    conn.className = "conn " + d.connection.state;
    if (!d.available) {
      $("conn-text").textContent = d.connection.label;
      ["temperature", "air_humidity", "soil_moisture"].forEach((k) =>
        setCard(k, "unknown", "--", "Tidak ada data", ""));
      return;
    }
    const p = d.parameters;
    $("conn-text").textContent = d.connection.label;
    $("last-update").textContent = d.received_at_label + " (" + ageText(d.age_seconds) + ")";
    $("device-id").textContent = d.device_id;

    const t = p.temperature, h = p.air_humidity, s = p.soil_moisture;
    setCard("temperature", t.level, fmt(t.value, 1), t.label,
      "Normal " + t.range_normal.join("–") + " °C");
    setCard("air_humidity", h.level, fmt(h.value, 1), h.label,
      "Normal " + h.range_normal.join("–") + " %");
    setCard("soil_moisture", s.level, fmt(s.value, 1), s.label,
      "ADC mentah: " + (s.adc === null ? "--" : s.adc) +
      " (kering " + s.calibration.dry + " / basah " + s.calibration.wet + ")");

    document.dispatchEvent(new CustomEvent("dt:sensor", { detail: d }));
  }

  async function tick() {
    if (inFlight || document.hidden) return;
    inFlight = true;
    try {
      const r = await fetch(url, { cache: "no-store", credentials: "same-origin" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      render(await r.json());
    } catch (e) {
      const conn = $("conn");
      conn.className = "conn stale";
      $("conn-text").textContent = "Gagal mengambil data dari server";
    } finally {
      inFlight = false;
    }
  }

  tick();
  setInterval(tick, interval);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) tick(); });
})();
