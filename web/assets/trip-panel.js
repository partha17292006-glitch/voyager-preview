"use strict";
// The conversation owns its results. Only a traveler action copies one to My Trips.
const tripPanel = (() => {
    const T = window.VoyagerTrips, {el, add, stored, store} = window.Voyager;
    const host = document.getElementById("trip-panel"), toggle = document.getElementById("open-planner");
    const shell = host.closest(".app");
    const narrow = matchMedia("(max-width: 900px)");
    let root, editor, selected, heading, full, intro, thread, opening = 0;
    const key = () => "voyager-planner-" + accountId + "-" + activeTrip().id;

    function fromOption(o) {
        if (o.legs) {
            const parts = o.legs.map(leg => leg.mode + " · " + leg.start_name + " → " + leg.end_name + " · " + localTime(leg.start) + " – " + localTime(leg.end));
            return {kind: "travel", title: o.kind + " journey", date: o.start.slice(0, 10), end_day: o.end.slice(0, 10),
                start: o.start.slice(11,16), end: o.end.slice(11,16), note: parts.join("\n").slice(0,2000),
                reference: {quote: o.low == null || o.high == null ? "" : "INR " + o.low + " – " + o.high}};
        }
        const flight = o.kind === "flight";
        const kind = flight ? "travel" : o.kind === "hotel" ? "stay" : "place";
        const title = [o.title, flight && o.numbers?.join(" / ")].filter(Boolean).join(" · ").slice(0, 200);
        const source = [o.media?.website_url, o.source_url, o.media?.source_url, o.media?.maps_url]
            .map(url => PlaceView.safe(url)).find(Boolean);
        const thumbnail = o.media?.photos?.map(p => PlaceView.safe(p?.thumbnail, true)).find(Boolean);
        const quote = [optionPrice(o), o.quoted_at && "Quoted " + shortDate(o.quoted_at)].filter(Boolean).join(" · ").slice(0, 180);
        const note = flight && o.departure ? [localTime(o.departure), o.arrival && localTime(o.arrival)].filter(Boolean).join(" → ") : "";
        const reference = {source, thumbnail, quote, option_id: o.id, coordinates: o.coordinates || undefined,
            quoted_at: o.quoted_at || undefined, photo: o.kind === "activity" ? o.photo || undefined : undefined};
        if (typeof o.price === "number" && o.price >= 0 && /^[A-Z]{3}$/.test(o.currency || "")) {
            reference.price_minor = Math.round(o.price * 100); reference.currency = o.currency;
        }
        return {title, kind, note, reference, rating: o.rating,
            date: flight ? o.departure?.slice(0, 10) : null,
            start: flight ? o.departure?.slice(11, 16) : null,
            end: flight ? o.arrival?.slice(11, 16) : null,
            end_day: flight && o.arrival?.slice(0, 10) !== o.departure?.slice(0, 10) ? o.arrival?.slice(0, 10) : null};
    }

    const dock = {
        named(trip) {
            const name = trip.title;
            heading.textContent = name;
            heading.title = name + " · Switch trip";
            intro.querySelector("h2").textContent = name;
            const places = trip.destinations.map(d => d.name).join(" and ");
            const details = places + " for " + T.people(trip) + " from " + T.range(trip.start, trip.end);
            const actions = intro.querySelector("div");
            actions.replaceChildren(...[
                ["Find things to do", "Suggest places to visit in "],
                ["Find stays", "Suggest hotels in "]
            ].map(([label, prompt]) => T.button(label, "", () => {
                const field = elements.prompt;
                if (!field.value.trim()) {
                    field.value = prompt + details + ".";
                    field.dispatchEvent(new Event("input", {bubbles:true}));
                }
                field.focus();
            })));
        },
        results() {
            return activeTrip().messages.slice().reverse().flatMap(m => (m.sections || [])
                .flatMap(s => (s.options || []).map(fromOption)));
        },
        saved() {
            const ids = readLibrary().destinations || [];
            return places.filter(p => ids.includes(p.id)).map(p => ({
                title: p.name, kind: "place", where: p.country,
                reference: p.photo.startsWith("/assets/places/") ? {photo: {url: p.photo, credit: "/assets/places/credits.html"}} : null
            }));
        }
    };

    function build() {
        // Keep the standalone form styles and IDs separate from chat and the existing Trip details form.
        root = host.attachShadow({mode: "open"});
        for (const name of ["styles", "plan", "trips", "trip-dock"]) {
            const css = el("link");
            Object.assign(css, {rel: "stylesheet", href: "/assets/" + name + ".css"});
            root.append(css);
        }
        const bar = el("header", "dock-bar");
        heading = el("span", "", "Choose a trip");
        const choose = T.button("", "switch-trip", () => chooseTrip());
        add(choose, T.icon("bag"), heading, T.icon("down"));
        choose.setAttribute("aria-label", "Switch trip");
        full = el("a", "standalone", "Full trip");
        full.hidden = true;
        const close = T.cross("Back to chat", () => { hide(); elements.prompt.focus(); });
        close.title = "Back to chat";
        add(bar, choose, full, close);
        const main = el("div", "plan-main"), problem = el("div", "notice problem"), toast = el("div", "toast");
        Object.assign(problem, {id:"problem", hidden:true});
        problem.setAttribute("role", "alert");
        main.dataset.view = "trip";
        const trip = el("div");
        trip.id = "trip";
        toast.id = "toast";
        toast.setAttribute("role", "status");
        add(root, bar, add(main, problem, trip), toast);
    }

    function mobile() {
        if (host.hidden) return;
        workspace.inert = narrow.matches;
        if (narrow.matches) root.querySelector(".switch-trip").focus();
    }

    function hide() {
        if (host.hidden) return;
        opening++;
        host.hidden = true;
        shell.classList.remove("planning");
        toggle.setAttribute("aria-expanded", "false");
        workspace.inert = false;
        intro.hidden = true;
        if (location.hash.startsWith("#trip=")) history.replaceState(null, "", location.pathname + location.search);
    }

    function show() {
        if (!root) build();
        if (!document.getElementById("flow-panel").hidden) document.getElementById("flow-close").click();
        if (!fullChat) {
            setFullChat(true);
            openChat(false);
            render("keep");
        }
        host.hidden = false;
        shell.classList.add("planning");
        toggle.setAttribute("aria-expanded", "true");
        intro.hidden = !!activeTrip().messages.length;
        mobile();
    }

    async function open(id, option) {
        if (!id) return chooseTrip(option);
        if (selected !== id && editor && !editor.canLeave()) {
            show();
            T.problem("Your notes are still saving. Please finish saving them before switching trips.");
            return;
        }
        show();
        const token = ++opening;
        if (!editor || selected !== id) {
            if (selected !== id) window.assistantUI?.clearTrip();
            editor?.dispose();
            selected = id;
            full.hidden = true;
            T.problem("");
            heading.textContent = "Opening trip…";
            root.getElementById("trip").textContent = "Loading your itinerary…";
            editor = window.mountTrip(id, dock);
        }
        const loaded = await editor.ready;
        if (token !== opening) return;
        if (!loaded) {
            store(key(), "");
            editor.dispose();
            editor = selected = null;
            heading.textContent = "Choose another trip";
            return;
        }
        full.href = "/trips/" + id;
        full.hidden = false;
        store(key(), id);
        history.replaceState(null, "", "#trip=" + id);
        if (option) editor.pick(option.date || "", option);
    }

    async function chooseTrip(option) {
        const returnToChat = host.hidden;
        show();
        const dialog = el("dialog", "trip-dialog trip-choice");
        dialog.setAttribute("aria-label", "Choose a trip");
        const list = el("div", "choice-list", "Loading trips…");
        const close = () => { dialog.close(); if (returnToChat || !editor) hide(); };
        dialog.oncancel = close;
        dialog.onclose = () => dialog.remove();
        const create = T.button("Create a trip", "primary", () => {
            dialog.close();
            T.create(id => open(id, option));
        });
        create.prepend(T.icon("plus"));
        add(dialog, T.cross("Close", close), el("h2", "", "Choose a trip"), list, create);
        root.querySelector(".plan-main").append(dialog);
        dialog.showModal();
        try {
            const trips = await T.call("GET", "/trips");
            list.replaceChildren(...trips.map(t => {
                const row = T.button("", "choose-row", () => { dialog.close(); open(t.id, option); });
                return add(row, T.photo(t.destinations.find(p => p.photo), 120),
                    add(el("span"), el("strong", "", t.title), el("small", "", T.range(t.start, t.end, "short"))), T.icon("right"));
            }));
            if (!trips.length) list.textContent = "Create your first trip to start saving suggestions.";
        } catch (err) { list.textContent = err.message; }
    }

    function setupDivider() {
        const handle = document.getElementById("trip-divider");
        const preference = "voyager-trip-width";
        const saved = Number(stored(preference));
        if (saved > 0) shell.style.setProperty("--trip-width", saved + "px");
        const width = () => Math.round(host.getBoundingClientRect().width);
        const report = () => {
            if (host.hidden || narrow.matches) return;
            handle.setAttribute("aria-valuemin", "374");
            handle.setAttribute("aria-valuemax", String(innerWidth - workspace.offsetLeft - 420));
            handle.setAttribute("aria-valuenow", String(width()));
        };
        const observer = new ResizeObserver(report);
        observer.observe(host);
        observer.observe(workspace);
        const resize = px => shell.style.setProperty("--trip-width", Math.round(px) + "px");
        const finish = () => {
            handle.onpointermove = null;
            const actual = width();
            if (actual && !narrow.matches) {
                resize(actual);
                store(preference, actual);
            }
            shell.classList.remove("resizing-trip");
        };
        handle.onpointerdown = event => {
            if (event.button !== 0 || !event.isPrimary) return;
            event.preventDefault();
            handle.setPointerCapture(event.pointerId);
            shell.classList.add("resizing-trip");
            const start = width();
            handle.onpointermove = move => resize(start + event.clientX - move.clientX);
        };
        handle.onlostpointercapture = finish;
        handle.ondblclick = () => {
            shell.style.removeProperty("--trip-width");
            store(preference, "");
        };
        handle.onkeydown = event => {
            const next = {ArrowLeft: width() + 16, ArrowRight: width() - 16, Home: 0, End: innerWidth}[event.key];
            if (next === undefined) return;
            event.preventDefault();
            shell.classList.add("resizing-trip");
            resize(next);
            finish();
        };
    }

    function setup() {
        if (!accountId) return;
        setupDivider();
        intro = el("section", "planner-welcome content-width");
        add(intro, el("span", "kicker", "Voyager trip chat"), el("h2", "", "Plan with Voyager"), el("p", "", "Ask about places, stays or flights. Add the suggestions you like to your trip."), el("div"));
        intro.hidden = true;
        elements["conversation-scroll"].append(intro);
        toggle.onclick = () => host.hidden ? open(stored(key())) : hide();
        narrow.addEventListener("change", mobile);
        new MutationObserver(() => {
            if (!document.getElementById("flow-panel").hidden) hide();
        }).observe(document.getElementById("flow-panel"), {attributes:true, attributeFilter:["hidden"]});
        const id = new URLSearchParams(location.hash.slice(1)).get("trip");
        if (id && /^[a-f0-9-]{36}$/i.test(id)) queueMicrotask(() => open(id));
    }

    function sync(trip) {
        if (!accountId) return;
        if (!fullChat || thread !== trip.id) hide();
        thread = trip.id;
        const next = document.getElementById(fullChat ? "edit-trip" : "chat-expand");
        if (toggle.nextElementSibling !== next) next.before(toggle);
        toggle.hidden = false;
        intro.hidden = host.hidden || !!trip.messages.length;
    }

    function button(option) {
        const node = action("Add to trip", () => open(stored(key()), fromOption(option)));
        node.classList.add("save-to-trip");
        node.prepend(glyph("plus"));
        return node;
    }
    return {setup, sync, button, reload: () => editor?.reload()};
})();
