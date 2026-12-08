/* Store umur tanaman bersama (dipakai 2D, nanti 3D, agar konsisten). */
(function () {
  "use strict";
  const root = document.getElementById("dt-root");
  const DT = (window.DT = {
    model: null,      // model pertumbuhan dari server (estimasi)
    current: null,    // umur aktual dari data Pot (atau null)
    layout: null,     // tata letak pot (jumlah pot per lajur)
    payload: null,    // respons lengkap /api/growth/ (pots, summary, prediction)
    day: 0,
    listeners: [],
    ready: false,
    onDay(fn) { this.listeners.push(fn); if (this.ready) fn(this.day); },
    setDay(d) {
      const max = this.model ? this.model.max_day : 0;
      this.day = Math.min(max, Math.max(0, d));
      this.listeners.forEach((fn) => fn(this.day));
    },
    selectPot(kode) {
      const p = this.payload && this.payload.pots.find((x) => x.kode_pot === kode);
      this.current = p || null;
      document.dispatchEvent(new CustomEvent("dt:current", { detail: this.current }));
      this.resetDay();
    },
    resetDay() {
      const c = this.current;
      this.setDay(c && c.hst !== null ? c.hst : 0);
    },
    heightAt(day) {
      const t = this.model.weekly_height_cm, pos = Math.max(0, day) / 7, i = Math.floor(pos);
      if (i >= t.length - 1) return t[t.length - 1];
      return t[i] + (t[i + 1] - t[i]) * (pos - i);
    },
    phaseAt(day) {
      let cur = this.model.phases[0];
      this.model.phases.forEach((p) => { if (day >= p.start_day) cur = p; });
      return cur;
    },
    // Aturan visual bersama untuk 2D dan 3D (estimasi, bukan data aktual).
    visual(day) {
      const lerp = (x, y, t) => x + (y - x) * t, clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
      const [gs, ge] = this.phaseRange("Generatif");
      const [ps] = this.phaseRange("Panen");
      const malai = clamp((day - gs) / Math.max(1, ge - gs), 0, 1);
      const ripe = clamp((day - (gs + (ge - gs) * 0.3)) / Math.max(1, ps - gs - (ge - gs) * 0.3), 0, 1);
      const g0 = [120, 160, 80], g1 = [196, 190, 172];
      return {
        height: this.heightAt(day),
        malai: day >= gs ? Math.max(0.35, malai) : 0,
        grain: g0.map((v, i) => Math.round(lerp(v, g1[i], ripe))),   // hijau -> abu mutiara
        senescence: clamp((day - ps) / 24, 0, 1) * 0.8,
      };
    },
    phaseRange(name) {
      const ph = this.model.phases, i = ph.findIndex((p) => p.name === name);
      const start = ph[i].start_day;
      const end = i + 1 < ph.length ? ph[i + 1].start_day : this.model.max_day;
      return [start, end];
    },
  });

  fetch(root.dataset.growthUrl, { cache: "no-store", credentials: "same-origin" })
    .then((r) => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
    .then((d) => {
      DT.model = d.model;
      DT.current = d.current;
      DT.layout = d.layout;
      DT.payload = d;
      DT.ready = true;
      DT.resetDay();
      document.dispatchEvent(new CustomEvent("dt:growth-ready"));
    })
    .catch(() => {
      const el = document.getElementById("tl-error");
      if (el) { el.hidden = false; el.textContent = "Gagal memuat model pertumbuhan."; }
    });
})();
