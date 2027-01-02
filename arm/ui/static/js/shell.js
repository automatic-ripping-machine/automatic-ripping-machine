/*jshint esversion: 6 */
/*global $:false */
/**
 * Page shell: theme toggle, small-screen menu, and helpers shared by every page.
 */

/**
 * Kept for older templates that still call it. The app bar now marks the
 * current section on the server, so this only adds the class if asked.
 * @param {String} tab  suffix of the nav item id, e.g. "home" for #navhome
 */
function activeTab(tab) {
    const el = document.getElementById("nav" + tab);
    if (el) {
        el.classList.add("active");
    }
}

/**
 * Escape text before it goes into HTML built in JavaScript.
 * Job titles and log names come from discs and metadata services.
 * @param value anything
 * @returns {string}
 */
function escapeHtml(value) {
    return String(value === undefined || value === null ? "" : value)
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;")
        .replaceAll("'", "&#39;");
}

(function () {
    function isDark() {
        return document.documentElement.getAttribute("data-theme") === "dark";
    }

    function labelToggle(btn) {
        btn.setAttribute("aria-label", isDark() ? "Switch to light theme" : "Switch to dark theme");
    }

    document.addEventListener("DOMContentLoaded", function () {
        const toggle = document.getElementById("themeToggle");
        if (toggle) {
            labelToggle(toggle);
            toggle.addEventListener("click", function () {
                if (isDark()) {
                    document.documentElement.removeAttribute("data-theme");
                    localStorage.setItem("darkSwitch", "light");
                } else {
                    document.documentElement.setAttribute("data-theme", "dark");
                    localStorage.setItem("darkSwitch", "dark");
                }
                labelToggle(toggle);
            });
        }

        const menuBtn = document.querySelector(".nav-toggle");
        const menu = document.getElementById("appnav");
        if (menuBtn && menu) {
            menuBtn.addEventListener("click", function () {
                const open = menu.classList.toggle("open");
                menuBtn.setAttribute("aria-expanded", open ? "true" : "false");
                menuBtn.setAttribute("aria-label", open ? "Hide menu" : "Show menu");
            });
        }
    });
})();
