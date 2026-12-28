"use strict";
// My trips: the list, and what the trip page shares with it.
window.VoyagerTrips = (() => {
    const {el, add, accountId} = window.Voyager;
    const LOST = "Voyager could not be reached. Check your internet and try again.";

    /** The answer, or an Error whose `status` says why not. */
    async function call(method, path, body, signal) {
        let response;
        try {
            response = await fetch("/api" + path, {method, signal, headers: {
                "Content-Type": "application/json", "X-Voyager": "1", "X-Voyager-Account": accountId
            }, body: body && JSON.stringify(body)});
        } catch { throw Object.assign(new Error(LOST), {status: 0}); }
        const answer = await response.json().catch(() => ({}));
        if (response.ok) return answer;
        const detail = answer.detail;
        const words = Array.isArray(detail) ? detail[0]?.msg?.replace(/^Value error, /, "") : detail;
        throw Object.assign(new Error(words || "This could not be saved. Please try again."), {status: response.status});
    }

    // ---- Dates. Calendar days only, so no time zone can move them ----------------------------

    const date = text => new Date(text + "T00:00:00Z");
    const show = (text, options) => date(text).toLocaleDateString("en-GB", {timeZone: "UTC", ...options});
    const nextDay = (text, days) => new Date(+date(text) + days * 86400000).toISOString().slice(0, 10);
    const between = (start, end) => Math.round((date(end) - date(start)) / 86400000);

    function today() {
        const now = new Date();
        return new Date(Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())).toISOString().slice(0, 10);
    }

    function range(start, end, month = "long") {
        const last = {day: "numeric", month, year: "numeric"};
        if (start === end) return show(start, last);
        const first = {day: "numeric"};
        if (start.slice(0, 7) !== end.slice(0, 7)) first.month = month;
        if (start.slice(0, 4) !== end.slice(0, 4)) first.year = "numeric";
        return `${show(start, first)} to ${show(end, last)}`;
    }

    const counted = (count, word, many = word + "s") => `${count} ${count === 1 ? word : many}`;

    function people(trip) {
        const children = trip.child_ages.length;
        return counted(trip.adults, "adult") + (children ? ` and ${counted(children, "child", "children")}` : "");
    }

    // ---- Small drawings ----------------------------------------------------------------------

    const DRAWN = {
        search: "M17 17l4 4M19 10.5a8.5 8.5 0 1 1-17 0 8.5 8.5 0 1 1 17 0",
        chat: "M21 11a9 9 0 0 1-13 8l-5 2 1-5A9 9 0 1 1 21 11ZM8 10h8m-8 4h5",
        trash: "M3 6h18M9 6V3h6v3M5 6l1 13q0 2 2 2h8q2 0 2-2l1-13M10 10v7m4-7v7",
        calendar: "M5 5h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V7q0-2 2-2ZM7 3v4m10-4v4M3 10h18M8 14h1m3 0h1m3 0h.1M8 17h1m3 0h1",
        people: "M14 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM2 20q0-5 8-5t8 5M17 4a4 4 0 0 1 0 8m2 3q3 1 3 5",
        itinerary: "M8 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0ZM8 6h9a3 3 0 0 1 0 6H7a3 3 0 0 0 0 6h9m5 0a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0Z",
        ideas: "M5 21V5q0-2 2-2h10q2 0 2 2v16l-7-5z",
        right: "m9 6 6 6-6 6",
        pin: "M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0ZM15 10a3 3 0 1 1-6 0 3 3 0 0 1 6 0", plus: "M12 5v14M5 12h14",
        close: "M6 6l12 12M18 6 6 18", down: "M6 9l6 6 6-6",
        bag: "M9 6V4h6v2M5 6h14a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1M12 10v6M9 13h6",
        place: "M3 20h18M5 20V10M9.5 20V10M14.5 20V10M19 20V10M3 10l9-6 9 6z",
        food: "M7 3v7a2.5 2.5 0 0 1-5 0V3M4.5 3v18M20 14V3q-5 3-4 11zM20 14v7", stay: "M3 19v-6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v6M3 16h18M5 11V6q0-2 2-2h10q2 0 2 2v5",
        travel: "M6 17V6q0-3 6-3t6 3v11zM6 11h12M9 17l-2 4M15 17l2 4M9 14h.1M15 14h.1",
        activity: "M12 3l2.6 5.6 6 .7-4.5 4.1 1.2 6L12 16.4 6.7 19.4l1.2-6L3.4 9.3l6-.7z",
        note: "M6 3h9l4 4v14H6zM9 11h7M9 15h7"
    };
    function icon(name) {
        const space = "http://www.w3.org/2000/svg", svg = document.createElementNS(space, "svg"), line = document.createElementNS(space, "path");
        svg.setAttribute("viewBox", "0 0 24 24");
        svg.setAttribute("class", "icon");
        svg.setAttribute("aria-hidden", "true");
        line.setAttribute("d", DRAWN[name]);
        svg.append(line);
        return svg;
    }

    /** A place's photo at about the width needed. Wikimedia serves the same picture in fixed sizes. */
    function photo(place, width, words = "") {
        const box = el("span", "photo"), url = place?.photo?.url;
        if (!url) { box.append(icon("pin")); return box; }
        const picture = el("img");
        Object.assign(picture, {alt: words, decoding: "async", referrerPolicy: "no-referrer",
            src: url.replace("/960px-", `/${width}px-`)});
        picture.onerror = () => picture.replaceWith(icon("pin"));
        box.append(picture);
        return box;
    }

    const root = () => document.getElementById("trip-panel")?.shadowRoot || document;

    // ---- Forms in a dialog -------------------------------------------------------------------

    let made = 0;
    function field(words, control, hint) {
        control.id ||= "field-" + ++made;
        const box = el("div", "field"), label = el("label", "", words);
        label.htmlFor = control.id;
        add(box, label, control);
        if (hint) {
            const note = el("p", "hint", hint);
            note.id = control.id + "-hint";
            control.setAttribute("aria-describedby", note.id);
            box.append(note);
        }
        return box;
    }

    function input(type, value, more = {}) {
        const node = el(type === "textarea" ? "textarea" : "input");
        if (type !== "textarea") node.type = type;
        Object.assign(node, more);
        node.value = value ?? "";
        return node;
    }

    function choice(options, value) {
        const node = el("select");
        for (const [key, words] of options) node.append(new Option(words, key, false, key === String(value ?? "")));
        return node;
    }

    function button(words, kind, act) {
        const node = el("button", kind, words);
        node.type = "button";
        node.onclick = act;
        return node;
    }

    function cross(words, act) {
        const node = button("", "cross", act);
        node.setAttribute("aria-label", words);
        node.append(icon("close"));
        return node;
    }

    /** Ask in a dialog. `save` may throw: then the dialog stays open with everything that was typed. */
    function ask(title, parts, words, save, {extra, kind, top} = {}) {
        const dialog = el("dialog", "trip-dialog " + (kind || "")), form = el("form"), heading = el("h2", "", title);
        const problem = el("div", "notice problem"), go = el("button", "primary", words);
        heading.id = "dialog-" + ++made;
        dialog.setAttribute("aria-labelledby", heading.id);
        problem.setAttribute("role", "alert");
        problem.hidden = true;
        go.type = "submit";
        form.noValidate = true;
        const actions = el("div", "dialog-actions");
        add(actions, extra, go);
        add(form, cross("Close", () => dialog.close()), top, heading, ...parts, problem, actions);
        form.onsubmit = async event => {
            event.preventDefault();
            if (go.disabled) return;
            go.disabled = true;
            problem.hidden = true;
            try {
                if (await save() !== false) dialog.close();
            } catch (error) {
                problem.replaceChildren(error.message);
                if (error.action) problem.append(" ", error.action);
                problem.hidden = false;
            }
            go.disabled = false;
        };
        form.addEventListener("input", () => { if (!problem.querySelector("button")) problem.hidden = true; });
        dialog.onclose = event => { if (event.target === dialog) dialog.remove(); };
        dialog.append(form);
        root().querySelector(".plan-main").append(dialog);  // so the form styles of the page apply
        dialog.showModal();
        return dialog;
    }

    // ---- Where, When and Who, each in its own dialog ---------------------------------------------

    const answers = new Map();  // typed words -> the places they could mean
    const pause = time => new Promise(done => setTimeout(done, time));

    async function suggestions(text, signal) {
        const key = text.toLowerCase();
        if (!answers.has(key)) answers.set(key, await call("POST", "/places", {text}, signal));
        return answers.get(key);
    }

    /** The typed part of a name in bold. */
    function marked(name, typed) {
        const box = el("span"), at = name.toLowerCase().indexOf(typed.toLowerCase());
        if (at < 0) { box.textContent = name; return box; }
        add(box, name.slice(0, at), el("strong", "", name.slice(at, at + typed.length)), name.slice(at + typed.length));
        return box;
    }

    function askWhere(chosen, save) {
        const picked = [...chosen], tags = el("ul", "picked"), text = input("text", "", {maxLength: 100, autocomplete: "off", placeholder: "City, state or country"});
        const list = el("ul", "suggestions"), said = el("p", "visually-hidden"), box = el("div", "where-box"), note = el("p", "hint");
        let timer, asking, current = -1, pictures = Promise.resolve();
        list.id = "places-" + ++made;
        list.setAttribute("role", "listbox");
        list.setAttribute("aria-label", "Suggested places");
        said.setAttribute("role", "status");
        text.setAttribute("role", "combobox");
        text.setAttribute("aria-autocomplete", "list");
        text.setAttribute("aria-controls", list.id);
        text.setAttribute("aria-label", "Where are you going?");

        const shut = () => { list.replaceChildren(); list.hidden = true; current = -1; text.setAttribute("aria-expanded", "false"); text.removeAttribute("aria-activedescendant"); };
        const drawTags = () => {
            tags.replaceChildren(...picked.map((place, at) => {
                const tag = el("li");
                add(tag, photo(place, 120), el("span", "", place.name), cross("Remove " + place.name, () => { picked.splice(at, 1); drawTags(); text.focus(); }));
                return tag;
            }));
            text.placeholder = picked.length ? "Add another place" : "City, state or country";
        };
        const choose = place => {
            if (!picked.some(old => old.name === place.name) && picked.length < 20) picked.push(place);
            clearTimeout(timer);
            asking?.abort();
            text.value = "";
            note.textContent = "";
            shut();
            drawTags();
            text.focus();
        };
        const option = (place, words, picture) => {
            const row = el("li", "suggestion");
            row.id = list.id + "-" + list.children.length;
            row.setAttribute("role", "option");
            row.setAttribute("aria-selected", "false");
            add(row, picture, words);
            row.onmousedown = event => event.preventDefault();  // the box keeps the focus
            row.onclick = () => choose(place);
            row.pick = () => choose(place);
            list.append(row);
            return row;
        };
        const show = (typed, places) => {
            shut();
            const rows = places.map(place => option(place, marked(place.name, typed), photo(place, 120)));
            option({name: typed}, el("span", "", `Use “${typed}”`), add(el("span", "photo"), icon("plus")));
            list.hidden = false;
            text.setAttribute("aria-expanded", "true");
            said.textContent = places.length ? counted(places.length, "place") + " found" : "No places found. You can use what you typed.";
            return rows;
        };
        const look = async typed => {
            asking?.abort();
            asking = new AbortController();
            const mine = asking;
            try {
                const places = await suggestions(typed, mine.signal);
                if (mine !== asking || mine.signal.aborted) return;
                note.textContent = "";
                const rows = show(typed, places);
                if (!places.length || places.some(place => "photo" in place)) return;
                pictures = call("POST", "/places/photos", {text: typed}).then(found => places.forEach((place, at) => {
                    place.photo = found[at] || null;
                    if (place.photo && rows[at].isConnected) rows[at].querySelector(".photo").replaceWith(photo(place, 120));
                    if (picked.includes(place)) drawTags();
                })).catch(() => {});
            } catch (error) {
                if (mine !== asking || mine.signal.aborted) return;
                show(typed, []);
                note.textContent = error.message;
            }
        };
        text.oninput = () => {
            clearTimeout(timer);
            const typed = text.value.trim();
            if (typed.length < 2) { asking?.abort(); shut(); return; }
            timer = setTimeout(look, 350, typed);
        };
        text.onkeydown = event => {
            const rows = [...list.children];
            if (event.key === "Escape" && !list.hidden) { event.preventDefault(); shut(); }
            else if (rows.length && ["ArrowDown", "ArrowUp"].includes(event.key)) {
                event.preventDefault();
                current = (current + (event.key === "ArrowDown" ? 1 : -1) + rows.length + (current < 0 && event.key === "ArrowUp" ? 1 : 0)) % rows.length;
                rows.forEach((row, at) => row.setAttribute("aria-selected", String(at === current)));
                text.setAttribute("aria-activedescendant", rows[current].id);
                rows[current].scrollIntoView({block: "nearest"});
            } else if (event.key === "Enter" && current >= 0) { event.preventDefault(); rows[current].pick(); }
        };
        shut();
        drawTags();
        add(box, text, list);
        ask("Where", [tags, box, note, said], "Save", async () => {
            const typed = text.value.trim();
            if (typed) choose({name: typed});
            if (!picked.length) throw new Error("Type where you are going.");
            await Promise.race([pictures, pause(2500)]);  // the photo of the last choice may still be coming
            return save(picked.map(({name, lat = null, lon = null, photo = null}) => ({name, lat, lon, photo})));
        }, {kind: "where-dialog"});
        text.focus();
    }

    function askWhen(first, save, more = {}) {
        const day = input("date", first), parts = [field("First day", day, "You add more days on the trip page.")];
        const dialog = ask("When", [...parts, ...(more.parts || [])], more.words || "Save", () => {
            if (!day.value) throw new Error("Choose the first day.");
            return save(day.value, dialog);
        });
        dialog.addEventListener("change", () => more.changed?.(dialog));
        return dialog;
    }

    function askWho(who, save) {
        const ages = el("div", "child-ages"), known = [...who.child_ages];
        function counter(words, count, least, most, change) {
            const box = el("div", "counter"), shown = el("output", "", count), fewer = button("−", "round", () => set(-1)), moreOf = button("+", "round", () => set(1));
            fewer.setAttribute("aria-label", "Fewer " + words.toLowerCase());
            moreOf.setAttribute("aria-label", "More " + words.toLowerCase());
            const set = by => {
                count = Math.min(most, Math.max(least, count + by));
                shown.textContent = count;
                fewer.disabled = count === least;
                moreOf.disabled = count === most;
                change?.(count);
            };
            add(box, el("span", "", words), fewer, shown, moreOf);
            set(0);
            return [box, () => count];
        }
        const [adults, countAdults] = counter("Adults", who.adults, 1, 50);
        const [children] = counter("Children", known.length, 0, 20, count => {
            while (ages.children.length > count) ages.lastChild.remove();
            while (ages.children.length < count) ages.append(field(`Age of child ${ages.children.length + 1}`, choice(
                [["", "Not set"], ...Array.from({length: 18}, (_, age) => [String(age), age ? String(age) : "Under 1"])], known[ages.children.length])));
        });
        ask("Who", [adults, children, ages], "Save", () => save({adults: countAdults(),
            child_ages: [...ages.querySelectorAll("select")].map(node => node.value === "" ? null : +node.value)}));
    }

    function problem(words, ...actions) {
        const box = root().getElementById("problem");
        box.replaceChildren(words, ...actions.flatMap(node => [" ", node]));
        box.hidden = !words;
    }

    function signedOut() {
        const box = el("div", "empty");
        add(box, el("h2", "", "My trips needs an account"), el("p", "", "Log in on the Voyager website to keep your trips."));
        return box;
    }

    return {root, call, show, nextDay, between, today, range, counted, people, icon, photo, field, input, choice, button, cross,
        ask, askWhere, askWhen, askWho, problem, signedOut};
})();

