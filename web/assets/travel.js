"use strict";
// Route planner. All data is inserted as text, never as HTML. What is typed stays in the boxes and in
// memory: nothing about the journey is saved in the browser or put in the address.
(() => {
    const {el, add, api, rupees, when, link, discuss} = window.Voyager;
    const WAIT_MS = 200000;
    const SIDES = [["from", "start", "From"], ["to", "end", "To"]];
    const WORDS = {cab: "Cab", walk: "Walk", train: "Train", flight: "Flight"};
    const ICONS = {
        cab: "M5 17H3v-5l2.5-5.5h13L21 12v5h-2M9 17h6M3 12h18M9 6.5 10 4h4l1 2.5M5 17a2 2 0 1 0 4 0a2 2 0 1 0-4 0M15 17a2 2 0 1 0 4 0a2 2 0 1 0-4 0",
        walk: "M11.5 4.5a1.5 1.5 0 1 0 3 0a1.5 1.5 0 1 0-3 0M12 8l-4 2v4M12 8l2 5 4 1M12 8l-1 7-3 6M11.5 14l3 3 .5 4",
        train: "M7 3h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM5 10h14M9 14h.01M15 14h.01M8 17l-2 4M16 17l2 4",
        flight: "m20 7-5 5 1 8-2 1-4-7-4 3-1 3-2-2-2-2 3-1 3-4-6-4 1-2 8 1 5-4q3-2 5-1 2 2 0 6Z"
    };
    // Where the message for each field of the form is shown.
    const BOXES = {start: "from", end: "to", child_ages: "child_count"};
    // Used instead of the server's own words when it only says what type a value should have been.
    const SIMPLE = {
        start: "Please enter this place again.", end: "Please enter this place again.",
        date: "Choose a travel date.", adults: "Enter the number of adults, from 1 to 9.",
        child_ages: "Enter an age from 2 to 17.", max_price: "Enter a whole amount in rupees, more than 0.",
        max_hours: "Enter a number of hours from 1 to 96.", leave_after: "Enter a time, such as 06:30.",
        arrive_by: "Choose both a date and a time.", train_class: "Choose a class from the list."
    };

    const $ = id => document.getElementById(id);
    const form = $("travel-form");
    const state = {request: null, busy: false};

    function button(text, className, handler) {
        const node = el("button", className, text);
        node.type = "button";
        node.addEventListener("click", handler);
        return node;
    }

    const list = (items, className) => add(el("ul", className), ...items.map(item => el("li", "", item)));

    // ---- The form ------------------------------------------------------------------------

    function childBoxes() {
        const count = Number($("child_count").value), holder = $("child-ages");
        while (holder.children.length > count) holder.lastElementChild.remove();
        for (let i = holder.children.length; i < count; i++) {
            const input = el("input"), label = el("label", "", "Age of child " + (i + 1));
            Object.assign(input, {id: "child_age_" + i, name: "child_age_" + i, type: "number", inputMode: "numeric",
                min: 2, max: 17, step: 1});
            label.htmlFor = input.id;
            holder.append(add(el("div", "field"), label, input));
        }
    }

    /** The - and + buttons. They stop at the same limits the boxes have. */
    function stepBy(id, change) {
        const input = $(id), [low, high] = id === "adults" ? [1, 9] : [0, 8];
        const number = Math.min(high, Math.max(low, (Number.parseInt(input.value, 10) || 0) + change));
        input.value = number;
        input.dispatchEvent(new Event("input", {bubbles: true}));
        const word = id === "adults" ? (number === 1 ? "adult" : "adults") : (number === 1 ? "child" : "children");
        $("traveler-count").textContent = number + " " + word;
    }

    const value = id => $(id).value.trim();
    // An unfinished entry in a number, date or time box reads as empty, so it must not pass for "skipped".
    const unreadable = id => $(id).validity.badInput;

    /** A price may be written as 15,000 or ₹1,50,000. */
    function price() {
        let text = value("max_price").replace(/\s/g, "").replace(/^₹/, "");
        if (/^(\d{1,3}(,\d{3})+|\d{1,2}(,\d\d)*,\d{3})$/.test(text)) text = text.replaceAll(",", "");
        return /^\d{1,9}$/.test(text) ? Number(text) : NaN;
    }

    function showSummary() {
        Voyager.searchSummary(form);
        const chosen = $("train_class").value;
        const parts = [
            value("max_price") ? "Up to " + (price() > 0 ? rupees(price() * 100) : "the price you typed") : "",
            value("max_hours") ? "Up to " + value("max_hours") + " hours" : "",
            value("leave_after") ? "Leave after " + value("leave_after") : "",
            value("arrive_by") ? "Arrive by " + when(value("arrive_by")) : "",
            chosen ? "Class " + chosen : "",
            $("no_night_cabs").checked ? "No night cabs" : ""];
        $("more-line").textContent = parts.filter(Boolean).join(" · ") || "No limits set";
    }

    function readForm() {
        const errors = {}, data = {}, typed = {};
        for (const [id] of SIDES) {
            typed[id] = value(id);
            if (typed[id].length < 2) errors[id] = "Enter at least 2 letters of the place.";
        }
        data.date = value("date");
        if (!data.date) errors.date = SIMPLE.date;
        data.adults = Number(value("adults"));
        if (!Number.isInteger(data.adults) || data.adults < 1 || data.adults > 9) errors.adults = SIMPLE.adults;
        const ages = [...$("child-ages").querySelectorAll("input")].map(input => {
            const age = input.value.trim() === "" ? NaN : Number(input.value);
            if (!Number.isInteger(age) || age < 2 || age > 17) {
                errors[input.id] = "Enter this child's age, from 2 to 17. Do not count a child under 2.";
            }
            return age;
        });
        if (ages.length) data.child_ages = ages;
        if (value("max_price")) {
            data.max_price = price();
            if (!(data.max_price > 0)) errors.max_price = SIMPLE.max_price;
        }
        if (value("max_hours") || unreadable("max_hours")) {
            data.max_hours = Number(value("max_hours"));
            if (!(data.max_hours >= 1 && data.max_hours <= 96)) errors.max_hours = SIMPLE.max_hours;
        }
        for (const id of ["leave_after", "arrive_by", "train_class"]) {
            if (unreadable(id)) errors[id] = SIMPLE[id];
            else if (value(id)) data[id] = value(id);
        }
        if ($("no_night_cabs").checked) data.no_night_cabs = true;
        return {data, typed, errors};
    }

    // ---- Errors beside their boxes -------------------------------------------------------

    function clearError(input) {
        $(input.id + "-error")?.remove();
        input.removeAttribute("aria-invalid");
        input.removeAttribute("aria-describedby");
    }

    function clearErrors() {
        for (const input of form.querySelectorAll("[aria-invalid]")) clearError(input);
        $("form-summary").hidden = $("check-problem").hidden = true;
    }

    /** Show the form with each message at its box. `errors` is {box id: message}. */
    function showErrors(errors) {
        if ($("form-view").hidden) show("form");
        clearErrors();
        const loose = [];
        let marked = 0;
        for (const [id, message] of Object.entries(errors)) {
            const input = $(id);
            if (!input || !form.contains(input)) { loose.push(message); continue; }
            const note = el("p", "error", message);
            note.id = id + "-error";
            (input.closest(".stepper") || input).after(note);
            input.setAttribute("aria-invalid", "true");
            input.setAttribute("aria-describedby", note.id);
            if (input.closest("details")) input.closest("details").open = true;
            marked++;
        }
        const summary = $("form-summary");
        summary.replaceChildren(el("p", "", marked
            ? "Please fix " + (marked === 1 ? "the box" : "the " + marked + " boxes") + " marked below."
            : "Please correct the form."));
        if (loose.length) summary.append(list(loose));
        summary.hidden = false;
        const first = form.querySelector("[aria-invalid]");
        (first || $("form-heading")).focus();
        first?.scrollIntoView({block: "center"});
    }

    /** The server's field errors. Its own checks give a plain message. Type checks carry a `type`. */
    function fieldErrors(detail) {
        const errors = {};
        for (const item of detail) {
            const loc = Array.isArray(item?.loc) ? item.loc : [];
            const at = loc.indexOf("form");
            const name = String(at >= 0 && loc.length > at + 1 ? loc[at + 1] : loc.at(-1));
            const index = loc.at(-1);
            const id = name === "child_ages" && typeof index === "number" && $("child_age_" + index)
                ? "child_age_" + index : BOXES[name] || name;
            errors[id] = !item?.type && typeof item?.msg === "string" ? item.msg : SIMPLE[name] || "Please check the form.";
        }
        return errors;
    }

    // ---- Views and failures --------------------------------------------------------------

    function show(view) {
        for (const name of ["form", "choose", "progress", "results"]) $(name + "-view").hidden = name !== view;
        document.querySelector("main").dataset.view = view;
    }

    function open(view) {
        show(view);
        window.scrollTo(0, 0);
        $(view + "-heading").focus({preventScroll: true});
    }

    const editForm = () => open("form");

    function waitText(seconds) {
        const number = Number(seconds);
        if (!(number > 0)) return "";
        if (number < 90) return " Try again in " + Math.ceil(number) + " seconds.";
        if (number < 5400) return " Try again in " + Math.ceil(number / 60) + " minutes.";
        return " Try again in " + Math.ceil(number / 3600) + " hours.";
    }

    /** What went wrong, in plain words. `code` is an HTTP status or one of our own names. */
    function problemText({code, detail, retry}) {
        const said = typeof detail === "string" ? detail : "";
        const texts = {
            401: "You're signed out. Sign in again in another tab, then come back. Keep this tab open.",
            403: "Voyager needs to be reloaded. You may have signed in as someone else. You will need to fill the form again.",
            429: (said || "Voyager is busy.") + waitText(retry),
            503: said || "The route planner is not available just now. Please try again later.",
            timeout: "This is taking too long, so we stopped waiting. Please try again.",
            dropped: "The connection dropped. Check your internet, then try again.",
            unreadable: "We couldn't read the answer. Please try again."
        };
        return texts[code] || "Something went wrong on our side. Please try again.";
    }

    function problemBox(failure, ...actions) {
        const row = el("div", "actions");
        if (failure.code === 401) {
            const signIn = el("a", "secondary", "Sign in (opens a new tab)");
            Object.assign(signIn, {href: "/", target: "_blank", rel: "noopener"});
            row.append(signIn);
        }
        if (failure.code === 403) row.append(button("Reload page", "secondary", () => location.reload()));
        add(row, ...actions);
        return add(el("div", "notice problem"), el("p", "", problemText(failure)), row);
    }

    async function httpFailure(response) {
        const data = await response.json().catch(() => null);
        return {code: response.status, detail: data?.detail, retry: response.headers.get("Retry-After")};
    }

    // ---- Finding the two places ------------------------------------------------------------

    /** {places} or {failure} for one typed name. */
    async function lookUp(text) {
        try {
            const response = await api("/travel/places", {text});
            if (!response.ok) return {failure: await httpFailure(response)};
            const places = await response.json().catch(() => null);
            return Array.isArray(places) ? {places} : {failure: {code: "unreadable"}};
        } catch {
            return {failure: {code: "dropped"}};
        }
    }

    function setBusy(busy, label = "Find routes") {
        state.busy = busy;
        $("find").disabled = busy;
        $("find").textContent = label;
    }

    async function find(event) {
        event.preventDefault();
        if (state.busy) return;
        const {data, typed, errors} = readForm();
        if (Object.keys(errors).length) return showErrors(errors);
        clearErrors();
        setBusy(true, "Finding places…");
        const answers = await Promise.all(SIDES.map(([id]) => lookUp(typed[id])));
        setBusy(false);
        const failed = answers.find(answer => answer.failure && answer.failure.code !== 422);
        if (failed) {
            const box = $("check-problem");
            box.replaceChildren(...problemBox(failed.failure).childNodes);
            box.hidden = false;
            box.scrollIntoView({block: "nearest"});
            return;
        }
        const missing = {};
        SIDES.forEach(([id], index) => {
            if (answers[index].failure) missing[id] = "Enter a place name of 2 to 200 letters.";
            else if (!answers[index].places.length) {
                missing[id] = "We couldn't find this place in India. Check the spelling, or add the district or state.";
            }
        });
        if (Object.keys(missing).length) return showErrors(missing);
        const places = answers.map(answer => answer.places);
        if (places.every(matches => matches.length === 1)) return search(data, places.map(matches => matches[0]));
        choose(data, typed, places);
    }

    function choose(data, typed, places) {
        const picked = places.map(matches => matches.length === 1 ? matches[0] : null);
        const groups = places.map((matches, index) => {
            if (matches.length === 1) return null;
            const [id, , word] = SIDES[index];
            const holder = el("div", "choices");
            const title = el("h3", "", `${word}: ${typed[id]}`);
            title.id = "choose-" + id;
            for (const place of matches) {
                const choice = button(place.label, "", () => {
                    picked[index] = place;
                    for (const other of holder.children) other.setAttribute("aria-pressed", String(other === choice));
                    if (picked.every(Boolean)) search(data, picked);
                });
                choice.setAttribute("aria-pressed", "false");
                holder.append(choice);
            }
            const group = add(el("div", "card choice"), title, holder);
            group.setAttribute("role", "group");
            group.setAttribute("aria-labelledby", title.id);
            return group;
        });
        $("choose-body").replaceChildren(...groups.filter(Boolean));
        open("choose");
    }

    // ---- The search ----------------------------------------------------------------------

    function search(data, [start, end]) {
        state.request = {start, end, ...data};
        run();
    }

    // ---- The progress card ---------------------------------------------------------------
    // Built only from the server's events. The stage comes from the event's kind, never from its words.

    const STAGES = {
        road: {name: "Roads", waiting: "Distance by road", active: "Measuring the road", done: "Road measured"},
        paths: {name: "Possible routes", waiting: "Ways to get there", active: "Looking for good routes",
            done: "Routes worked out"},
        live: {name: "Live trains and flights", waiting: "Searched for your date", active: "Seeing what runs that day"},
        compare: {name: "Comparing prices", waiting: "Cheapest first", active: "Joining up the routes",
            done: "Prices compared"}
    };
    const STAGE_OF = {road: "road", paths: "paths", train: "live", flight: "live", compare: "compare"};
    const SPOKEN = {waiting: "not started", active: "in progress", done: "done", stopped: "stopped"};
    const HINT = "This can take up to a minute.";
    const progress = {stages: {}, checks: new Map(), vehicle: "cab"};

    function setStage(key, mark, note) {
        const stage = progress.stages[key];
        stage.mark = mark;
        stage.row.className = mark;
        stage.spoken.textContent = ", " + SPOKEN[mark];
        stage.note.textContent = note || (mark === "stopped" ? "Stopped" : STAGES[key][mark]);
    }

    function buildStages() {
        for (const [key, stage] of Object.entries(STAGES)) {
            const row = document.querySelector(`#stages [data-stage="${key}"]`);
            const mark = el("span", "stage-mark"), spoken = el("span", "visually-hidden"), note = el("p", "stage-note");
            mark.setAttribute("aria-hidden", "true");
            row.querySelector(".stage-head")?.remove();
            row.querySelector(".stage-mark")?.remove();
            row.prepend(mark, add(el("div", "stage-head"), add(el("p", "stage-name", stage.name), spoken), note));
            progress.stages[key] = {row, spoken, note};
            setStage(key, "waiting");
        }
    }

    function reach(key) {
        if (progress.stages[key].mark !== "waiting") return;
        setStage(key, "active");
        $("stage-said").textContent = `${STAGES[key].name}: ${STAGES[key].active}`;
    }

    function driveVehicle(mode) {
        const holder = $("trip-vehicle");
        if (holder.dataset.mode === mode) return;
        holder.dataset.mode = mode;
        holder.replaceChildren(icon(mode));
    }

    /** The first part of a place's label, which is its own name. */
    const shortName = place => String(place.label).split(",")[0];

    function resetProgress(request) {
        progress.checks.clear();
        progress.vehicle = "cab";
        for (const [id, place] of [["trip-from", request.start], ["trip-to", request.end]]) {
            $(id).textContent = shortName(place);
            $(id).title = place.label;
        }
        const count = request.adults + (request.child_ages?.length || 0);
        $("trip-when").textContent = `${when(request.date, false)} · ${people(count)}`;
        $("checks").replaceChildren();
        $("live-empty").hidden = false;
        $("live-words").textContent = "Each train and flight search shows here.";
        $("progress-hint").textContent = HINT;
        $("stage-said").textContent = "";
        $("trip-card").classList.remove("halted");
        buildStages();
        driveVehicle("cab");
    }

    function checkResult(event) {
        const data = event.data || {};
        if (event.status === "running") return "checking";
        if (event.status === "skipped") return "Not checked";
        if (event.status === "failed") {
            const reason = String(data.reason || "it did not work");
            return reason[0].toUpperCase() + reason.slice(1);
        }
        return data.found > 0 ? `${Number(data.found)} found` : "None found";
    }

    function checkRow(event) {
        const data = event.data || {};
        let check = progress.checks.get(event.node);
        if (!check) {
            const names = [el("span", "check-name"), el("span", "check-name")];
            names.forEach((node, index) => {
                node.textContent = String((index ? data.end : data.start) ?? "");
                node.title = node.textContent;
            });
            // "to B" stays together, so a narrow screen puts it on the second line as one.
            const row = add(el("li"), icon(event.kind), add(el("span", "check-route"), names[0], " ",
                add(el("span", "check-dest"), el("span", "check-to", "to"), " ", names[1])),
                el("span", "check-result"));
            // The day is shown only when it is not the day on the form.
            const day = data.day && data.day !== state.request.date
                ? new Intl.DateTimeFormat("en-GB", {day: "numeric", month: "short", timeZone: "UTC"})
                    .format(window.Voyager.localDate(data.day) || 0) : "";
            check = {row, day, kind: event.kind};
            progress.checks.set(event.node, check);
            $("checks").append(row);
            while ($("checks").children.length > 4) $("checks").firstElementChild.remove();
            $("live-empty").hidden = true;
        }
        check.status = event.status;
        check.row.className = event.status === "done" && !data.found ? "none" : String(event.status);
        const result = [checkResult(event), check.day].filter(Boolean).join(" · ");
        check.row.lastChild.textContent = result;
        check.row.lastChild.title = result;
    }

    function liveDone() {
        const made = [...progress.checks.values()].filter(check => check.status !== "skipped").length;
        if (!progress.checks.size) $("live-words").textContent = "No train or flight search was needed.";
        return !progress.checks.size ? "Nothing to check"
            : !made ? "Nothing could be checked" : made === 1 ? "1 search made" : made + " searches made";
    }

    function progressEvent(event) {
        if (event.kind === "queue") {
            const waiting = event.status === "running";
            $("progress-hint").textContent = waiting ? "Waiting for a free place." : HINT;
            if (waiting) $("stage-said").textContent = "Waiting for a free place.";
            return;
        }
        const key = Object.hasOwn(STAGE_OF, event.kind) ? STAGE_OF[event.kind] : null;
        if (!key) return;
        if (key === "compare") {
            // Routes and live searches take turns, so both are ticked only now.
            if (progress.stages.paths.mark !== "done") setStage("paths", "done");
            if (progress.stages.live.mark !== "done") setStage("live", "done", liveDone());
        }
        reach(key);
        if (key === "road" && event.status === "done") {
            setStage("road", "done", event.data?.rough ? "Road roughly estimated" : "");
        }
        if (key === "compare" && event.status === "done") setStage("compare", "done");
        if (key === "live") checkRow(event);
        // The little vehicle shows what is being searched. It changes between two trips along the line.
        const running = [...progress.checks.values()].findLast(check => check.status === "running");
        progress.vehicle = running ? running.kind : key === "road" || key === "compare" ? "cab" : progress.vehicle;
        if (!$("trip-vehicle").parentElement.getAnimations().length) driveVehicle(progress.vehicle);
    }

    function haltProgress() {
        $("trip-card").classList.add("halted");
        for (const key of Object.keys(STAGES)) {
            if (progress.stages[key].mark === "active") setStage(key, "stopped");
        }
        for (const check of progress.checks.values()) {
            if (check.status !== "running") continue;
            check.status = check.row.className = "stopped";
            check.row.lastChild.textContent = "Stopped";
        }
        if (!progress.checks.size) $("live-words").textContent = "No train or flight was searched.";
        $("progress-hint").textContent = "Search stopped.";
    }

    class Unreadable extends Error {}

    /** Read the lines of the answer. Returns {response} or {failure}; a cut connection returns neither. */
    async function readStream(response, runId) {
        const reader = response.body.getReader(), decoder = new TextDecoder();
        let buffer = "";
        for (;;) {
            const chunk = await reader.read();
            buffer += decoder.decode(chunk.value, {stream: !chunk.done});
            const lines = buffer.split("\n");
            buffer = lines.pop();
            for (const line of lines) {
                if (!line.trim()) continue;
                let frame;
                try { frame = JSON.parse(line); } catch { throw new Unreadable(); }
                if (frame?.turn_id !== runId) throw new Unreadable();
                if (frame.type === "result") return {response: frame.response};
                if (frame.type === "error") {
                    return {failure: {code: frame.code, detail: frame.detail, retry: frame.retry_after}};
                }
                if (frame.type === "step" && !frame.parent) progressEvent(frame);
            }
            if (chunk.done) return {failure: {code: "dropped"}};
        }
    }

    async function run() {
        if (state.busy) return;
        setBusy(true);
        resetProgress(state.request);
        $("run-problem").replaceChildren();
        $("progress-heading").textContent = "Finding your routes";
        open("progress");
        const started = Date.now();
        const tick = () => {
            const seconds = Math.floor((Date.now() - started) / 1000);
            $("elapsed").textContent = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
        };
        tick();
        const clock = setInterval(tick, 1000);
        const controller = new AbortController();
        let timedOut = false;
        const limit = setTimeout(() => { timedOut = true; controller.abort(); }, WAIT_MS);
        let failure;
        try {
            const runId = crypto.randomUUID();
            const response = await api("/travel/stream", {run_id: runId, form: state.request}, controller.signal);
            const answer = response.ok ? await readStream(response, runId) : {failure: await httpFailure(response)};
            if (answer.failure) failure = answer.failure;
            else {
                renderResults(answer.response, state.request);
                open("results");
            }
        } catch (error) {
            failure = {code: timedOut ? "timeout"
                : error instanceof Unreadable || error instanceof BadAnswer ? "unreadable" : "dropped"};
        } finally {
            clearInterval(clock);
            clearTimeout(limit);
            setBusy(false);
        }
        if (!failure) return;
        if (failure.code === 422 && Array.isArray(failure.detail)) return showErrors(fieldErrors(failure.detail));
        runFailed(failure);
    }

    /** The progress page stays, so the reason and the stage that stopped can be read. */
    function runFailed(failure) {
        $("progress-heading").textContent = "We couldn't finish your search";
        haltProgress();
        $("run-problem").replaceChildren(problemBox(failure,
            [401, 403].includes(failure.code) ? null : button("Try again", "primary retry", run),
            button("Edit form", "secondary edit", editForm)));
    }

    // ---- Results -------------------------------------------------------------------------

    class BadAnswer extends Error {}

    const money = whole => rupees(whole * 100);
    const range = (low, high) => low === high ? money(high) : money(low) + " to " + money(high);
    const people = count => count === 1 ? "1 person" : count + " people";

    function duration(minutes) {
        const hours = Math.floor(minutes / 60), rest = minutes % 60;
        return [hours ? hours + " h" : "", rest || !hours ? rest + " min" : ""].filter(Boolean).join(" ");
    }

    function icon(mode) {
        const ns = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
        svg.setAttribute("viewBox", "0 0 24 24");
        svg.setAttribute("class", "glyph");
        svg.setAttribute("aria-hidden", "true");
        path.setAttribute("d", ICONS[mode] || ICONS.cab);
        svg.append(path);
        return svg;
    }

    const isRide = leg => leg?.mode === "train" || leg?.mode === "flight";

    /** The name of the station or airport where this ride stops, with that word if the name lacks it. */
    function hubName(name, ride, station = "station") {
        if (ride.mode === "train") return /station|junction/i.test(name) ? name : `${name} ${station}`;
        return /airport/i.test(name) ? name : name + " airport";
    }

    /** A search on Google Maps by name only. Nothing is sent until the traveler presses it. */
    function mapLink(leg, index, legs) {
        // An end of a cab is a station or airport when the leg next to it is a train or flight.
        const before = legs[index - 1], after = legs[index + 1];
        const url = new URL("https://www.google.com/maps/dir/?api=1&travelmode=driving");
        url.searchParams.set("origin",
            isRide(before) ? hubName(leg.start_name, before, "railway station") : leg.start_name);
        url.searchParams.set("destination",
            isRide(after) ? hubName(leg.end_name, after, "railway station") : leg.end_name);
        return link(url.href, "See the road on Google Maps");
    }

    /** Where the traveler changes between trains and flights, as short lines. None for a single ride. */
    function changes(legs) {
        const rides = legs.flatMap((leg, index) => isRide(leg) ? [index] : []);
        const found = rides.slice(1).map((next, at) => {
            const first = legs[rides[at]], second = legs[next];
            // A cab or walk between them means two different places.
            return next - rides[at] > 1
                ? {road: true, text: `${hubName(first.end_name, first)} to ${hubName(second.start_name, second)}`}
                : {road: false, text: first.end_name};
        });
        if (!found.length) return [];
        if (!found.some(change => change.road)) return ["Change at " + found.map(change => change.text).join(" and ")];
        return found.map(change => (change.road ? "Change: " : "Change at ") + change.text);
    }

    function legCost(leg) {
        if (leg.low === null || leg.high === null) return "Price not known";
        if (leg.high === 0) return "Free";
        return (leg.estimated ? "about " : "") + range(leg.low, leg.high);
    }

    function step(leg, index, legs) {
        const facts = [duration(leg.minutes), leg.km === null ? "" : "about " + Math.round(leg.km) + " km", legCost(leg)];
        const source = leg.mode === "train" ? link(leg.link, "Check on IRCTC")
            : leg.mode === "flight" ? link(leg.link, "See on Google Flights")
            : leg.mode === "cab" ? mapLink(leg, index, legs) : null;
        return add(el("li", "step"), add(el("span", "step-icon"), icon(leg.mode)), add(el("div"),
            add(el("p"), el("strong", "", `${WORDS[leg.mode] || leg.mode}: ${leg.start_name} to ${leg.end_name}`)),
            el("p", "step-when", `${when(leg.start)} to ${when(leg.end)}`),
            el("p", "step-facts", facts.filter(Boolean).join(" · ")),
            ...leg.details.map(line => el("p", "step-detail", line)),
            source));
    }

    function timeline(legs) {
        const items = legs.flatMap((leg, index) => {
            const gap = index ? (Date.parse(leg.start + "Z") - Date.parse(legs[index - 1].end + "Z")) / 60000 : 0;
            const wait = gap >= 5 ? add(el("li", "step wait"), el("span", "step-icon"),
                el("p", "", `Wait ${duration(Math.round(gap))} at ${legs[index - 1].end_name}`)) : null;
            return [wait, step(leg, index, legs)];
        });
        return add(el("ol", "timeline"), ...items);
    }

    const tone = label => ["Cheapest", "Fastest"].includes(label) ? "good"
        : /^(Waiting list|Night cab|Seats not known|Fare not checked|Rough road estimate|Separate tickets)$|^Only \d+ seats? left$/.test(label) ? "warn" : "";

    // mixed: some routes shown have no confirmed seat, and those can be cheaper or faster than the best confirmed one.
    function card(route, count, mixed = false) {
        const title = el("h3");
        route.legs.forEach((leg, index) => {
            // The arrow stays with the step before it, so a wrapped line never starts with one.
            title.append(add(el("span", "hop"),
                add(el("span", "mode"), icon(leg.mode), el("span", "", WORDS[leg.mode] || leg.mode)),
                index < route.legs.length - 1 ? el("span", "", "→") : null));
        });
        const where = changes(route.legs);
        const known = route.low !== null && route.high !== null;
        const chips = add(el("ul", "chips"), ...route.labels.map(label =>
            el("li", tone(label), label + (mixed && tone(label) === "good" ? " confirmed" : ""))));
        const trains = route.legs.filter(leg => leg.mode === "train").length;
        const warnings = [
            !route.labels.includes("Waiting list") ? "" : trains > 1
                ? "A train seat on this route is not confirmed: it is on the waiting list. You may not be able to travel on that train."
                : "The train seat is not confirmed: it is on the waiting list. You may not be able to travel on it.",
            !route.labels.includes("Seats not known") ? "" : trains > 1
                ? "We could not tell if every train on this route has seats. Check before you rely on it."
                : "We could not tell if the train has seats. Check before you rely on it.",
            !route.labels.includes("Fare not checked") ? ""
                : "The fare and seats were not checked. Check on IRCTC before you rely on it."].filter(Boolean);
        const details = add(el("details"), el("summary", "", "Show steps"),
            route.labels.includes("Separate tickets") ? el("p", "notice warning tickets",
                "These are separate tickets. If the first one runs late, the next one does not wait " +
                "and may not be refunded.") : null,
            timeline(route.legs));
        details.addEventListener("toggle", () => { details.firstChild.textContent = details.open ? "Hide steps" : "Show steps"; });
        return add(el("article", "card route-card"), title,
            where.length ? add(el("div", "changes"), ...where.map(line => el("p", "", line))) : null,
            add(el("div", "route-head"),
                add(el("div"), el("p", "price", known ? "about " + range(route.low, route.high) : "Price not known"),
                    el("p", "hint", "for " + people(count))),
                add(el("div"), el("p", "total-time", duration(route.minutes)), el("p", "hint", "total time"))),
            el("p", "", `Starts ${when(route.start)} · Ends ${when(route.end)}`),
            route.labels.length ? chips : null,
            ...warnings.map(text => el("p", "notice problem", text)),
            details);
    }

    function renderResults(response, request) {
        const body = el("div");
        try {
            const lists = ["options", "unpriced", "left_out", "missing", "notes"];
            if (!["options", "nothing"].includes(response?.status) || !lists.every(key => Array.isArray(response[key]))) {
                throw new BadAnswer();
            }
            const count = request.adults + (request.child_ages?.length || 0);
            add(body, el("p", "lead", `From ${request.start.label} to ${request.end.label}`),
                el("p", "hint", `${when(request.date, false)} · ${people(count)}`));
            if (response.missing.length) {
                body.append(add(el("div", "notice problem missing"), el("h3", "", "Could not be checked"),
                    list(response.missing),
                    ...Object.entries(response.links || {}).map(([label, url]) => link(url, label))));
            }
            body.append(...response.options.map(route => card(route, count, response.options.some(other => !other.sure))));
            if (response.unpriced.length) {
                body.append(el("h3", "results-group", "Price not known"),
                    ...response.unpriced.map(route => card(route, count)));
            }
            if (response.left_out.length) {
                body.append(el("h3", "results-group", "Left out"), list(response.left_out, "notes"));
            }
            if (response.notes.length) body.append(add(el("div", "notice"), list(response.notes)));
            body.append(add(el("div", "actions"), button("Edit form", "primary edit", editForm), discuss(response.discussion)));
        } catch {
            throw new BadAnswer();
        }
        $("results-heading").textContent = response.status === "options" ? "Your routes" : "No route found";
        $("results-body").replaceChildren(body);
    }

    // ---- Start ---------------------------------------------------------------------------

    childBoxes();
    showSummary();
    $("live-modes").append(icon("train"), icon("flight"));
    $("trip-vehicle").parentElement.addEventListener("animationiteration", () => driveVehicle(progress.vehicle));
    const today = new Date();
    $("date").min = new Date(today - today.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
    const changed = event => {
        if (event.target.id === "child_count") childBoxes();
        if (event.target.getAttribute("aria-invalid")) clearError(event.target);
        // The message about too many people sits on the count of children.
        if (/^(adults|child_age_\d)$/.test(event.target.id) && $("child_count").getAttribute("aria-invalid")) {
            clearError($("child_count"));
        }
        showSummary();
    };
    form.addEventListener("input", changed);
    form.addEventListener("change", changed);
    form.addEventListener("submit", find);
    for (const node of form.querySelectorAll("[data-step]")) {
        node.addEventListener("click", () => stepBy(node.dataset.step, Number(node.dataset.change)));
    }
    // Scrolling the page must never change a number box that still has the cursor.
    form.addEventListener("wheel", event => { if (event.target.type === "number") event.target.blur(); }, {passive: true});
    $("choose-edit").addEventListener("click", editForm);
})();
