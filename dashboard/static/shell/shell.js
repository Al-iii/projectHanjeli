/* Dimuat di <head>: terapkan status sidebar sebelum halaman dirender. */
(function () {
  "use strict";
  var root = document.documentElement, KEY = "hanjeliSidebarHidden";
  root.classList.add("no-transition");
  try { if (localStorage.getItem(KEY) === "true") root.classList.add("sb-hidden"); } catch (e) {}
  window.addEventListener("load", function () {
    requestAnimationFrame(function () { root.classList.remove("no-transition"); });
  });
  document.addEventListener("DOMContentLoaded", function () {
    var btn = document.getElementById("sidebarToggle");
    if (!btn) return;
    var narrow = window.matchMedia("(max-width: 900px)");
    function sync() {
      var open = narrow.matches ? root.classList.contains("sb-open") : !root.classList.contains("sb-hidden");
      btn.setAttribute("aria-expanded", String(open));
    }
    btn.addEventListener("click", function () {
      if (narrow.matches) {
        root.classList.toggle("sb-open");
      } else {
        var hidden = root.classList.toggle("sb-hidden");
        try { localStorage.setItem(KEY, String(hidden)); } catch (e) {}
      }
      sync();
    });
    narrow.addEventListener("change", sync);
    sync();
  });
})();
