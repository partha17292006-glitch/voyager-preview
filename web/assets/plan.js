"use strict";
// Plan My Trip. All data is inserted as text, never as HTML.
(() => {
    const accountId = document.documentElement.dataset.account;
    const WAIT_MS = 200000;
    const BUDGETS = [
        ["total", "Total for the trip", "Flights, hotel and itinerary together."],
        ["flights", "Flights", "Going and coming back."],
        ["hotel", "Hotel", "The whole stay."],
        ["itinerary", "Itinerary", "Food, tickets, sightseeing cars and airport cars. These are estimates, and we check the higher one."]
    ];
    const STATUSES = ["plans", "nothing_fits", "search_failed", "ai_failed", "check_form"];
    const COST_NAMES = {Accommodation: "Hotel", Flights: "Flights"};
    const BOX_NAMES = {total: "Total", flights: "Flights", hotel: "Hotel", itinerary: "Itinerary"};
    const WISH_WORDS = {met: "Met", not_met: "Not met", cannot_confirm: "Can't confirm"};

    const $ = id => document.getElementById(id);
    const form = $("plan-form");
    const state = {runId: null, body: null, checked: null, busy: false};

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

    function button(text, className, handler) {
        const node = el("button", className, text);
        node.type = "button";
        node.addEventListener("click", handler);
        return node;
    }

    function list(items, className) {
        return items.length ? add(el("ul", className), ...items.map(item => el("li", "", item))) : null;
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

    // ---- Money and dates -----------------------------------------------------------------

    // The same text as trip_agent.form.rupees: two decimals only when there are paise.
    function rupees(minor) {
        return "₹" + (minor / 100).toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2}).replace(/\.00$/, "");
    }

    const range = (low, high) => low === high ? rupees(high) : rupees(low) + " to " + rupees(high);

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

    const moment = value => new Date(value).toLocaleString("en-GB", {day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"});

    // ---- The form ------------------------------------------------------------------------

    function field(id, label, control) {
        control.id = control.name = id;
        const tag = el("label", "", label);
        tag.htmlFor = id;
        return add(el("div", "field"), tag, control);
    }

    function select(choices, value) {
        const node = el("select");
        for (const [key, text] of choices) node.append(new Option(text, key, key === value, key === value));
        return node;
    }

    function numberBox(min, max) {
        const node = el("input");
        Object.assign(node, {type: "number", inputMode: "numeric", min, max, step: 1});
        return node;
    }

    // A text box has no spinner, so neither an arrow key nor the mouse wheel can fill it. The script checks the limits.
    function textBox() {
        const node = el("input");
        Object.assign(node, {type: "text", inputMode: "numeric"});
        return node;
    }

    function moneyBox() {
        const node = textBox();
        node.dataset.money = "true";
        return node;
    }

    function buildBudgets() {
        for (const [name, title, help] of BUDGETS) {
            const box = el("fieldset", "budget");
            const own = field(name + "_percent", "Your percentage", textBox());
            own.hidden = true;
            const amount = moneyBox();
            amount.setAttribute("aria-describedby", name + "_help " + name + "_limit");
            const hint = el("p", "hint", help);
            hint.id = name + "_help";
            const limit = el("p", "limit");
            limit.id = name + "_limit";
            add(box, el("legend", "", title), hint, add(el("div", "grid"),
                field(name + "_amount", "Amount (₹)", amount),
                field(name + "_basis", "For", select([["group", "Whole group"], ["person", "Each person"]], "group")),
                field(name + "_flex", "Flexibility", select([["0", "Strict"], ["5", "5%"], ["10", "10%"],
                    ["15", "15%"], ["20", "20%"], ["own", "Own percentage"]], "0")),
                own), limit);
            $(name === "total" ? "budgets" : "budget-more").append(box);
        }
    }

    function childBoxes() {
        const count = Number($("child_count").value), holder = $("child-ages");
        while (holder.children.length > count) holder.lastElementChild.remove();
        for (let i = holder.children.length; i < count; i++) {
            holder.append(field("child_age_" + i, "Age of child " + (i + 1), numberBox(0, 17)));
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
    // An unfinished entry in a number or date box reads as empty, so it must not pass for "skipped".
    const unreadable = id => $(id).validity.badInput;

    /** The number in a box, or NaN. Money may be written as 15,000 or ₹1,50,000. */
    function numberIn(id) {
        const input = $(id);
        let text = value(id);
        if (input.type === "number") return Number(text);
        if (input.dataset.money) {
            text = text.replace(/\s/g, "").replace(/^₹/, "");
            // Commas only where thousands or lakhs go, so "12,5" is not read as 125.
            if (/^(\d{1,3}(,\d{3})+|\d{1,2}(,\d\d)*,\d{3})$/.test(text)) text = text.replaceAll(",", "");
        }
        return /^\d+$/.test(text) ? Number(text) : NaN;
    }

    function whole(id, min, max, errors, message) {
        const number = numberIn(id);
        if (unreadable(id) || !Number.isInteger(number) || number < min || number > max || value(id) === "") {
            errors[id] = message;
        }
        return number;
    }

    function travelers() {
        const adults = Number(value("adults"));
        return Number.isInteger(adults) && adults >= 1 && adults <= 9 ? adults + Number($("child_count").value) : null;
    }

    /** The most a filled budget box allows, or which entry has to be put right first.
        Mirrors trip_agent.form.limit_minor: amount x people x (100 + percent), in paise. */
    function limitOf(name) {
        const amount = numberIn(name + "_amount");
        if (!(Number.isInteger(amount) && amount >= 1 && amount <= 1e8)) return {check: "amount"};
        const own = $(name + "_flex").value === "own";
        const percent = own ? numberIn(name + "_percent") : Number($(name + "_flex").value);
        const count = $(name + "_basis").value === "person" ? travelers() : 1;
        if (count === null) return {check: "adults"};
        if (!(percent >= 0 && percent <= 100)) return {check: "percentage"};
        return {limit: rupees(amount * count * (100 + percent))};
    }

    function showLimits() {
        const messages = {adults: "Enter the number of adults to see the limit.",
            percentage: "Enter a whole percentage from 0 to 100."};
        for (const [name] of BUDGETS) {
            $(name + "_percent").parentElement.hidden = $(name + "_flex").value !== "own";
            const {limit, check} = limitOf(name);
            $(name + "_limit").textContent = limit ? "Never above " + limit : messages[check] || "";
        }
    }

    // ---- The short lines that say what has been filled in ---------------------------------

    function budgetPhrase(name) {
        if (!value(name + "_amount")) {
            const chosen = $(name + "_flex").value !== "0" || $(name + "_basis").value !== "group";
            return chosen ? BOX_NAMES[name] + ": No limit set" : "";
        }
        const {limit, check} = limitOf(name);
        return limit ? `${BOX_NAMES[name]} never above ${limit}` : `${BOX_NAMES[name]}: check the ${check}`;
    }

    function spendPhrase() {
        if (!value("daily_spend")) return "";
        const amount = numberIn("daily_spend");
        return amount >= 1 && amount <= 1e7 ? rupees(amount * 100) + " a day each" : "Spending: check the amount";
    }

    const choice = id => $(id).value ? $(id).selectedOptions[0].text.replace(/ \(.*/, "") : "";
    const small = word => word === "Wi-Fi" ? word : word.toLowerCase();
    const capital = line => line && line[0].toUpperCase() + line.slice(1);

    function tripDates() {
        const [leave, back] = ["leave", "back"].map(id => localDate(value(id)));
        const short = date => date.toLocaleDateString("en-GB", {day: "numeric", month: "short", timeZone: "UTC"});
        if (!leave || !back) return leave ? "Leaving " + short(leave) : back ? "Back " + short(back) : "";
        const sameMonth = value("leave").slice(0, 7) === value("back").slice(0, 7);
        return (sameMonth ? leave.getUTCDate() : short(leave)) + " to " + short(back);
    }

    function showSummaries() {
        const flight = [small(choice("cabin")), choice("leave_window") && small(choice("leave_window")) + " out",
            choice("back_window") && small(choice("back_window")) + " back", $("nonstop").checked ? "nonstop" : ""];
        $("flights-line").textContent = capital(flight.filter(Boolean).join(", ")) || "Any flight";
        const stay = [small(choice("hotel_type")), ...[...form.querySelectorAll('[name="facilities"]:checked')]
            .map(box => small(box.parentElement.textContent.trim()))];
        $("stay-line").textContent = capital(stay.filter(Boolean).join(", ")) || "Any place";
        const pace = $("pace").value === "balanced" ? "" : $("pace").value + " pace";
        const wishes = [value("interests"), pace, value("notes") ? "your own note" : ""];
        $("wishes-line").textContent = capital(wishes.filter(Boolean).join(", ")) || "Balanced pace";

        const [total, ...parts] = BUDGETS.map(([name]) => budgetPhrase(name));
        $("budget-line").textContent = [...parts, spendPhrase()].filter(Boolean).join(" · ") || "No limit set";

        const short = text => text.length > 30 ? text.slice(0, 29) + "…" : text;
        const from = short(value("origin")), to = short(value("destination"));
        const route = from && to ? `${from} to ${to}` : from ? "From " + from : to ? "To " + to : "Where to?";
        const adults = Number(value("adults")), children = Number($("child_count").value);
        const who = [travelers() === null ? "" : adults + (adults === 1 ? " adult" : " adults"),
            children ? children + (children === 1 ? " child" : " children") : ""].filter(Boolean).join(", ");
        const budget = value("total_amount") ? total : [total, ...parts].filter(Boolean).join(" · ");
        $("trip-line").textContent = [route, tripDates(), who, budget || "No budget limit"].filter(Boolean).join(" · ");
    }

    function readForm() {
        const errors = {}, data = {};
        for (const [id, message] of [["origin", "Enter where you start."], ["destination", "Enter where you are going."],
                                     ["leave", "Choose the leaving date."], ["back", "Choose the return date."]]) {
            data[id] = value(id);
            if (!data[id]) errors[id] = message;
        }
        data.adults = whole("adults", 1, 9, errors, "Enter the number of adults, from 1 to 9.");
        for (const id of ["origin_airport", "destination_airport"]) {
            const code = value(id).toUpperCase();
            if (code && !/^[A-Z]{3}$/.test(code)) errors[id] = "An airport code is three letters, such as DEL.";
            else if (code) data[id] = code;
        }
        const ages = [...$("child-ages").querySelectorAll("input")].map(input =>
            whole(input.id, 0, 17, errors, "Enter this child's age, or choose fewer children."));
        if (ages.length) data.child_ages = ages;
        for (const [name] of BUDGETS) {
            const id = name + "_amount";
            if (!value(id)) continue;
            const amount = whole(id, 1, 1e8, errors, "Enter a whole amount in rupees, up to 10 crore.");
            const flex = $(name + "_flex").value;
            const percent = flex === "own" ? whole(name + "_percent", 0, 100, errors,
                "Enter a whole percentage from 0 to 100.") : Number(flex);
            data[name] = {amount, basis: $(name + "_basis").value, percent};
        }
        if (value("daily_spend")) {
            data.daily_spend = whole("daily_spend", 1, 1e7, errors, "Enter a whole amount in rupees.");
        }
        for (const id of ["cabin", "leave_window", "back_window", "hotel_type", "interests", "notes"]) {
            if (value(id)) data[id] = value(id);
        }
        data.nonstop = $("nonstop").checked;
        data.facilities = [...form.querySelectorAll('[name="facilities"]:checked')].map(box => box.value);
        data.pace = $("pace").value;
        return {data, errors};
    }

    // ---- Errors beside their boxes -------------------------------------------------------

    const boxFor = key => $(BOX_NAMES[key] ? key + "_amount" : key === "child_ages" ? "child_count" : key);

    function clearError(input) {
        $(input.id + "-error")?.remove();
        input.removeAttribute("aria-invalid");
        const rest = (input.getAttribute("aria-describedby") || "").split(" ").filter(id => id && id !== input.id + "-error");
        if (rest.length) input.setAttribute("aria-describedby", rest.join(" "));
        else input.removeAttribute("aria-describedby");
    }

    function clearErrors() {
        for (const input of form.querySelectorAll("[aria-invalid]")) clearError(input);
        $("form-summary").hidden = $("check-problem").hidden = true;
    }

    function showErrors(errors) {
        clearErrors();
        const loose = [], marked = [];
        for (const [key, message] of Object.entries(errors)) {
            const input = boxFor(key);
            if (!input || !form.contains(input)) { loose.push(message); continue; }
            const note = el("p", "error", message);
            note.id = input.id + "-error";
            (input.closest(".stepper") || input).after(note);
            input.setAttribute("aria-invalid", "true");
            input.setAttribute("aria-describedby",
                [input.getAttribute("aria-describedby"), note.id].filter(Boolean).join(" "));
            if (input.closest("details")) input.closest("details").open = true;
            // A place we could not match to an airport needs the code boxes in view.
            if (key === "origin" || key === "destination") $("airports").open = true;
            marked.push(input);
        }
        const summary = $("form-summary");
        summary.replaceChildren(el("p", "", marked.length
            ? "Please fix " + (marked.length === 1 ? "the box" : "the " + marked.length + " boxes") + " marked below."
            : "Please correct the form."));
        if (loose.length) summary.append(list(loose));
        summary.hidden = false;
        const first = [...form.querySelectorAll("[aria-invalid]")][0];
        (first || $("form-heading")).focus();
        first?.scrollIntoView({block: "center"});
    }

    // ---- Keeping what was typed ----------------------------------------------------------

    const draftKey = "voyager-plan-draft:" + (accountId || "local");

    function saveDraft() {
        const values = {};
        for (const input of form.querySelectorAll("input, select, textarea")) {
            if (input.name === "facilities") continue;
            values[input.id] = input.type === "checkbox" ? input.checked : input.value;
        }
        const facilities = [...form.querySelectorAll('[name="facilities"]:checked')].map(box => box.value);
        store(draftKey, JSON.stringify({values, facilities, runId: state.runId, body: state.body}));
    }

    function restoreDraft() {
        try {
            // Another account's unfinished form must not stay in this tab.
            for (const key of Object.keys(sessionStorage)) {
                if (key.startsWith("voyager-plan-draft:") && key !== draftKey) sessionStorage.removeItem(key);
            }
            const draft = JSON.parse(stored(draftKey));
            if (!draft) return;
            $("child_count").value = draft.values.child_count;
            childBoxes();
            for (const [id, saved] of Object.entries(draft.values)) {
                const input = $(id);
                if (!input) continue;
                if (input.type === "checkbox") input.checked = saved;
                else input.value = saved;
            }
            for (const box of form.querySelectorAll('[name="facilities"]')) box.checked = draft.facilities.includes(box.value);
            Object.assign(state, {runId: draft.runId, body: draft.body});
            $("airports").open = Boolean(value("origin_airport") || value("destination_airport"));
        } catch { /* an unreadable draft starts an empty form */ }
    }

    function changedFromStart(control) {
        if (control.type === "checkbox") return control.checked !== control.defaultChecked;
        if (!control.options) return control.value !== control.defaultValue;
        const first = [...control.options].find(option => option.defaultSelected) || control.options[0];
        return control.value !== first.value;
    }

    /** A closed part that holds something opens, so nothing filled in earlier is out of sight. */
    function openFilled() {
        for (const part of form.querySelectorAll("details.part, #budget-parts")) {
            if ([...part.querySelectorAll("input, select, textarea")].some(changedFromStart)) part.open = true;
        }
    }

    // ---- Views and failures --------------------------------------------------------------

    function show(view) {
        for (const name of ["form", "confirm", "progress", "results"]) $(name + "-view").hidden = name !== view;
        $("saved-view").hidden = view === "confirm" || view === "progress";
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
            401: "You're signed out. Sign in again in another tab, then come back. Your form is kept.",
            403: "Voyager needs to be reloaded. You may have signed in as someone else. Your form is kept.",
            409: "This request was already used for a different form. Try again to send it as a new one.",
            429: (said || "Voyager is busy.") + waitText(retry),
            503: said || "Trip planning is not available just now. Please try again later.",
            timeout: "This is taking too long, so we stopped waiting. Try again. A finished plan will not be searched twice.",
            dropped: "The connection dropped. Check your internet, then try again.",
            unreadable: "We couldn't read the answer. Please try again."
        };
        return texts[code] || "Something went wrong on our side. Please try again.";
    }

    function problemBox(failure, retry) {
        const box = add(el("div", "notice problem"), el("p", "", problemText(failure)));
        const actions = el("div", "actions");
        if (failure.code === 401) {
            const link = el("a", "secondary", "Sign in (opens a new tab)");
            Object.assign(link, {href: "/", target: "_blank", rel: "noopener"});
            actions.append(link);
        }
        if (failure.code === 403) actions.append(button("Reload page", "secondary", () => location.reload()));
        if (retry) actions.append(button("Try again", "primary retry", retry));
        return add(box, actions);
    }

    async function httpFailure(response) {
        const data = await response.json().catch(() => null);
        return {code: response.status, detail: data?.detail, retry: response.headers.get("Retry-After")};
    }

    // ---- Checking the form ---------------------------------------------------------------

    function formProblem(failure) {
        const box = $("check-problem");
        box.replaceChildren(...problemBox(failure).childNodes);
        box.hidden = false;
        box.scrollIntoView({block: "nearest"});
    }

    function fromValidation(detail) {
        const errors = {};
        for (const item of detail) errors[item.loc?.[1] || "form"] = "Please check this box.";
        return errors;
    }

    async function check(event) {
        event.preventDefault();
        if (state.busy) return;
        const {data, errors} = readForm();
        if (Object.keys(errors).length) return showErrors(errors);
        clearErrors();
        state.busy = true;
        $("check").disabled = true;
        $("check").textContent = "Checking…";
        try {
            const response = await api("/plan/check", data);
            if (!response.ok) {
                const failure = await httpFailure(response);
                if (failure.code === 422 && Array.isArray(failure.detail)) return showErrors(fromValidation(failure.detail));
                return formProblem(failure);
            }
            const checked = await response.json().catch(() => null);
            if (!checked?.errors || !Array.isArray(checked.warnings)) return formProblem({code: "unreadable"});
            if (Object.keys(checked.errors).length) return showErrors(checked.errors);
            if (!checked.route) return formProblem({code: "unreadable"});
            state.checked = data;
            confirm(data, checked);
        } catch {
            formProblem({code: "dropped"});
        } finally {
            state.busy = false;
            $("check").disabled = false;
            $("check").textContent = "Check my trip";
        }
    }

    function confirm(data, checked) {
        const {route} = checked;
        const children = data.child_ages?.length || 0;
        const who = data.adults + (data.adults === 1 ? " adult" : " adults")
            + (children ? ", " + children + (children === 1 ? " child" : " children") : "");
        const summary = add(el("div", "card"),
            el("h3", "", data.origin + " to " + data.destination),
            el("p", "", when(data.leave, false) + " to " + when(data.back, false) + " · " + who),
            el("h4", "", "Airports we will use"),
            list([`From ${data.origin}: ${route.origin_name} (${route.origin_code})`,
                  `To ${data.destination}: ${route.destination_name} (${route.destination_code})`]),
            el("p", "hint", "Not the right airport? Edit the form and enter its three-letter code."));
        const limits = add(el("div", "card"), el("h4", "", "Your limits"), checked.budget.length
            ? list(checked.budget.map(line => `${BOX_NAMES[line.name]}: ${rupees(line.amount_minor)}`
                + (line.percent ? ` plus ${line.percent}%` : ", strict") + `. Never above ${rupees(line.limit_minor)}.`))
            : el("p", "", "No budget set."));
        const warnings = checked.warnings.length
            ? add(el("div", "notice warning"), list(checked.warnings)) : null;
        $("confirm-body").replaceChildren(...[summary, warnings, limits].filter(Boolean));
        open("confirm");
    }

    // ---- Planning ------------------------------------------------------------------------

    function stepRow(event, rows) {
        let row = rows.get(event.node);
        if (!row) {
            row = add(el("li"), el("span", "step-title"), el("span", "step-state"));
            rows.set(event.node, row);
            $("steps").append(row);
        }
        const title = event.node === "replay" ? "Loading your saved plans" : String(event.title);
        const [kind, word] = event.status === "running" ? ["running", "Working"]
            : event.status === "failed" ? ["failed", "Didn't work"] : ["done", "Done"];
        row.className = kind;
        row.firstChild.textContent = title;
        row.lastChild.textContent = word;
    }

    class Unreadable extends Error {}

    /** Read the lines of the answer. Returns {response} or {failure}; a cut connection returns neither. */
    async function readStream(response, runId) {
        const reader = response.body.getReader(), decoder = new TextDecoder(), rows = new Map();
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
                // Only the main steps. Those inside them are details of one search.
                if (frame.type === "step" && !frame.parent) stepRow(frame, rows);
            }
            if (chunk.done) return {failure: {code: "dropped"}};
        }
    }

    function start() {
        const body = JSON.stringify(state.checked);
        if (body !== state.body || !state.runId) Object.assign(state, {body, runId: crypto.randomUUID()});
        saveDraft();
        run();
    }

    async function run() {
        if (state.busy) return;
        state.busy = true;
        $("steps").replaceChildren();
        $("run-problem").replaceChildren();
        $("progress-heading").textContent = "Planning your trip";
        $("progress-hint").hidden = false;
        open("progress");
        const started = Date.now();
        const tick = () => {
            const seconds = Math.floor((Date.now() - started) / 1000);
            $("elapsed").textContent = `Time so far: ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
        };
        tick();
        const clock = setInterval(tick, 1000);
        const controller = new AbortController();
        let timedOut = false;
        const limit = setTimeout(() => { timedOut = true; controller.abort(); }, WAIT_MS);
        let failure;
        try {
            const response = await api("/plan/stream", {run_id: state.runId, form: state.checked}, controller.signal);
            const answer = response.ok ? await readStream(response, state.runId) : {failure: await httpFailure(response)};
            if (answer.failure) failure = answer.failure;
            else {
                const {response: result} = answer;
                renderResults(result);
                stepsTaken();
                if (["ai_failed", "search_failed"].includes(result.status)) showFailedRun(result);
                else open("results");
                if (answer.response.status === "plans") {
                    state.runId = null;  // finished, so starting again makes new plans
                    saveDraft();
                    loadSaved();
                }
            }
        } catch (error) {
            failure = {code: timedOut ? "timeout"
                : error instanceof Unreadable || error instanceof BadAnswer ? "unreadable" : "dropped"};
        } finally {
            clearInterval(clock);
            clearTimeout(limit);
            state.busy = false;
        }
        if (failure) runFailed(failure);
    }

    function runFailed(failure) {
        if (failure.code === 409) state.runId = null;
        const again = [401, 403].includes(failure.code) ? null
            : () => { if (!state.runId) start(); else run(); };
        const box = problemBox(failure, again);
        box.querySelector(".actions").append(button("Edit form", "secondary edit", editForm));
        showStopped(box);
    }

    /** The progress page stays, so the reason and the step that stopped can be read. */
    function showStopped(box) {
        $("progress-heading").textContent = "We couldn't finish your plans";
        $("progress-hint").hidden = true;
        for (const row of $("steps").querySelectorAll(".running")) {
            row.className = "stopped";
            row.lastChild.textContent = "Stopped";
        }
        $("run-problem").replaceChildren(box);
    }

    /** An answer without plans because a search or the AI failed. What was found is one press away. */
    function showFailedRun(response) {
        const reason = response.status === "ai_failed" ? "The AI could not suggest plans just now." : response.message;
        const why = response.notes.filter(note => note.startsWith("Why it stopped:"));
        const box = add(el("div", "notice problem"), el("p", "", reason), ...why.map(note => el("p", "", note)),
            add(el("div", "actions"), button("Try again", "primary retry", run),
                button("See what we found", "secondary found-button", () => open("results")),
                button("Edit form", "secondary edit", editForm)));
        showStopped(box);
    }

    /** A run that answered at once still shows what was done. */
    function stepsTaken() {
        const rows = [...$("steps").children].map(row => row.cloneNode(true));
        if (rows.length) {
            $("results-body").append(add(el("details", "steps-taken"), el("summary", "", "Steps we took"),
                add(el("ol", "steps"), ...rows)));
        }
    }

    // ---- Results -------------------------------------------------------------------------

    function link(url, text) {
        let parsed;
        try { parsed = new URL(url); } catch { return null; }
        if (!["http:", "https:"].includes(parsed.protocol)) return null;
        const node = el("a", "source-link", text);
        Object.assign(node, {href: parsed.href, target: "_blank", rel: "noopener noreferrer"});
        return node;
    }

    const section = (title, ...children) => add(el("section", "plan-detail"), el("h4", "", title), ...children);

    function costs(card) {
        const rows = card.trip.expenses.map(row => add(el("div", "expense"),
            el("span", "", COST_NAMES[row.name] || row.name),
            el("strong", "", row.kind === "unknown" ? "Not estimated" : range(row.low_minor, row.high_minor)),
            el("small", "", row.basis)));
        return section("What it costs", ...rows);
    }

    function budgetBoxes(card) {
        if (!card.checks.length) return null;
        const boxes = card.checks.map(check => add(el("li", check.over_amount_minor ? "over" : ""),
            el("strong", "", BOX_NAMES[check.name] + ": " + rupees(check.cost_minor)),
            el("span", "", `Your amount ${rupees(check.amount_minor)}. Never above ${rupees(check.limit_minor)}.`),
            el("span", "used", check.over_amount_minor
                ? "Extra used: " + rupees(check.over_amount_minor) : "Within your amount")));
        return section("Your budget", add(el("ul", "boxes"), ...boxes));
    }

    function wishes(card) {
        if (!card.wishes.length) return null;
        const items = card.wishes.map(wish => add(el("li"),
            el("span", "status " + (wish.status === "met" ? "met" : ""), WISH_WORDS[wish.status] || "Can't confirm"),
            el("span", "", wish.text),
            wish.quote ? el("q", "", wish.quote) : null));
        return section("Your wishes", add(el("ul", "wishes"), ...items));
    }

    const stopText = stops => !stops ? "Nonstop" : stops === 1 ? "1 stop" : stops + " stops";

    function leg(title, departure, arrival, stops, numbers, fare) {
        return add(el("div", "leg"),
            add(el("div", "option-head"), el("h5", "", title), el("span", "option-price", rupees(Math.round(fare * 100)))),
            el("p", "", `${when(departure)} to ${when(arrival)}`),
            el("p", "option-meta", [stopText(stops), numbers.join(", ")].filter(Boolean).join(" · ")));
    }

    function flights(card) {
        const flight = card.trip.flight;
        const first = flight.stops + 1, split = flight.numbers.length === first + flight.return_stops + 1;
        // The details cover both ways and the airport cars, so they stay in one list.
        const details = flight.details.map(item => item === "Return" ? "Coming back" : item);
        return section("Flights",
            leg("Going: " + card.out_airline, flight.departure, flight.arrival, flight.stops,
                split ? flight.numbers.slice(0, first) : [], card.out_price),
            leg("Coming back: " + card.back_airline, flight.return_departure, flight.return_arrival, flight.return_stops,
                split ? flight.numbers.slice(first) : flight.numbers, card.back_price),
            details.length ? add(el("details"), el("summary", "", "Flight details"), list(details)) : null,
            link(flight.source_url, "See flights going"), link(card.back_link, "See flights coming back"));
    }

    function hotel(card) {
        const stay = card.trip.hotel;
        const facts = [stay.rating == null ? null : "Rated " + stay.rating + " out of 5",
            rupees(card.hotel_minor) + " for the whole stay",
            stay.tax_inclusive ? "Taxes included" : "Taxes not included, so the final bill may be higher"];
        return section("Hotel", el("h5", "", stay.title), el("p", "", facts.filter(Boolean).join(" · ")),
            stay.amenities.length ? el("p", "option-meta", stay.amenities.join(", ")) : null,
            link(stay.source_url, "View hotel"));
    }

    function dayPlan(card) {
        const days = card.trip.days.map(day => {
            const visits = day.visits.map(visit => add(el("li"),
                el("span", "visit-time", `${visit.start} to ${visit.end}`),
                el("span", "", card.trip.places[visit.activity_id] || "Visit")));
            return add(el("div", "day"),
                el("h5", "", day.on_date ? when(day.on_date, false) : "Day " + day.day),
                visits.length ? add(el("ul", "visits"), ...visits) : el("p", "option-meta", "Free time"),
                ...day.notes.map(note => el("p", "day-note", note)));
        });
        return section("Day by day", ...days);
    }

    const PARTS = [["morning", "Morning"], ["lunch", "Lunch"], ["afternoon", "Afternoon"],
        ["evening", "Evening"], ["dinner", "Dinner"], ["night", "After dinner"]];
    const KIND_WORDS = {arrival: "Arrival day", full: "Full day", rest: "Rest day", departure: "Departure day"};
    const OPEN_DAYS = 10;  // a longer trip opens its first day only, so the titles stay easy to scan

    const FREE_MINUTES = 90;  // a shorter gap is only waiting, not free time
    const minuteOf = text => Number(text.slice(0, 2)) * 60 + Number(text.slice(3, 5));
    const DAY = 1440;
    const beginOf = stop => minuteOf(stop.start) + (stop.next_day ? DAY : 0);
    const finishOf = stop => {  // an end before the start is after midnight
        const end = minuteOf(stop.end) + (stop.next_day ? DAY : 0);
        return end <= beginOf(stop) ? end + DAY : end;
    };
    const clock = minutes => [Math.floor(minutes / 60) % 24, minutes % 60].map(n => String(n).padStart(2, "0")).join(":");

    function duration(minutes) {
        const hours = Math.floor(minutes / 60), rest = minutes % 60;
        return [hours ? hours + " h" : "", rest || !hours ? rest + " min" : ""].filter(Boolean).join(" ");
    }

    /** What the group pays to get in, using only the numbers the server counted. */
    function ticketText(stop, party, counted) {
        const listed = (stop.price || "").trim();
        if (["free", "free entry", "free admission"].includes(listed.toLowerCase())) return "Ticket: free";
        const said = listed ? `Ticket listed as ${listed}` : "Ticket price not listed";
        if (!counted || !stop.high_minor) return said;
        const low = Math.round(stop.low_minor / party), high = Math.round(stop.high_minor / party);
        // One figure that the listed price names needs no second sentence.
        if (low === high && listed.replace(/[^\d.]/g, "") === String(high / 100)) return `Ticket: ${listed} each, as listed`;
        return `${said}, we count ${range(low, high)} each`;
    }

    function stopItem(stop, from, party, counted) {
        const meal = stop.kind === "meal";
        const travel = stop.travel_minutes
            ? `${stop.travel_assumed ? "About " : ""}${duration(stop.travel_minutes)} by car from ${from}` : "";
        const facts = [stop.rating == null ? "" : `Rated ${stop.rating} out of 5`,
            !meal ? ticketText(stop, party, counted) : stop.price ? `Price as listed: ${stop.price}` : ""];
        const note = (className, label, text) => text
            ? add(el("p", className), el("span", "stop-label", label + " "), el("span", "", text)) : null;
        return add(el("li", meal ? "stop meal" : "stop"),
            el("p", "stop-time", `${stop.start} to ${stop.end}${finishOf(stop) > DAY ? " (next day)" : ""}`),
            add(el("div", "stop-body"),
                travel ? el("p", "stop-travel", travel) : null,
                add(el("p", "stop-name"), el("strong", "", stop.name)),
                facts.some(Boolean) ? el("p", "stop-facts", facts.filter(Boolean).join(" · ")) : null,
                note("stop-about", "From Google:", stop.about),
                note("stop-why", "Why for you:", stop.why),
                note("stop-hours", "Hours that day:", stop.hours)));
    }

    function dayCard(day, party, open) {
        const cost = day.low_minor == null || day.high_minor == null ? ""
            : `${range(day.low_minor, day.high_minor)} for your group, without flights and hotel`;
        const travel = day.travel_minutes ? `${duration(day.travel_minutes)} of travel by car` : "";
        const heading = add(el("summary"),
            el("span", "day-when", [`Day ${day.number}`, when(day.on_date, false), KIND_WORDS[day.kind]]
                .filter(Boolean).join(" · ")),
            el("h5", "day-title", day.title),
            add(el("span", "day-sums"), cost ? el("span", "day-cost", cost) : null,
                travel ? el("span", "", travel) : null));
        const card = add(el("details", "trip-day " + (day.kind === "rest" ? "rest" : "")), heading);
        card.open = open;
        const visits = day.stops.some(stop => stop.kind === "visit");
        if (day.kind === "rest") {
            card.append(el("p", "day-calm", "A rest day: no sights are planned. Take it slowly."));
        } else if (!visits) card.append(el("p", "day-calm", "No sights are planned on this day."));
        let from = "your hotel";
        const origins = new Map(day.stops.map(stop => {
            const before = from;
            if (stop.id != null) from = "the last stop";
            else if (stop.travel_minutes) from = "your hotel";  // the drive back for a dinner nearby
            return [stop, before];
        }));
        let part = "", group = null, free = null;
        for (const stop of day.stops) {  // in time order, so lunch can also follow an early afternoon visit
            const leaves = beginOf(stop) - stop.travel_minutes;
            if (free !== null && leaves - free >= FREE_MINUTES) {
                card.append(el("p", "day-free", `Free time, ${clock(free)} to ${clock(leaves)}. Rest or explore nearby.`));
                part = "";
            }
            free = finishOf(stop);
            if (stop.part !== part) {
                part = stop.part;
                group = el("ul", "stops");
                card.append(el("h6", "day-part", new Map(PARTS).get(part)), group);
            }
            group.append(stopItem(stop, origins.get(stop), party, Boolean(cost)));
        }
        if (day.return_minutes) {
            card.append(el("p", "day-return", `${duration(day.return_minutes)} by car back to your hotel`));
        }
        if (day.notes.length) card.append(add(el("div", "day-notes"), list(day.notes)));
        return card;
    }

    function fullDays(card) {
        const coded = card.days.filter(day => day.made_by === "code").length;
        const why = "because the AI's version was missing or did not fit.";
        const long = card.days.length > OPEN_DAYS;
        const days = card.days.map((day, index) => dayCard(day, card.trip.party, !long || index === 0));
        let all = null;
        if (long) {
            all = button("Open all days", "secondary all-days", () => {
                const open = days.some(day => !day.open);
                for (const day of days) day.open = open;
            });
            const label = () => { all.textContent = days.every(day => day.open) ? "Close all days" : "Open all days"; };
            for (const day of days) day.addEventListener("toggle", label);
        }
        return add(el("section", "plan-detail days"), el("h4", "", "Day by day"),
            coded ? el("p", "made-note", `Code wrote ${coded === card.days.length ? "these days" : "some of these days"}, ${why}`)
                : null,
            all, ...days);
    }

    async function downloadPdf(card, trigger, status) {
        trigger.disabled = true;
        status.textContent = "Making your PDF…";
        try {
            const response = await api("/plan/pdf", card);
            if (!response.ok) {
                status.textContent = problemText(await httpFailure(response));
                return;
            }
            const anchor = el("a");
            anchor.href = URL.createObjectURL(await response.blob());
            anchor.download = `Voyager-Plan-${card.label}.pdf`;
            anchor.click();
            setTimeout(() => URL.revokeObjectURL(anchor.href), 60000);
            status.textContent = "PDF downloaded.";
        } catch {
            status.textContent = "The PDF could not be downloaded. Please try again.";
        } finally {
            trigger.disabled = false;
        }
    }

    function planCard(card, index) {
        const best = index === 0;
        const article = el("article", "plan-card" + (best ? " best" : ""));
        const total = card.trip;
        const unknown = total.expenses.some(row => row.kind === "unknown");
        const better = list(card.better), worse = list(card.worse);
        const notes = [...total.warnings,
            ...(total.unknowns.length ? ["Not counted: " + total.unknowns.join(", ") + "."] : []),
            ...(card.left_out.length ? ["Did not fit the days: " + card.left_out.join(", ") + "."] : [])];
        const daily = Boolean(card.days?.length);  // plans saved earlier have only the short day list
        const full = add(el("details", "full"),
            el("summary", "", daily ? "Costs, flights and hotel" : "Costs, flights, hotel and day plan"),
            costs(card), flights(card), hotel(card), daily ? null : dayPlan(card),
            notes.length ? section("Good to know", list(notes)) : null);
        full.open = best;
        const status = el("p", "option-meta");
        status.setAttribute("role", "status");
        const pdf = button("Download PDF", "action-button", () => downloadPdf(card, pdf, status));
        const download = [add(el("div", "option-actions"), pdf), status];
        // The best plan shows its days at once. The others keep theirs one press away.
        const days = !daily ? null : best ? fullDays(card) : add(el("details", "days-fold"),
            el("summary", "", `Day by day (${card.days.length} days)`), fullDays(card));
        return add(article,
            add(el("div", "plan-heading"), el("h3", "", "Plan " + card.label),
                best ? el("span", "base-badge", "Best plan") : null),
            el("p", "plan-route", card.title),
            card.summary ? el("p", "plan-reason", card.summary) : null,
            el("strong", "plan-price", range(total.low_minor, total.high_minor)),
            el("p", "option-meta", unknown ? "Total, without the costs we could not estimate"
                : `Total for ${total.party === 1 ? "1 person" : total.party + " people"}`),
            card.extra ? el("p", "plan-warning", card.extra) : null,
            ...(daily ? download : []),
            budgetBoxes(card),
            days,
            better ? section("Better", better) : null,
            worse ? section("Worse", worse) : null,
            wishes(card), full, ...(daily ? [] : download));
    }

    function foundList(title, items) {
        return items.length ? add(el("details", "card"), el("summary", "", `${title} (${items.length})`),
            add(el("ul", "found"), ...items.map(([text, url]) => add(el("li"), el("span", "", text), link(url, "View"))))) : null;
    }

    function found(results) {
        if (!results) return [];
        const price = option => option.price == null ? "no price" : rupees(Math.round(option.price * 100));
        const flight = option => [`${option.title} · ${when(option.departure)} to ${when(option.arrival)} · `
            + `${stopText(option.stops)} · ${price(option)}`, option.source_url];
        return [foundList("Flights going", results.outbound.map(flight)),
            foundList("Flights coming back", results.returning.map(flight)),
            foundList("Hotels", results.hotels.map(o => [`${o.title} · ${price(o)}`, o.source_url])),
            foundList("Places", results.places.map(o => [o.title, o.source_url]))].filter(Boolean);
    }

    class BadAnswer extends Error {}

    function renderResults(response, title) {
        const body = el("div");
        try {
            if (!STATUSES.includes(response?.status) || !Array.isArray(response.plans)
                    || (response.status === "plans" && !response.plans.length)) throw new BadAnswer();
            const plans = response.status === "plans";
            add(body, el("p", "lead", response.message));
            if (response.reason) body.append(add(el("div", "notice"), el("p", "", response.reason)));
            if (response.change.length) body.append(add(el("div", "notice warning"), list(response.change)));
            const errors = Object.values(response.errors);
            if (errors.length) body.append(add(el("div", "notice problem"), list(errors)));
            if (response.notes.length) body.append(add(el("div", "notes"), list(response.notes)));
            if (response.removed?.length) {  // plans saved earlier have no such list
                body.append(add(el("div", "removed"), el("h3", "", "What we removed and why"), list(response.removed)));
            }
            body.append(...response.plans.map(planCard), ...found(response.results));
            if (plans && response.oldest_quote) {
                body.append(el("p", "hint", `Prices were checked on ${moment(response.oldest_quote)} and can change.`));
            }
            const actions = el("div", "actions");
            const retry = ["check_form", "search_failed", "ai_failed"].includes(response.status) && !title;
            if (retry) actions.append(button("Try again", "primary retry", run));
            actions.append(button("Edit form", retry || plans ? "secondary edit" : "primary edit", () => {
                editForm();
                if (errors.length && !title) showErrors(response.errors);
            }));
            body.append(actions);
        } catch {
            throw new BadAnswer();
        }
        $("results-heading").textContent = title || (response.status === "plans" ? "Your plans"
            : response.status === "nothing_fits" ? "Nothing fits yet" : "We couldn't finish your plans");
        $("results-body").replaceChildren(body);
    }

    // ---- Saved plans ---------------------------------------------------------------------

    async function openSaved(item) {
        if (state.busy) return;
        state.busy = true;
        const note = $("saved-note");
        note.textContent = "Opening…";
        try {
            const response = await api("/plan/saved/" + encodeURIComponent(item.run));
            if (!response.ok) {
                note.textContent = response.status === 404 ? "That plan is no longer saved."
                    : problemText(await httpFailure(response));
                return;
            }
            renderResults(await response.json().catch(() => null), item.title);
            note.textContent = "";
            open("results");
        } catch (error) {
            note.textContent = problemText({code: error instanceof BadAnswer ? "unreadable" : "dropped"});
        } finally {
            state.busy = false;
        }
    }

    const emptyNote = accountId ? "No saved plans yet."
        : "No saved plans yet. Without an account, they are kept only while this tab is open.";

    async function loadSaved() {
        const note = $("saved-note");
        try {
            const response = await api("/plan/saved");
            if (!response.ok) {
                note.textContent = problemText(await httpFailure(response));
                return;
            }
            const items = await response.json();
            $("saved-list").replaceChildren(...items.map(item => add(el("li"), add(
                button("", "saved-plan", () => openSaved(item)),
                el("strong", "", item.title), el("span", "", "Saved " + moment(item.created))))));
            note.textContent = items.length ? "" : emptyNote;
        } catch {
            note.textContent = "Saved plans could not be loaded just now.";
        }
    }

    // ---- Start ---------------------------------------------------------------------------

    buildBudgets();
    restoreDraft();
    childBoxes();
    openFilled();
    showLimits();
    showSummaries();
    const changed = event => {
        if (event.target.id === "child_count") childBoxes();
        if (event.target.getAttribute("aria-invalid")) clearError(event.target);
        // Some messages sit on another box: a child's age on the count, a place on its airport code.
        const {id} = event.target;
        const shared = id.startsWith("child_age_") ? "child_count"
            : {origin_airport: "origin", destination_airport: "destination"}[id];
        if (shared && $(shared).getAttribute("aria-invalid")) clearError($(shared));
        showLimits();
        showSummaries();
        saveDraft();
    };
    form.addEventListener("input", changed);
    form.addEventListener("change", changed);
    form.addEventListener("submit", check);
    for (const node of form.querySelectorAll("[data-step]")) {
        node.addEventListener("click", () => stepBy(node.dataset.step, Number(node.dataset.change)));
    }
    // Scrolling the page must never change a number box that still has the cursor.
    form.addEventListener("wheel", event => { if (event.target.type === "number") event.target.blur(); }, {passive: true});
    $("start").addEventListener("click", () => { if (!state.busy) start(); });
    $("confirm-view").querySelector(".edit").addEventListener("click", editForm);
    loadSaved();
})();
