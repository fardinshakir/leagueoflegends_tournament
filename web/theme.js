// Sets the theme before the page paints: the saved choice, otherwise dark.
(function () {
  var theme = "dark";
  try { theme = localStorage.getItem("theme") || "dark"; } catch (e) {}
  document.documentElement.dataset.theme = theme;
})();
