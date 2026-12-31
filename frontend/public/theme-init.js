// Applies the saved theme before first paint. A separate file because the content security
// policy forbids inline scripts.
(function () {
  try {
    var saved = localStorage.getItem("soc.theme");
    var dark = saved ? saved === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.dataset.theme = dark ? "dark" : "light";
  } catch (e) {
    document.documentElement.dataset.theme = "light";
  }
})();
