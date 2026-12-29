// Light / dark theme for every DiagnoSure page.
// Loaded in <head> (not deferred) so the saved theme is applied before the page
// paints, which avoids a white flash when dark mode is on.
(function () {
    var KEY = "diagnosureTheme";

    function apply(theme) {
        if (theme === "dark") {
            document.documentElement.setAttribute("data-theme", "dark");
        } else {
            document.documentElement.removeAttribute("data-theme");
        }
    }

    window.getTheme = function () {
        return localStorage.getItem(KEY) === "dark" ? "dark" : "light";
    };

    window.setTheme = function (theme) {
        localStorage.setItem(KEY, theme === "dark" ? "dark" : "light");
        apply(window.getTheme());
    };

    apply(window.getTheme());

    // Keep other open tabs in step when the setting changes.
    window.addEventListener("storage", function (event) {
        if (event.key === KEY) apply(window.getTheme());
    });
})();
