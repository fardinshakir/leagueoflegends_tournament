// Sets the theme before the page paints: the saved choice, otherwise light.
(function () {
  var theme = "light";
  try { theme = localStorage.getItem("theme") || "light"; } catch (e) {}
  document.documentElement.dataset.theme = theme;
})();
