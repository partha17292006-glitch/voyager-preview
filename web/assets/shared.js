"use strict";
// Small helpers used by the form pages. Load this before the page's own script.
window.Voyager = (() => {
    const accountId = document.documentElement.dataset.account;

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined && text !== null) node.textContent = text;
        return node;
    }

    function add(parent, ...children) {
        parent.append(...children.filter(Boolean));
        return parent;
    }

    // ---- Who is asking -------------------------------------------------------------------

    function newToken() {
        const bytes = crypto.getRandomValues(new Uint8Array(32));
        return btoa(String.fromCharCode(...bytes)).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
    }

    const stored = key => { try { return sessionStorage.getItem(key); } catch { return null; } };
    const store = (key, value) => { try { sessionStorage.setItem(key, value); } catch { /* private mode */ } };

    function sessionToken() {
        let token = stored("voyager-plan-token");
        if (!token) {
            try { token = JSON.parse(stored("voyager-session-v1"))?.token; } catch { /* unreadable chat session */ }
            token ||= newToken();
            store("voyager-plan-token", token);
        }
        return token;
    }

    const token = accountId ? null : sessionToken();

    function api(path, body, signal) {
        const headers = {"Content-Type": "application/json"};
        if (accountId) {
            headers["X-Voyager"] = "1";
            headers["X-Voyager-Account"] = accountId;
        } else headers.Authorization = "Bearer " + token;
        const options = {headers, signal};
        if (body !== undefined) Object.assign(options, {method: "POST", body: JSON.stringify(body)});
        return fetch(path, options);
    }

    function discuss(token) {
        if (!accountId || typeof token !== "string" || !token) return null;
        const button = el("button", "secondary", "Discuss in chat");
        button.type = "button";
        const status = el("span", "hint");
        status.setAttribute("role", "status");
        button.addEventListener("click", () => {
            const consent = "Share these results with chat? This includes displayed prices, dates, times, public place details and traveler information used for the search. Facts discussed may remain in your chat history.";
            if (!window.confirm(consent)) return;
            try {
                sessionStorage.setItem("voyager-discuss-" + accountId, token);
            } catch {
                status.textContent = "This browser could not share the results with chat.";
                return;
            }
            location.assign("/#discuss");
        });
        return add(el("div"), button, status);
    }

    // ---- Money, dates and links ----------------------------------------------------------

    // The same text as trip_agent.form.rupees: two decimals only when there are paise.
    function rupees(minor) {
        return "₹" + (minor / 100).toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2}).replace(/\.00$/, "");
    }

    // Flight and visit times are local, so they are shown as written, with no time zone change.
    function localDate(text) {
        const [, y, m, d, hour, minute] = /^(\d{4})-(\d\d)-(\d\d)(?:T(\d\d):(\d\d))?/.exec(text) || [];
        return y ? new Date(Date.UTC(y, m - 1, d, hour || 0, minute || 0)) : null;
    }

    function when(text, time = true) {
        const date = localDate(text || "");
        if (!date) return "";
        const options = {weekday: "short", day: "numeric", month: "short", timeZone: "UTC"};
        if (time) Object.assign(options, {hour: "2-digit", minute: "2-digit", hourCycle: "h23"});
        return date.toLocaleString("en-GB", options);
    }

    function link(url, text) {
        let parsed;
        try { parsed = new URL(url); } catch { return null; }
        if (!["http:", "https:"].includes(parsed.protocol)) return null;
        const node = el("a", "source-link", text);
        Object.assign(node, {href: parsed.href, target: "_blank", rel: "noopener noreferrer"});
        return node;
    }

    // Mirror the visible fields only. Searching and validation stay with each planner.
    function searchSummary(form) {
        const fields = form.elements;
        const place = fields.place ? fields.place.value.trim() || "Where to?"
            : [fields.from.value.trim() || "From", fields.to.value.trim() || "To"].join(" → ");
        const dates = [...form.querySelectorAll('.trip-grid input[type="date"]')];
        const parts = [place];
        if (dates.every(input => input.value)) {
            const days = new Set(dates.map(input => input.value));
            parts.push([...days].map(day => when(day, false)).join(" – "));
        }
        if (fields.pace) parts.push(fields.pace.selectedOptions[0].label);
        if (fields.adults?.value && fields.adults.validity.valid) {
            const count = Number(fields.adults.value) + Number(fields.child_count.value);
            parts.push(count + (count === 1 ? " traveler" : " travelers"));
        }
        const line = form.querySelector("#trip-line");
        line.textContent = parts.join(" · ");
        line.title = line.textContent;
    }

    return {accountId, el, add, api, stored, store, rupees, localDate, when, link, searchSummary, discuss};
})();
