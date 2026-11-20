// Theme of the platform frame (fidonis-brand: 2): the stored choice of the
// other services, else the system preference. Loaded as a file, not inline,
// so the content security policy needs no exception.
(function () {
  var stored = null;
  try { stored = localStorage.getItem("papaia-theme"); } catch (e) {}
  var theme = stored === "fidonis-light" || stored === "fidonis-dark"
    ? stored
    : (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
        ? "fidonis-dark" : "fidonis-light");
  document.documentElement.setAttribute("data-theme", theme);
})();
