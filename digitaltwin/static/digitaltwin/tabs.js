/* Pindah 2D <-> 3D tanpa pindah halaman. */
(function () {
  "use strict";
  const tabs = document.querySelectorAll(".tab[data-view]");
  const panes = { "2d": document.getElementById("pane-2d"), "3d": document.getElementById("pane-3d") };
  const ctrls = { "2d": document.getElementById("ctrl-2d"), "3d": document.getElementById("ctrl-3d") };

  function show(view) {
    tabs.forEach((t) => t.setAttribute("aria-selected", String(t.dataset.view === view)));
    Object.keys(panes).forEach((k) => {
      panes[k].hidden = k !== view;
      ctrls[k].hidden = k !== view;
    });
    document.dispatchEvent(new CustomEvent("dt:view", { detail: view }));
  }
  tabs.forEach((t) => t.addEventListener("click", () => show(t.dataset.view)));
  show("2d");
})();
