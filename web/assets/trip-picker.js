"use strict";
(() => {
    const T = window.VoyagerTrips, {el, add, link} = window.Voyager;
    const kinds = {place:"Place", stay:"Stay", travel:"Travel", activity:"Activity", food:"Food", note:"Note"};

    T.thumbnail = item => {
        const ref = item.reference;
        const url = ref?.photo?.url || ref?.thumbnail;
        if (!url) return null;
        const img = el("img", "stop-photo");
        Object.assign(img, {alt:"", loading:"lazy", referrerPolicy:"no-referrer"});
        img.onerror = () => img.replaceWith(add(el("span", "entry-icon"), T.icon(item.kind)));
        img.src = url;
        return img;
    };

    T.reference = (container, item) => {
        const ref = item.reference;
        if (!ref) return;
        const info = el("div", "stop-source");
        if (ref.quote) info.append(el("span", "", ref.quote));
        if (ref.source) add(info, link(ref.source, "Source"));
        if (ref.photo) {
            const credit = el("a", "", "Photo credit");
            Object.assign(credit, {href:ref.photo.credit, target:"_blank", rel:"noopener noreferrer"});
            info.append(credit);
        }
        if (info.childElementCount) container.append(info);
    };

    const identity = item => item.kind + ":" + item.title.trim().normalize("NFKC").toLowerCase()
        + (item.kind === "travel" ? ":" + (item.note || "") : "");
    const unique = items => {
        const seen = new Set();
        return items.filter(item => {
            const key = identity(item);
            if (seen.has(key)) return false;
            seen.add(key);
            return true;
        });
    };

    T.pick = ({state, day, choices, suggestion, dock, edit, save}) => {
        const dialog = el("dialog", "trip-dialog picker");
        dialog.setAttribute("aria-label", "Add to trip");
        const header = el("div", "pick-head"), title = el("h2", "", "Add to trip");
        const daySelect = T.choice(choices, day);
        daySelect.setAttribute("aria-label", "Add to day or Ideas");
        const close = T.cross("Close", () => dialog.close());
        add(header, add(el("div"), title, el("p", "hint", state.trip.title)), daySelect, close);

        const sources = el("div", "pick-sources"), searchBar = el("div", "pick-bar");
        const city = T.choice(state.trip.destinations.map(p => [p.name,p.name]), state.trip.destinations[0].name);
        city.setAttribute("aria-label", "Destination");
        const query = T.input("search", "", {placeholder:"Search for a place", maxLength:100, autocomplete:"off"});
        query.setAttribute("aria-label", "Search places");
        const filters = el("div", "pick-filters"), results = el("div", "pick-grid");
        const feedback = el("div", "pick-feedback"), notice = el("div", "notice problem");
        feedback.setAttribute("role", "status");
        notice.setAttribute("role", "alert");
        notice.hidden = true;
        add(searchBar, city, add(el("label", "pick-search"), T.icon("search"), query));
        const chat = dock?.results() || [];
        const ideas = state.items.filter(i => !i.day);
        const pages = ["Search", ...(dock ? ["From chat"] : []), "Ideas", ...(dock ? ["Saved"] : [])];
        let current = suggestion ? "From chat" : "Search", filter = "", remote = [], timer, controller, busy = false;
        const ids = new Map();
        const custom = T.button("Custom", "", () => {
            dialog.close();
            edit(null, daySelect.value);
        });
        const tabs = pages.map(label => T.button(label, "", () => {
            current = label;
            filter = query.value = "";
            update();
        }));
        sources.append(...tabs, custom);
        const normal = s => s.toLowerCase().trim();
        const matches = item => normal(item.title + " " + (item.where || "")).includes(normal(query.value));
        function cards(items, status) {
            const shown = items.filter(item => !filter || filter === item.kind);
            feedback.textContent = status || (shown.length ? "" : "No matches. Try another name or choose Custom.");
            results.replaceChildren(...shown.map(item => {
                const card = el("article", "pick-card"), key = identity(item);
                const existing = state.items.find(i => identity(i) === key && (i.day || !daySelect.value));
                const idea = ideas.find(i => identity(i) === key);
                const move = idea && daySelect.value;
                const label = existing ? "Added" : move ? "Move" : "Add";
                const pick = T.button(label, "pick-add", async () => {
                    if (busy) return;
                    busy = true;
                    dialog.setAttribute("aria-busy", "true");
                    dialog.inert = true;
                    notice.hidden = true;
                    if (!ids.has(key)) ids.set(key, crypto.randomUUID());
                    try {
                        const {kind, title, where, note, reference, date, start, end, end_day} = item;
                        // A result's times belong to its own date only.
                        const times = date && date === daySelect.value ? {start: start || null, end: end || null, end_day: end_day || null} : {};
                        await save({kind, title, where, note, reference, ...times, day:daySelect.value || null}, move ? idea : null, ids.get(key));
                        dialog.close();
                    } catch (error) {
                        notice.replaceChildren(error.message);
                        if (error.action) notice.append(error.action);
                        notice.hidden = false;
                        notice.scrollIntoView({block:"nearest"});
                    } finally {
                        busy = false;
                        dialog.inert = false;
                        dialog.removeAttribute("aria-busy");
                    }
                });
                pick.disabled = !!existing;
                pick.setAttribute("aria-label", label + " " + item.title);
                if (!existing) pick.prepend(T.icon("plus"));
                const media = add(el("div", "pick-media"), T.thumbnail(item) || T.icon(item.kind), pick);
                const name = el("h3", "", item.title);
                const metadata = [kinds[item.kind], item.where, item.rating && "Rating " + item.rating, item.note].filter(Boolean);
                if (existing) metadata.push(existing.day ? "On " + T.show(existing.day, {month:"short",day:"numeric"}) : "In Ideas");
                add(card, media, name, el("p", "hint", metadata.join(" · ")));
                T.reference(card, item);
                return card;
            }));
        }

        function render(status) {
            let items;
            if (current === "From chat") items = unique([...(suggestion ? [suggestion] : []), ...chat]).filter(matches);
            else if (current === "Saved") items = dock.saved().filter(matches);
            else if (current === "Ideas") items = ideas.filter(matches);
            else items = unique(remote);
            const types = [...new Set(items.map(item => item.kind))];
            if (!types.includes(filter)) filter = "";
            filters.replaceChildren(...["", ...types].map(kind => {
                const button = T.button(kinds[kind] || "All", "", () => { filter = kind; render(status); });
                button.setAttribute("aria-pressed", String(kind === filter));
                return button;
            }));
            filters.hidden = types.length < 2;
            cards(items, status || (!items.length && !query.value && {
                Ideas:"No ideas yet. Save a place to Ideas before choosing a day.",
                Saved:"Save a destination in Discover to see it here.",
                "From chat":"Ask Voyager for places, flights or hotels to see them here."
            }[current]));
        }

        function update() {
            clearTimeout(timer);
            controller?.abort();
            remote = [];
            tabs.forEach(button => button.setAttribute("aria-pressed", String(button.textContent === current)));
            city.hidden = current !== "Search";
            query.placeholder = current === "Search" ? "Search for a place" : "Filter by name";
            if (current !== "Search") return render();
            const request = controller = new AbortController();
            render("Finding places in " + city.value + "…");
            timer = setTimeout(async () => {
                try {
                    const data = await T.call("POST", "/trips/explore", {destination:city.value, query:query.value}, request.signal);
                    if (request.signal.aborted) return;
                    remote = data;
                    render();
                } catch (error) {
                    if (!request.signal.aborted) render(error.message);
                }
            }, query.value ? 400 : 0);
        }
        query.oninput = city.onchange = update;
        daySelect.onchange = () => render();
        dialog.oncancel = event => { if (busy) event.preventDefault(); };
        dialog.onclose = () => { clearTimeout(timer); controller?.abort(); dialog.remove(); };
        add(dialog, header, sources, searchBar, filters, notice, feedback, results);
        T.root().querySelector(".plan-main").append(dialog);
        dialog.showModal();
        update();
        if (suggestion || matchMedia("(pointer: coarse)").matches) daySelect.focus();
        else query.focus();
    };
})();
