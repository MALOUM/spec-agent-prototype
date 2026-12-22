// Applique le thème avant le premier affichage pour éviter un flash clair/sombre.
(function () {
  try {
    var stored = localStorage.getItem("spec-agent-theme");
    var dark = stored ? stored === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.classList.toggle("dark", dark);
  } catch {
    /* stockage indisponible : thème clair */
  }
})();
