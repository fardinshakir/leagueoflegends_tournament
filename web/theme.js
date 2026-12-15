// Sets the theme before the page paints: the saved choice, otherwise the operating system's setting.
(function () {
  var theme = "light";
  try { theme = localStorage.getItem("theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"); } catch (e) {}
  document.documentElement.dataset.theme = theme;
})();
