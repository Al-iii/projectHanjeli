/* Ringkasan pertumbuhan dari data pot (database). Tidak ada nilai yang dikarang. */
(function () {
  "use strict";
  const root = document.getElementById("dt-root");
  const $ = (id) => document.getElementById(id);
  const NA = "Data belum tersedia";

  function render(c) {
    const DT = window.DT, p = DT.payload, sum = p.summary;
    const potUrl = root.dataset.potUrl;

    // header
    $("chip-pot").textContent = c ? c.kode_pot : "belum ada";
    if (c && c.jenis_tanaman) $("chip-plant").textContent = c.jenis_tanaman;
    if (p.lahan_name) { $("chip-lahan").hidden = false; $("chip-lahan").textContent = "Lahan: " + p.lahan_name; }

    // jumlah pot (aktual) dibanding tata letak 3D
    $("g-pots").textContent = sum.pot_count;
    $("g-pots-sub").textContent = sum.pot_count === 0
      ? "Belum ada pot terdaftar"
      : "terdaftar; tata letak 3D menampilkan " + sum.layout_total + " pot";

    if (!c) {
      $("growth-desc").innerHTML = 'Belum ada data pot di database. <a href="' + potUrl + '">Tambahkan pot lewat Kelola Pot</a> (isi tanggal tanam) untuk menampilkan umur dan fase tanaman.';
      ["g-date", "g-hst", "g-phase", "g-height"].forEach((id) => { $(id).textContent = "--"; });
      ["g-date-sub", "g-hst-sub", "g-phase-sub", "g-height-sub"].forEach((id) => { $(id).textContent = NA; });
      $("pot-select-wrap").hidden = true;
      return;
    }

    const ukur = c.pengukuran_terakhir;
    $("growth-desc").textContent = "Data aktual dari database pot " + c.kode_pot + ". " + (ukur
      ? "Tinggi dari pengamatan terakhir; estimasi menurut umur ditampilkan sebagai pembanding."
      : "Pot ini belum diukur, jadi tinggi adalah estimasi menurut umur.");
    $("g-date").textContent = c.tanggal_tanam_label;
    $("g-date-sub").textContent = "Pot " + c.kode_pot + (c.jenis_tanaman ? " · " + c.jenis_tanaman : "");

    if (c.hst === null) {
      $("g-hst").textContent = "--";
      $("g-hst-sub").textContent = "Tanggal tanam belum tiba";
      $("g-height").textContent = "--"; $("g-height-sub").textContent = NA;
      $("g-phase-sub").textContent = "Fase estimasi belum dapat dihitung";
    } else {
      $("g-hst").textContent = c.hst;
      $("g-hst-sub").textContent = "minggu ke-" + Math.floor(c.hst / 7) + " sejak tanam";
      const est = c.tinggi_estimasi_cm === null ? null : Math.round(c.tinggi_estimasi_cm);
      if (ukur) {
        $("g-height").textContent = ukur.tinggi_cm;
        $("g-height-sub").textContent = "Diukur " + ukur.tanggal_label +
          (ukur.umur_hari > 0 ? " (" + ukur.umur_hari + " hari lalu)" : " (hari ini)") +
          " · " + ukur.jumlah_batang + " batang" + (est === null ? "" : " · estimasi umur " + est + " cm");
      } else {
        $("g-height").textContent = est === null ? "--" : est;
        $("g-height-sub").textContent = "Estimasi menurut umur; pot ini belum diukur";
      }
      const diff = c.fase_estimasi && c.fase_estimasi !== c.fase_tercatat;
      $("g-phase-sub").textContent = "Estimasi menurut umur: " + c.fase_estimasi + (diff ? " (berbeda dari fase tercatat)" : "");
    }
    $("g-phase").textContent = c.fase_tercatat || "--";

    const tag = $("g-height-tag");
    if (tag) {
      tag.className = "tag " + (ukur ? "act" : "est");
      tag.textContent = ukur ? "Aktual" : "Estimasi";
    }
  }

  function fillSelector() {
    const DT = window.DT, pots = DT.payload.pots, sel = $("pot-select");
    $("pot-select-wrap").hidden = pots.length < 2;
    sel.innerHTML = "";
    pots.forEach((p) => {
      const o = document.createElement("option");
      o.value = p.kode_pot;
      o.textContent = p.kode_pot + (p.hst !== null ? " (" + p.hst + " HST)" : "");
      if (DT.current && DT.current.kode_pot === p.kode_pot) o.selected = true;
      sel.appendChild(o);
    });
    sel.addEventListener("change", () => DT.selectPot(sel.value));
  }

  function init() {
    const DT = window.DT;
    fillSelector();
    render(DT.current);
    document.addEventListener("dt:current", (e) => render(e.detail));
    $("src-pred").textContent = DT.payload.prediction.available ? "Tersedia" : DT.payload.prediction.reason;
    const terukur = DT.payload.summary.pot_terukur || 0;
    $("src-measure").textContent = terukur
      ? "Tabel pengamatan pertumbuhan (Kelola Pot): " + terukur + " dari " + DT.payload.summary.pot_count + " pot sudah diukur"
      : "Belum ada data pengukuran tinggi";
    const srcTag = $("src-measure-tag");
    if (srcTag && terukur) { srcTag.className = "tag act"; srcTag.textContent = "Aktual"; }
  }

  document.addEventListener("dt:growth-ready", init);
  if (window.DT && window.DT.ready) init();
  // Jika gagal memuat model, jangan biarkan "Memuat…" menggantung.
  setTimeout(() => {
    if (!(window.DT && window.DT.ready)) $("growth-desc").textContent = "Gagal memuat data pertumbuhan dari server.";
  }, 8000);
})();
