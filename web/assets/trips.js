"use strict";
// My trips: the list, and what the trip page shares with it.
window.VoyagerTrips = (() => {
    const {el, add, accountId} = window.Voyager;
    const LOST = "Voyager could not be reached. Check your internet and try again.";

    /** The answer, or an Error whose `status` says why not. */
    async function call(method, path, body) {
        let response;
        try {
            response = await fetch("/api/trips" + path, {method, headers: {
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

    function range(start, end) {
        const last = {day: "numeric", month: "long", year: "numeric"};
        if (start === end) return show(start, last);
        const first = {day: "numeric"};
        if (start.slice(0, 7) !== end.slice(0, 7)) first.month = "long";
        if (start.slice(0, 4) !== end.slice(0, 4)) first.year = "numeric";
        return `${show(start, first)} to ${show(end, last)}`;
    }

    const counted = (count, word, many = word + "s") => `${count} ${count === 1 ? word : many}`;

    function people(trip) {
        const children = trip.child_ages.length;
        return counted(trip.adults, "adult") + (children ? ` and ${counted(children, "child", "children")}` : "");
    }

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

    /** Ask in a dialog. `save` may throw: then the dialog stays open with everything that was typed. */
    function ask(title, parts, words, save, extra) {
        const dialog = el("dialog", "trip-dialog"), form = el("form"), heading = el("h2", "", title);
        const problem = el("div", "notice problem"), go = el("button", "primary", words);
        heading.id = "dialog-" + ++made;
        dialog.setAttribute("aria-labelledby", heading.id);
        problem.setAttribute("role", "alert");
        problem.hidden = true;
        go.type = "submit";
        form.noValidate = true;
        const actions = el("div", "dialog-actions");
        add(actions, extra, button("Cancel", "secondary", () => dialog.close()), go);
        add(form, heading, ...parts, problem, actions);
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
        dialog.onclose = () => dialog.remove();
        dialog.append(form);
        // The page keeps its own top layer order, so styles from .plan-main still apply inside it.
        document.querySelector(".plan-main").append(dialog);
        dialog.showModal();
        return dialog;
    }

    /** Where, who and the name. `read()` gives them back, or throws words for the person. */
    function aboutFields(trip) {
        const places = el("div", "destinations"), more = button("Add another place", "text-button", () => row("").focus());
        function row(value) {
            const node = input("text", value, {maxLength: 120, autocomplete: "off", placeholder: "City, town or area"});
            const first = !places.children.length;
            const box = field(first ? "Where are you going?" : "And then", node);
            if (!first) box.append(button("Remove this place", "text-button", () => box.remove()));
            places.append(box);
            return node;
        }
        (trip?.destinations || [""]).forEach(row);
        const adults = input("number", trip?.adults ?? 1, {min: 1, max: 50});
        const children = input("number", trip?.child_ages.length ?? 0, {min: 0, max: 20});
        const ages = el("div", "child-ages"), known = [...(trip?.child_ages || [])];
        function drawAges() {
            [...ages.querySelectorAll("select")].forEach((node, at) => known[at] = node.value === "" ? null : +node.value);
            const count = Math.min(20, Math.max(0, Math.trunc(+children.value) || 0));
            ages.replaceChildren(...Array.from({length: count}, (_, at) => field(`Age of child ${at + 1}`, choice(
                [["", "Not set"], ...Array.from({length: 18}, (_, age) => [String(age), age ? String(age) : "Under 1"])],
                known[at]))));
        }
        children.oninput = drawAges;
        drawAges();
        const title = input("text", trip?.title, {maxLength: 120, autocomplete: "off"});
        const who = el("div", "two");
        add(who, field("Adults", adults), field("Children", children));
        return {
            where: [places, more], who: [who, ages], name: field("Trip name (optional)", title),
            read() {
                const destinations = [...places.querySelectorAll("input")].map(node => node.value.trim()).filter(Boolean);
                if (!destinations.length) throw new Error("Type where you are going.");
                if (!(+adults.value >= 1 && +adults.value <= 50)) throw new Error("Adults must be from 1 to 50.");
                if (!(+children.value >= 0 && +children.value <= 20)) throw new Error("Children must be from 0 to 20.");
                return {title: title.value.trim() || destinations[0].split(",")[0].slice(0, 110) + " trip", destinations,
                    adults: Math.trunc(+adults.value), child_ages: [...ages.querySelectorAll("select")]
                        .map(node => node.value === "" ? null : +node.value)};
            }
        };
    }

    function dateFields(trip) {
        const start = input("date", trip?.start), end = input("date", trip?.end), length = el("p", "trip-length");
        length.setAttribute("role", "status");
        const box = el("div", "two");
        add(box, field("First day", start), field("Last day", end));
        const count = () => {
            end.min = start.value;
            const nights = start.value && end.value ? between(start.value, end.value) : -1;
            length.textContent = nights < 0 ? "" : `${counted(nights + 1, "day")}, ${counted(nights, "night")}`;
        };
        start.onchange = () => { if (start.value && (!end.value || end.value < start.value)) end.value = start.value; count(); };
        end.onchange = count;
        count();
        return {parts: [box, length], read() {
            if (!start.value || !end.value) throw new Error("Choose the first and last day.");
            if (end.value < start.value) throw new Error("The last day is before the first day.");
            return {start: start.value, end: end.value};
        }};
    }

    function problem(words, ...actions) {
        const box = document.getElementById("problem");
        box.replaceChildren(words, ...actions.flatMap(node => [" ", node]));
        box.hidden = !words;
    }

    function signedOut() {
        const box = el("div", "empty");
        add(box, el("h2", "", "My trips needs an account"), el("p", "", "Log in on the Voyager website to keep your trips."));
        return box;
    }

    return {call, show, nextDay, between, today, range, counted, people, field, input, choice, button, ask,
        aboutFields, dateFields, problem, signedOut};
})();

(() => {
    const list = document.getElementById("trips");
    if (!list) return;
    const T = window.VoyagerTrips, {el, add, accountId} = window.Voyager;

    function create() {
        const id = crypto.randomUUID(), about = T.aboutFields(), dates = T.dateFields();
        T.ask("Create a trip", [...about.where, ...dates.parts, ...about.who, about.name], "Create trip", async () => {
            await T.call("POST", "", {id, trip: {...about.read(), ...dates.read()}});
            location.href = "/trips/" + id;
            return false;
        });
    }

    function away(trip, today) {
        if (trip.end < today) return "";
        if (trip.start > today) {
            const days = T.between(today, trip.start);
            return days === 1 ? "Starts tomorrow" : `In ${days} days`;
        }
        return `Day ${T.between(trip.start, today) + 1} of ${T.between(trip.start, trip.end) + 1}`;
    }

    function row(trip, today) {
        const item = el("li", "saved-trip"), link = el("a"), stub = el("span", "date-stub"), words = el("span", "trip-words");
        link.href = "/trips/" + trip.id;
        add(stub, el("span", "stub-day", T.show(trip.start, {day: "numeric"})),
            el("span", "stub-month", T.show(trip.start, {month: "short", year: "numeric"})));
        add(words, el("strong", "", trip.title), el("span", "", trip.destinations.join(", ")),
            el("span", "", T.range(trip.start, trip.end) + ", " + T.people(trip)),
            el("span", "", trip.items ? T.counted(trip.items, "thing") + " saved" : "Nothing added yet"));
        const soon = away(trip, today);
        add(link, stub, words, soon && el("span", "trip-soon", soon));
        item.append(link);
        return item;
    }

    async function draw() {
        let trips;
        try { trips = await T.call("GET", ""); } catch (error) {
            list.replaceChildren();
            T.problem(error.message, T.button("Try again", "text-button", draw));
            return;
        }
        T.problem("");
        document.getElementById("new-trip").hidden = !trips.length;
        if (!trips.length) {
            const box = el("div", "empty");
            add(box, el("h2", "", "Start your first trip"),
                el("p", "", "Choose a place and dates. You get a page for each day, ready to fill with places, stays and notes."),
                T.button("Create a trip", "primary", create));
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
            add(section, el("h2", "", name), rows);
            return section;
        }));
    }

    if (!accountId) { list.replaceChildren(T.signedOut()); return; }
    document.getElementById("new-trip").onclick = create;
    window.addEventListener("pageshow", event => { if (event.persisted) draw(); });
    draw();
})();