(() => {
    const list = document.getElementById("trips");
    const T = window.VoyagerTrips, {el, add, accountId} = window.Voyager;

    let draft = {notes: "", destinations: [], start: "", adults: 1, child_ages: []};  // kept when the form is closed halfway

    function create(created) {
        const id = crypto.randomUUID(), rows = el("div", "ask-rows"), count = el("p", "count");
        const notes = T.input("textarea", draft.notes, {maxLength: 2000, rows: 3, placeholder: "Interests, budget or reminders (optional)"});
        notes.setAttribute("aria-label", "What to keep in mind (optional)");
        const counted = () => { draft.notes = notes.value; count.textContent = `${notes.value.length}/2000`; };
        notes.oninput = counted;
        counted();
        const row = (name, value, hint, act) => {
            const node = T.button("", "ask-row", act);
            add(node, T.icon({Where: "pin", When: "calendar", Who: "people"}[name]),
                el("strong", "", name), el("span", value ? "answer" : "", value || hint), T.icon("right"));
            return node;
        };
        const draw = () => {
            rows.replaceChildren(
                row("Where", draft.destinations.map(place => place.name.split(",")[0]).join(", "), "Select destination",
                    () => T.askWhere(draft.destinations, value => { draft.destinations = value; draw(); })),
                row("When", draft.start && "From " + T.range(draft.start, draft.start), "Select first day",
                    () => T.askWhen(draft.start, value => { draft.start = value; draw(); })),
                row("Who", T.people(draft), "Add people", () => T.askWho(draft, value => { Object.assign(draft, value); draw(); })));
            const go = dialog?.querySelector(".primary");
            if (go) go.disabled = !draft.destinations.length || !draft.start;
        };
        let dialog;
        draw();
        const name = document.documentElement.dataset.name;
        dialog = T.ask(`What should I keep in mind for this trip${name ? ", " + name : ""}?`,
            [notes, count, rows], "Create", async () => {
                const {start, destinations} = draft;
                await T.call("POST", "/trips", {id, trip: {...draft, end: start, notes: draft.notes.trim(),
                    title: destinations[0].name.split(",")[0].slice(0, 110) + " trip"}});
                if (created) {
                    draft = {notes: "", destinations: [], start: "", adults: 1, child_ages: []};
                    created(id);
                    return;
                }
                location.href = "/trips/" + id;
                return false;
            }, {kind: "create-dialog", top: add(el("span", "badge"), T.icon("bag"))});
        draw();
    }

    T.create = create;
    if (!list) return;

    function away(trip, today) {
        if (trip.end < today) return "";
        if (trip.start > today) {
            const days = T.between(today, trip.start);
            return days === 1 ? "Starts tomorrow" : `In ${days} days`;
        }
        return `Day ${T.between(trip.start, today) + 1} of ${T.between(trip.start, trip.end) + 1}`;
    }

    function row(trip, today) {
        const item = el("li", "saved-trip"), link = el("a"), words = el("span", "trip-words"), soon = away(trip, today);
        link.href = "/trips/" + trip.id;
        const fact = (icon, text) => add(el("span", "trip-fact"), T.icon(icon), el("span", "", text));
        add(words, soon && el("span", "trip-soon", soon), el("strong", "", trip.title),
            fact("pin", trip.destinations.map(place => place.name.split(",")[0]).join(", ")),
            add(el("span", "trip-facts"), fact("calendar", T.range(trip.start, trip.end)),
                fact("ideas", trip.items ? T.counted(trip.items, "item") + " saved" : "Nothing added yet")),
            el("span", "open-trip", "Open trip"));
        add(link, T.photo(trip.destinations.find(place => place.photo), 960), words);
        item.append(link);
        return item;
    }

    async function draw() {
        let trips;
        try { trips = await T.call("GET", "/trips"); } catch (error) {
            list.replaceChildren();
            T.problem(error.message, T.button("Try again", "text-button", draw));
            return;
        }
        T.problem("");
        document.getElementById("new-trip").hidden = !trips.length;
        document.querySelector(".trips-head").hidden = !trips.length;
        if (!trips.length) {
            const box = el("section", "first-trip"), start = T.button("Create a trip", "primary", () => create());
            start.prepend(T.icon("plus"));
            add(box, el("h1", "", "Start your first trip"),
                el("p", "", "Choose a destination and a start date. Save ideas, plan each day and keep your notes together."), start);
            list.replaceChildren(box);
            return;
        }
        const today = T.today(), groups = [
            ["Now", trips.filter(trip => trip.start <= today && trip.end >= today)],
            ["Coming up", trips.filter(trip => trip.start > today)],
            ["Past", trips.filter(trip => trip.end < today).reverse()]];
        list.replaceChildren(...groups.filter(([, found]) => found.length).map(([name, found]) => {
            const section = el("section"), rows = el("ul", "saved-trips");
            rows.append(...found.map(trip => row(trip, today)));
            if (name !== "Past") rows.classList.add("upcoming");
            add(section, add(el("div", "trip-group"), el("h2", "", name),
                el("span", "atlas-count", T.counted(found.length, "trip"))), rows);
            return section;
        }));
    }

    if (!accountId) { list.replaceChildren(T.signedOut()); return; }
    document.getElementById("new-trip").prepend(T.icon("plus"));
    document.getElementById("new-trip").onclick = () => create();
    window.addEventListener("pageshow", event => { if (event.persisted) draw(); });
    draw();
})();
