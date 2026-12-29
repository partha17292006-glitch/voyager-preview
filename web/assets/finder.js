"use strict";
// Shared by the finder pages: place choice, steppers, errors, progress and the streamed answer.
// All data is inserted as text, never as HTML, and nothing typed is saved.
window.Finder = (() => {
    const {el, add, api, when, discuss} = window.Voyager;
    const WAIT_MS = 200000;
    const $ = id => document.getElementById(id);
    const value = id => $(id).value.trim();
    const BOXES = {child_ages: "child_count"};
    const SPOKEN = {waiting: "not started", active: "in progress", done: "done", stopped: "stopped"};
    const HINT = "This can take up to a minute.";

    function button(text, className, handler) {
        const node = el("button", className, text);
        node.type = "button";
        node.addEventListener("click", handler);
        return node;
    }

    const list = (items, className) => add(el("ul", className), ...items.map(item => el("li", "", item)));
    const people = count => count === 1 ? "1 person" : count + " people";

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

    function stepBy(id, change) {
        const input = $(id), [low, high] = id === "adults" ? [1, 9] : [0, 8];
        const number = Math.min(high, Math.max(low, (Number.parseInt(input.value, 10) || 0) + change));
        input.value = number;
        input.dispatchEvent(new Event("input", {bubbles: true}));
        const word = id === "adults" ? (number === 1 ? "adult" : "adults") : (number === 1 ? "child" : "children");
        $("traveler-count").textContent = number + " " + word;
    }

    /** Adults and children, with a message for each wrong box. */
    function travelers(data, errors) {
        data.adults = Number(value("adults"));
        if (!Number.isInteger(data.adults) || data.adults < 1 || data.adults > 9) {
            errors.adults = "Enter the number of adults, from 1 to 9.";
        }
        const ages = [...$("child-ages").querySelectorAll("input")].map(input => {
            const age = input.value.trim() === "" ? NaN : Number(input.value);
            if (!Number.isInteger(age) || age < 2 || age > 17) {
                errors[input.id] = "Enter this child's age, from 2 to 17. Do not count a child under 2.";
            }
            return age;
        });
        if (ages.length) data.child_ages = ages;
    }

    /** `page`: path, button, searching, couldNot, word, stages, read(), line(), trip(request), render(response). */
    function start(page) {
        const form = $("finder-form");
        const state = {request: null, busy: false, stages: {}};

        function clearError(input) {
            $(input.id + "-error")?.remove();
            input.removeAttribute("aria-invalid");
            input.removeAttribute("aria-describedby");
        }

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

        function showErrors(errors) {
            if ($("form-view").hidden) show("form");
            for (const input of form.querySelectorAll("[aria-invalid]")) clearError(input);
            $("check-problem").hidden = true;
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
            summary.hidden = !Object.keys(errors).length;
            const first = form.querySelector("[aria-invalid]");
            (first || $("form-heading")).focus();
            first?.scrollIntoView({block: "center"});
        }

        /** The server's field errors. Its own checks give plain words. Type checks carry a `type`. */
        function fieldErrors(detail) {
            const errors = {};
            for (const item of detail) {
                const loc = Array.isArray(item?.loc) ? item.loc : [];
                const at = loc.indexOf("form");
                const name = String(at >= 0 && loc.length > at + 1 ? loc[at + 1] : loc.at(-1));
                errors[BOXES[name] || name] = !item?.type && typeof item?.msg === "string"
                    ? item.msg : "Please check this box.";
            }
            return errors;
        }

        function waitText(seconds) {
            const number = Number(seconds);
            if (!(number > 0)) return "";
            if (number < 90) return " Try again in " + Math.ceil(number) + " seconds.";
            if (number < 5400) return " Try again in " + Math.ceil(number / 60) + " minutes.";
            return " Try again in " + Math.ceil(number / 3600) + " hours.";
        }

        function problemText({code, detail, retry}) {
            const said = typeof detail === "string" ? detail : "";
            const texts = {
                401: "You're signed out. Sign in again in another tab, then come back. Keep this tab open.",
                403: "Voyager needs to be reloaded. You may have signed in as someone else. You will need to fill the form again.",
                429: (said || "Voyager is busy.") + waitText(retry),
                503: said || "This search is not available just now. Please try again later.",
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

        function setBusy(busy, label = page.button) {
            state.busy = busy;
            $("find").disabled = busy;
            $("find").textContent = label;
        }

        async function submit(event) {
            event.preventDefault();
            if (state.busy) return;
            const {data, errors} = page.read();
            const typed = value("place");
            if (typed.length < 2) errors.place = "Enter at least 2 letters of the place.";
            if (Object.keys(errors).length) return showErrors(errors);
            showErrors({});
            setBusy(true, "Finding places…");
            const answer = await lookUp(typed);
            setBusy(false);
            if (answer.failure && answer.failure.code !== 422) {
                const box = $("check-problem");
                box.replaceChildren(...problemBox(answer.failure).childNodes);
                box.hidden = false;
                box.scrollIntoView({block: "nearest"});
                return;
            }
            if (!answer.places?.length) {
                return showErrors({place: "We couldn't find this place in India. Check the spelling, or add the district or state."});
            }
            const search = place => { state.request = {place, ...data}; run(); };
            if (answer.places.length === 1) return search(answer.places[0]);
            const holder = add(el("div", "choices"), ...answer.places.map(place =>
                button(place.label, "", () => search(place))));
            $("choose-body").replaceChildren(add(el("div", "card choice"), el("h3", "", "Where: " + typed), holder));
            open("choose");
        }

        // ---- Progress: the stage comes from the event's kind, never from its words.

        function setStage(key, mark) {
            const stage = state.stages[key];
            stage.mark = mark;
            stage.row.className = mark;
            stage.spoken.textContent = ", " + SPOKEN[mark];
            stage.note.textContent = mark === "stopped" ? "Stopped" : stage.words[mark];
        }

        function resetProgress() {
            state.stages = {};
            $("stages").replaceChildren(...page.stages.map(words => {
                const row = el("li"), mark = el("span", "stage-mark");
                const spoken = el("span", "visually-hidden"), note = el("p", "stage-note");
                mark.setAttribute("aria-hidden", "true");
                add(row, mark, add(el("div", "stage-head"), add(el("p", "stage-name", words.name), spoken), note));
                state.stages[words.kind] = {row, spoken, note, words};
                setStage(words.kind, "waiting");
                return row;
            }));
            const [where, dates, detail] = page.trip(state.request);
            $("trip-from").textContent = where;
            $("trip-from").title = state.request.place.label;
            $("trip-to").textContent = dates;
            $("trip-when").textContent = detail;
            $("progress-hint").textContent = HINT;
            $("stage-said").textContent = "";
            $("trip-card").classList.remove("halted");
        }

        function progressEvent(event) {
            if (event.kind === "queue") {
                $("progress-hint").textContent = event.status === "running" ? "Waiting for a free place." : HINT;
                return;
            }
            if (!Object.hasOwn(state.stages, event.kind)) return;
            const stage = state.stages[event.kind];
            setStage(event.kind, event.status === "running" ? "active" : "done");
            $("stage-said").textContent = `${stage.words.name}: ${stage.note.textContent}`;
        }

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
                    let frame = null;
                    try { frame = JSON.parse(line); } catch { /* handled below */ }
                    if (frame?.turn_id !== runId) return {failure: {code: "unreadable"}};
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
            resetProgress();
            $("run-problem").replaceChildren();
            $("progress-heading").textContent = page.searching;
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
                const response = await api(page.path + "/stream", {run_id: runId, form: state.request}, controller.signal);
                const answer = response.ok ? await readStream(response, runId) : {failure: await httpFailure(response)};
                failure = answer.failure;
                if (!failure) {
                    try {
                        const {title, body} = page.render(answer.response, state.request);
                        body.append(add(el("div", "actions"), button("Edit form", "primary edit", editForm),
                            discuss(answer.response.discussion)));
                        $("results-heading").textContent = title;
                        $("results-body").replaceChildren(body);
                        open("results");
                    } catch {
                        failure = {code: "unreadable"};
                    }
                }
            } catch {
                failure = {code: timedOut ? "timeout" : "dropped"};
            } finally {
                clearInterval(clock);
                clearTimeout(limit);
                setBusy(false);
            }
            if (!failure) return;
            if (failure.code === 422 && Array.isArray(failure.detail)) return showErrors(fieldErrors(failure.detail));
            // The progress page stays, so the reason and the stage that stopped can be read.
            $("progress-heading").textContent = page.couldNot;
            $("trip-card").classList.add("halted");
            for (const [key, stage] of Object.entries(state.stages)) if (stage.mark === "active") setStage(key, "stopped");
            $("progress-hint").textContent = "Search stopped.";
            $("run-problem").replaceChildren(problemBox(failure,
                [401, 403].includes(failure.code) ? null : button("Try again", "primary retry", run),
                button("Edit form", "secondary edit", editForm)));
        }

        const summary = () => {
            Voyager.searchSummary(form);
            $("more-line").textContent = page.line() || "No limits set";
        };
        const changed = event => {
            if (event.target.id === "child_count") childBoxes();
            if (event.target.getAttribute("aria-invalid")) clearError(event.target);
            if (/^(adults|child_age_\d)$/.test(event.target.id) && $("child_count")?.getAttribute("aria-invalid")) {
                clearError($("child_count"));
            }
            summary();
        };
        if ($("child_count")) childBoxes();
        summary();
        const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
        for (const [name, text] of [["viewBox", "0 0 24 24"], ["class", "glyph"], ["aria-hidden", "true"]]) {
            icon.setAttribute(name, text);
        }
        path.setAttribute("d", page.icon);
        icon.append(path);
        $("trip-vehicle").append(icon);
        const now = new Date();
        const today = new Date(now - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
        for (const input of form.querySelectorAll('input[type="date"]')) input.min = today;
        form.addEventListener("input", changed);
        form.addEventListener("change", changed);
        form.addEventListener("submit", submit);
        for (const node of form.querySelectorAll("[data-step]")) {
            node.addEventListener("click", () => stepBy(node.dataset.step, Number(node.dataset.change)));
        }
        form.addEventListener("wheel", event => { if (event.target.type === "number") event.target.blur(); }, {passive: true});
        $("choose-edit").addEventListener("click", editForm);
    }

    return {$, value, list, people, travelers, start, when};
})();
