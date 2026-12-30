"use strict";
// Only explicit traveler selections enter a request; no trip contents are stored here.
window.assistantUI = (() => {
    const enabled = document.documentElement.dataset.assistant === "true";
    let context = null, discussion = null, chip;
    function display() {
        if (!chip) return;
        chip.replaceChildren();
        const label = [context?.label, discussion && "selected search results"].filter(Boolean).join(" · ");
        chip.hidden = !label;
        if (!label) return;
        const text = document.createElement("span"); text.textContent = "Using " + label;
        const remove = document.createElement("button"); remove.type = "button"; remove.textContent = "Remove";
        remove.setAttribute("aria-label", "Remove shared context");
        remove.onclick = () => { context = discussion = null; display(); };
        chip.append(text, remove);
    }
    function clear() { context = discussion = null; display(); }
    function clearTrip() { context = null; display(); }
    function invalidate(id, revision) { if (context && (context.value.trip_id !== id || context.value.revision !== revision)) clearTrip(); }
    /** The chat's own change made this version, so the day stays shared. A focused stop may have moved, so that share ends. */
    function applied(id, revision) {
        if (context?.value.trip_id === id && !context.value.item_id) context.value.revision = revision;
        else clearTrip();
    }
    function attach(value, label) { if (!enabled) return; context = {value, label}; display(); elements.prompt.focus(); }
    function payload() {
        if (!enabled) return {};
        const result = {};
        if (context) result.attachment = context.value;
        if (discussion) { result.discussion = discussion; discussion = null; display(); }
        return result;
    }
    function setup() {
        if (!enabled) return;
        chip = document.createElement("div"); chip.className = "assistant-context content-width"; chip.hidden = true;
        elements.composer.before(chip); display();
        if (location.hash !== "#discuss" || !accountId) return;
        let token;
        try { const key = "voyager-discuss-" + accountId; token = sessionStorage.getItem(key); sessionStorage.removeItem(key); } catch (_) { return; }
        history.replaceState(history.state, "", location.pathname + location.search);
        if (typeof token !== "string" || !token || token.length > 180000) return;
        const fresh = makeTrip(); session.trips.unshift(fresh); activate(fresh); setFullChat(true); openChat(false);
        discussion = token; display(); render("keep"); elements.prompt.focus();
    }
    function renderExtras(body, data, chat) {
        if (!enabled || !data) return;
        for (const note of data.notes || []) if (typeof note === "string") body.append(create("p", "assistant-note", note));
        for (const [name, url] of Object.entries(data.links || {})) {
            if (!safeSource(url)) continue;
            const a = create("a","source-link",name + " ↗");
            a.href = url; a.target = "_blank"; a.rel = "noopener noreferrer"; body.append(a);
        }
        for (const route of data.routes || []) {
            const card = create("section", "assistant-route");
            card.append(create("h3", "", (route.kind || "Route") + (Number.isFinite(route.minutes) ? " · " + route.minutes + " min" : "")));
            const cost = route.low == null || route.high == null ? "Fare unavailable" :
                "₹" + route.low.toLocaleString("en-IN") + (route.high === route.low ? "" : " – ₹" + route.high.toLocaleString("en-IN"));
            card.append(create("p", "assistant-note", cost + (route.sure ? "" : " · Check availability")));
            for (const leg of route.legs || []) {
                const row = create("p", "", [leg.mode, leg.start_name, leg.end_name].filter(Boolean).join(" · ") + (Number.isFinite(leg.minutes) ? " · " + leg.minutes + " min" : ""));
                if (leg.start && leg.end) row.append(" · " + localTime(leg.start) + " – " + localTime(leg.end));
                const link = safeSource(leg.link); if (link) { const a = create("a", "", " Source ↗"); a.href = link; a.target = "_blank"; a.rel = "noopener noreferrer"; row.append(a); }
                card.append(row);
            }
            for (const label of route.labels || []) card.append(create("p", "assistant-note", label));
            if (accountId && route.start && route.end) card.append(tripPanel.button(route));
            body.append(card);
        }
        const p = data.proposal;
        if (!p || !Array.isArray(p.changes) || data._dismissed) return;
        const box = create("section", "assistant-proposal"); box.append(create("h3", "", p.trip_title ? "Review changes to " + p.trip_title : "Review proposed changes"));
        const list = create("ul");
        for (const change of p.changes) {
            const when = [change.day, change.add?.end_day && "until " + change.add.end_day, [change.start, change.end].filter(Boolean).join("–"), change.add?.reference?.quote].filter(Boolean).join(" · ");
            list.append(create("li", "", [change.add ? "Add " + change.title + (change.day ? "" : " to Ideas") : change.day ? "Update " + change.title : "Move " + change.title + " to Ideas", when].filter(Boolean).join(" · ")));
        }
        box.append(list);
        if (p.expires) { const expiry = new Date(typeof p.expires === "number" ? p.expires * 1000 : p.expires); if (!Number.isNaN(expiry.getTime())) box.append(create("p", "assistant-note", "Expires " + expiry.toLocaleString())); }
        const status = create("p", "assistant-proposal-status", data._status || "Nothing has been saved yet."); status.setAttribute("role", "status");
        const button = action(data._applied ? "Undo" : "Apply", async () => {
            button.disabled = true;
            try {
                const undo = !!data._applied;
                const response = await voyagerFetch("/api/trips/" + encodeURIComponent(p.trip_id) + "/assistant/" + (undo ? "undo" : "apply"), {
                    method: "POST", body: JSON.stringify({thread_id: chat.id, turn_id: p.turn_id, revision: undo ? data._revision : p.revision})
                });
                const result = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : (response.status === 409 ? "This trip changed. Review a new proposal before applying." : "Could not save this change."));
                data._revision = result.revision; data._applied = !(result.undone ?? undo); data._status = data._applied ? "Change applied." : "Change undone.";
                if (!data._applied) data._finished = true;
                applied(p.trip_id, result.revision);
                try { await tripPanel.reload(); } catch (_) { data._status += " Reload the trip to see the latest version."; }
                render("keep");
            } catch (error) { status.textContent = error.message; button.disabled = false; }
        });
        button.classList.add("assistant-apply"); button.disabled = !!data._finished;
        box.append(status, button);
        if (!data._applied && !data._finished) {
            box.append(action("Edit", () => {
                elements.prompt.focus();
                status.textContent = "Tell me what to change in this preview.";
            }), action("Dismiss", () => { data._dismissed = true; box.remove(); }));
        }
        body.append(box);
    }
    return {setup, attach, payload, clear, clearTrip, invalidate, render: renderExtras};
})();
