"use strict";
// Theme and sidebar layout. Loaded in <head> without defer, so saved choices apply before the page draws.
(() => {
    const root = document.documentElement;
    const THEME = "voyager-theme", WIDTH = "voyager-rail-width", FOLDED = "voyager-rail-folded";
    const MIN = 200, MAX = 400, STEP = 16;
    const read = key => { try { return localStorage.getItem(key); } catch { return null; } };
    const write = (key, value) => {
        try { value == null ? localStorage.removeItem(key) : localStorage.setItem(key, String(value)); } catch { /* private mode */ }
    };
    const systemDark = matchMedia("(prefers-color-scheme: dark)");
    const desktop = matchMedia("(min-width: 801px)");
    const theme = () => read(THEME) || (systemDark.matches ? "dark" : "light");

    function applyTheme() {
        root.dataset.theme = theme();
        const meta = document.querySelector('meta[name="theme-color"]');
        if (meta) {
            meta.dataset.light ??= meta.content;
            meta.content = root.dataset.theme === "dark" ? "#141414" : meta.dataset.light;
        }
        const button = document.getElementById("theme-toggle");
        if (button) {
            const dark = root.dataset.theme === "dark";
            button.setAttribute("aria-pressed", String(dark));
            button.setAttribute("aria-label", "Dark mode");
            button.title = dark ? "Switch to light mode" : "Switch to dark mode";
        }
    }

    const clamp = px => Math.round(Math.min(MAX, Math.max(MIN, px)));
    function applyWidth(px) {
        if (px == null) {
            delete root.dataset.railWidth;
            root.style.removeProperty("--rail-width");
        } else {
            root.dataset.railWidth = "";
            root.style.setProperty("--rail-width", clamp(px) + "px");
        }
    }
    const saved = Number(read(WIDTH));
    applyWidth(saved ? saved : null);
    if (read(FOLDED) === "1") root.dataset.rail = "folded";
    root.classList.add("rail-still");  // No slide animation while the page first draws.
    applyTheme();
    systemDark.addEventListener("change", () => { if (!read(THEME)) applyTheme(); });

    function setFolded(folded) {
        const toggle = document.getElementById("rail-toggle"), sidebar = document.getElementById("sidebar");
        if (folded) root.dataset.rail = "folded";
        else delete root.dataset.rail;
        write(FOLDED, folded ? "1" : null);
        if (toggle) {
            toggle.setAttribute("aria-expanded", String(!folded));
            toggle.setAttribute("aria-label", folded ? "Expand sidebar" : "Collapse sidebar");
            toggle.title = (folded ? "Expand sidebar" : "Collapse sidebar") + " (Ctrl+B)";
        }
        if (folded && sidebar?.contains(document.activeElement)) toggle?.focus();
    }

    function resizer(sidebar) {
        const handle = document.createElement("div");
        handle.className = "rail-resizer";
        handle.tabIndex = 0;
        handle.title = "Drag to resize. Double-click to reset.";
        for (const [k, v] of Object.entries({role:"separator", "aria-orientation":"vertical", "aria-label":"Resize sidebar",
                                             "aria-controls":"sidebar", "aria-valuemin":MIN, "aria-valuemax":MAX})) {
            handle.setAttribute(k, v);
        }
        const report = () => handle.setAttribute("aria-valuenow", String(Math.round(sidebar.getBoundingClientRect().width)));
        const set = px => { applyWidth(px); write(WIDTH, clamp(px)); report(); };
        handle.addEventListener("pointerdown", event => {
            if (event.button !== 0) return;
            event.preventDefault();
            handle.setPointerCapture(event.pointerId);
            root.classList.add("rail-dragging");
            const left = sidebar.getBoundingClientRect().left;
            const move = e => { applyWidth(e.clientX - left); report(); };
            const stop = () => {
                root.classList.remove("rail-dragging");
                handle.removeEventListener("pointermove", move);
                write(WIDTH, clamp(sidebar.getBoundingClientRect().width));
            };
            handle.addEventListener("pointermove", move);
            handle.addEventListener("pointerup", stop, {once:true});
            handle.addEventListener("pointercancel", stop, {once:true});
        });
        handle.addEventListener("dblclick", () => { applyWidth(null); write(WIDTH, null); report(); });
        handle.addEventListener("keydown", event => {
            const width = sidebar.getBoundingClientRect().width;
            const next = {ArrowLeft: width - STEP, ArrowRight: width + STEP, Home: MIN, End: MAX}[event.key];
            if (next === undefined) return;
            event.preventDefault();
            set(next);
        });
        sidebar.append(handle);
        report();
    }

    document.addEventListener("DOMContentLoaded", () => {
        applyTheme();
        document.getElementById("theme-toggle")?.addEventListener("click", () => {
            const next = root.dataset.theme === "dark" ? "light" : "dark";
            // Matching the system again returns control to it, so a later system change is followed.
            write(THEME, next === (systemDark.matches ? "dark" : "light") ? null : next);
            root.dataset.theme = next;
            applyTheme();
        });
        const toggle = document.getElementById("rail-toggle"), sidebar = document.getElementById("sidebar");
        if (toggle && sidebar) {
            setFolded(root.dataset.rail === "folded");
            toggle.addEventListener("click", () => setFolded(root.dataset.rail !== "folded"));
            document.addEventListener("keydown", event => {
                if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey &&
                    event.key.toLowerCase() === "b" && desktop.matches) {
                    event.preventDefault();
                    setFolded(root.dataset.rail !== "folded");
                }
            });
            resizer(sidebar);
        }
        requestAnimationFrame(() => requestAnimationFrame(() => root.classList.remove("rail-still")));
    });
})();
