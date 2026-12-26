"use strict";
// One trip: its days, ideas, notes and checklist. The server keeps the order and the dates.
(() => {
    const T = window.VoyagerTrips, {el, add, accountId} = window.Voyager;
    const page = document.getElementById("trip"), toast = document.getElementById("toast");
    const id = location.pathname.split("/").pop(), path = "/" + id;
    const KINDS = [["place", "Place to visit"], ["food", "Food"], ["stay", "Stay"], ["travel", "Travel"],
        ["activity", "Activity"], ["note", "Note"]];
    let state, queue = Promise.resolve(), typing = null, timer, dragged = null, toastTimer;

    // ---- Saving ------------------------------------------------------------------------------

    /** Changes go one after another, so each is made to the newest version this page has seen. */
    function change(method, more, body) {
        const run = queue.then(async () => {
            const version = method === "DELETE" ? `?revision=${state.revision}` : "";
            const answer = await T.call(method, path + more + version, body && {revision: state.revision, ...body});
            state = answer;
            return answer;
        });
        queue = run.catch(() => {});
        return run.catch(error => {
            if (error.status === 409) {
                error.message = "This trip was changed on another device or tab. What you typed is still here.";
                error.action = T.button("Get the newest version", "text-button", async event => {
                    const box = event.target.closest(".notice");
                    try { await load(); box.replaceChildren("You have the newest version. Save again to keep your change."); }
                    catch (failed) { box.replaceChildren(failed.message); }
                });
            }
            throw error;
        });
    }

    async function quick(method, more, body) {
        try { await change(method, more, body); T.problem(""); draw(); return true; } catch (error) {
            T.problem(error.message, ...(error.action ? [error.action] : []));
            document.getElementById("problem").scrollIntoView({block: "center"});
            return false;
        }
    }

    async function load() {
        state = await T.call("GET", path);
        draw();
    }

    function say(words, action) {
        clearTimeout(toastTimer);
        toast.replaceChildren(words, ...(action ? [action] : []));
        toast.classList.add("shown");
        toastTimer = setTimeout(() => { toast.classList.remove("shown"); toast.replaceChildren(); }, 10000);
    }

    // ---- Things in the trip --------------------------------------------------------------------

    const inOrder = day => state.items.filter(item => item.day === day)
        .sort((a, b) => a.position - b.position || (a.id < b.id ? -1 : 1));
    const days = () => Array.from({length: T.between(state.trip.start, state.trip.end) + 1}, (_, at) => T.nextDay(state.trip.start, at));
    const dayName = day => T.show(day, {weekday: "short", day: "numeric", month: "short"});

    function dayChoices(extra) {
        const all = [["", "Ideas (no day yet)"], ...days().map((day, at) => [day, `Day ${at + 1}, ${dayName(day)}`])];
        if (extra && !all.some(([day]) => day === extra)) all.push([extra, dayName(extra) + " (outside the trip)"]);
        return all;
    }

    function edit(item, day) {
        const key = item?.id || crypto.randomUUID();
        const kind = T.choice(KINDS, item?.kind || "place"), title = T.input("text", item?.title, {maxLength: 200, autocomplete: "off"});
        const on = T.choice(dayChoices(item?.day), item ? item.day : day);
        const until = T.choice([["", "Same day"], ...dayChoices(item?.end_day).slice(1)], item?.end_day);
        const start = T.input("time", item?.start), end = T.input("time", item?.end);
        const where = T.input("text", item?.where, {maxLength: 300, autocomplete: "off"});
        const note = T.input("textarea", item?.note, {maxLength: 2000, rows: 3});
        const booked = T.input("checkbox", "", {checked: item?.status === "booked"});
        const untilField = T.field("Until", until), tick = el("label", "tick"), dayRow = el("div", "two"), times = el("div", "two");
        const startField = T.field("Starts", start), endField = T.field("Ends", end);
        add(tick, booked, " I have booked this");
        add(dayRow, T.field("Day", on), untilField);
        add(times, startField, endField);
        const fit = () => {
            const long = ["stay", "travel"].includes(kind.value);
            untilField.hidden = !long || !on.value;
            until.previousElementSibling.textContent = kind.value === "stay" ? "Check-out day" : "Arrival day";
            startField.firstChild.textContent = {stay: "Check-in time", travel: "Leaves at"}[kind.value] || "Starts";
            endField.firstChild.textContent = {stay: "Check-out time", travel: "Arrives at"}[kind.value] || "Ends";
            tick.hidden = kind.value === "note";
        };
        kind.onchange = on.onchange = fit;
        const remove = item && T.button("Delete", "text-button danger", async () => { if (await erase(item)) dialog.close(); });
        const dialog = T.ask(item ? "Edit" : "Add to your trip", [T.field("What is it?", kind), T.field("Name", title), dayRow, times,
            T.field("Address or area (optional)", where), T.field("Note (optional)", note), tick], "Save", async () => {
            if (!title.value.trim()) throw new Error("Type a name.");
            await change("PUT", `/items/${key}`, {item: {kind: kind.value, title: title.value.trim(), day: on.value || null,
                end_day: !untilField.hidden && until.value || null, start: start.value || null, end: end.value || null,
                where: where.value.trim(), note: note.value.trim(),
                status: booked.checked && !tick.hidden ? "booked" : "planned"}});
            draw();
            say("Saved.");
        }, remove);
        fit();
        title.focus();
    }

    async function erase(item) {
        const {id: key, position, ...kept} = item;
        if (!await quick("DELETE", `/items/${key}`)) return false;
        say(`${item.title} deleted.`, T.button("Undo", "text-button", async () => {
            if (await quick("PUT", `/items/${key}`, {item: kept, position})) say(`${item.title} is back.`);
        }));
        return true;
    }

    const move = (item, day, before) => quick("POST", `/items/${item.id}/move`, {day, before: before || null});

    function moveTo(item) {
        const on = T.choice(dayChoices(item.day), item.day);
        T.ask(`Move ${item.title}`, [T.field("Day", on)], "Move", async () => {
            await change("POST", `/items/${item.id}/move`, {day: on.value || null, before: null});
            draw();
        });
    }

    function menu(item, group) {
        const box = el("details", "item-menu"), open = el("summary"), list = el("div", "menu-list"), at = group.indexOf(item);
        open.setAttribute("aria-label", "Options for " + item.title);
        open.append(el("span", "dots"));
        const row = (words, act, kind) => T.button(words, kind || "", () => { box.open = false; act(); });
        add(list, row("Edit", () => edit(item)),
            at > 0 && row("Move up", () => move(item, item.day, group[at - 1].id)),
            at < group.length - 1 && row("Move down", () => move(item, item.day, group[at + 2]?.id)),
            item.status !== "booked" && row("Move to a day", () => moveTo(item)),
            row("Delete", () => erase(item), "danger"));
        add(box, open, list);
        return box;
    }

    function entry(item, group) {
        const node = el("li", "entry"), time = el("span", "entry-time", item.start || ""), body = el("div", "entry-body");
        node.dataset.kind = item.kind;
        const title = T.button(item.title, "entry-title", () => edit(item)), facts = [];
        if (item.end && !item.end_day) facts.push("Until " + item.end);
        if (item.end_day) facts.push(`${item.kind === "stay" ? "Check out" : "Arrive"} ${dayName(item.end_day)}${item.end ? " at " + item.end : ""}`);
        if (item.where) facts.push(item.where);
        const kind = el("span", "entry-kind", KINDS.find(([key]) => key === item.kind)[1]);
        const line = el("p", "entry-line");
        add(line, kind, item.status === "booked" && el("strong", "booked", "Booked"));
        add(body, title, line, ...facts.map(words => el("p", "entry-fact", words)), item.note && el("p", "entry-note", item.note));
        add(node, time, body, menu(item, group));
        node.draggable = matchMedia("(pointer: fine)").matches;
        node.ondragstart = event => { dragged = item; event.dataTransfer.effectAllowed = "move"; event.dataTransfer.setData("text/plain", item.title); node.classList.add("dragging"); };
        node.ondragend = () => { dragged = null; node.classList.remove("dragging"); };
        node.ondragover = event => { if (dragged && dragged !== item) { event.preventDefault(); event.stopPropagation(); node.classList.add("drop"); } };
        node.ondragleave = () => node.classList.remove("drop");
        node.ondrop = event => {
            event.preventDefault(); event.stopPropagation(); node.classList.remove("drop");
            if (dragged && dragged !== item) move(dragged, item.day, item.id);
        };
        return node;
    }

    function group(items, day) {
        const list = el("ul", "entries");
        list.append(...items.map(item => entry(item, items)));
        if (day !== undefined) {
            list.ondragover = event => { if (dragged) event.preventDefault(); };
            list.ondrop = event => { event.preventDefault(); if (dragged) move(dragged, day, null); };
        }
        return list;
    }

    // ---- The page --------------------------------------------------------------------------------

    function head() {
        const trip = state.trip, box = el("header", "trip-head"), actions = el("div", "trip-actions");
        add(box, el("h1", "", trip.title), el("p", "lead", trip.destinations.join(", ")),
            el("p", "", `${T.range(trip.start, trip.end)}, ${T.counted(days().length, "day")}, ${T.people(trip)}`));
        add(actions, T.button("Edit trip", "secondary", editTrip), T.button("Change dates", "secondary", changeDates),
            T.button("Copy", "secondary", copy), T.button("Delete trip", "text-button danger", deleteTrip));
        add(box, actions);
        return box;
    }

    function strip() {
        const nav = el("nav", "day-strip"), today = T.today();
        nav.setAttribute("aria-label", "Days");
        nav.append(...days().map((day, at) => {
            const link = el("a"), count = inOrder(day).length;
            link.href = "#day-" + day;
            link.classList.toggle("filled", count > 0);
            if (day === today) link.setAttribute("aria-current", "date");
            link.setAttribute("aria-label", `Day ${at + 1}, ${dayName(day)}, ${count ? T.counted(count, "thing") : "empty"}`);
            add(link, el("span", "", T.show(day, {weekday: "short"})), el("strong", "", T.show(day, {day: "numeric"})));
            return link;
        }));
        return nav;
    }

    function daySection(day, at) {
        const section = el("section", "day"), stub = el("div", "date-stub"), body = el("div", "day-body"), items = inOrder(day);
        section.id = "day-" + day;
        add(stub, el("span", "stub-day", T.show(day, {day: "numeric"})), el("span", "stub-month", T.show(day, {month: "short"})));
        add(body, el("h2", "", `Day ${at + 1}, ${T.show(day, {weekday: "long"})}`));
        for (const item of state.items.filter(item => item.end_day === day)) {
            body.append(el("p", "ending", `${item.kind === "stay" ? "Check out of" : "Arrive:"} ${item.title}${item.end ? " at " + item.end : ""}`));
        }
        add(body, group(items, day), T.button(items.length ? "Add more" : "Add something", "add-button", () => edit(null, day)));
        add(section, stub, body);
        return section;
    }

    function ideas() {
        const section = el("section", "side-part"), items = inOrder(null);
        section.id = "ideas";
        add(section, el("h2", "", "Ideas"), !items.length && el("p", "hint", "Places you like but have not given a day."),
            group(items, null), T.button("Add an idea", "add-button", () => edit(null, "")));
        return section;
    }

    function about(more) {
        const {start, end, ...rest} = state.trip;
        return {about: {...rest, ...more}};
    }

    function checklist() {
        const section = el("section", "side-part"), list = el("ul", "checklist"), ticks = state.trip.checklist;
        const save = next => quick("PUT", "/about", about({checklist: next}));
        list.append(...ticks.map((tick, at) => {
            const row = el("li"), label = el("label", "tick"), box = T.input("checkbox", "", {checked: tick.done});
            box.onchange = () => save(ticks.map((old, i) => i === at ? {...old, done: box.checked} : old));
            const remove = T.button("Remove", "text-button", () => save(ticks.filter((_, i) => i !== at)));
            remove.setAttribute("aria-label", "Remove " + tick.text);
            add(label, box, el("span", "", tick.text));
            add(row, label, remove);
            return row;
        }));
        const form = el("form", "add-tick"), text = T.input("text", "", {maxLength: 200, autocomplete: "off"});
        const go = el("button", "secondary", "Add");
        go.type = "submit";
        form.onsubmit = async event => {
            event.preventDefault();
            if (!text.value.trim()) return;
            if (await save([...ticks, {text: text.value.trim(), done: false}])) document.querySelector(".add-tick input").focus();
        };
        add(form, T.field("Add to the checklist", text), go);
        add(section, el("h2", "", "Checklist"), list, form);
        return section;
    }

    function notes() {
        const section = el("section", "side-part"), text = T.input("textarea", typing ?? state.trip.notes, {maxLength: 10000, rows: 6});
        const status = el("p", "hint note-status", typing === null ? "" : "Not saved yet");
        text.id = "trip-notes";
        status.setAttribute("role", "status");
        const save = async () => {
            clearTimeout(timer);
            const sent = typing;
            if (sent === null) return;
            const now = () => document.querySelector(".note-status");
            now().textContent = "Saving…";
            try {
                await change("PUT", "/about", about({notes: sent}));
                if (typing === sent) { typing = null; now().textContent = "Saved"; }
            } catch (error) {
                now().replaceChildren("Not saved. ", error.message + " ");
                now().append(error.action || T.button("Try again", "text-button", save));
            }
        };
        text.oninput = () => { typing = text.value; status.textContent = "Not saved yet"; clearTimeout(timer); timer = setTimeout(save, 900); };
        text.onblur = save;
        add(section, T.field("Notes", text), status);
        return section;
    }

    function draw() {
        document.title = state.trip.title + " · Voyager";
        const focus = document.activeElement, hadNotes = focus?.id === "trip-notes" && [focus.selectionStart, focus.selectionEnd];
        const outside = state.items.filter(item => item.day && (item.day < state.trip.start || item.day > state.trip.end))
            .sort((a, b) => a.day < b.day ? -1 : 1);
        const main = el("div", "trip-days"), side = el("div", "trip-side"), columns = el("div", "trip-columns");
        if (outside.length) {
            const section = el("section", "side-part outside");
            add(section, el("h2", "", "Outside your trip dates"), el("p", "hint", "These keep their own dates. Edit them or change the trip dates."), group(outside));
            main.append(section);
        }
        main.append(...days().map(daySection));
        add(side, ideas(), checklist(), notes());
        add(columns, main, side);
        const scrolled = page.querySelector(".day-strip")?.scrollLeft;
        page.replaceChildren(head(), strip(), columns);
        if (scrolled) page.querySelector(".day-strip").scrollLeft = scrolled;
        if (hadNotes) { const text = document.getElementById("trip-notes"); text.focus(); text.setSelectionRange(...hadNotes); }
    }

    function editTrip() {
        const fields = T.aboutFields(state.trip);
        T.ask("Edit trip", [...fields.where, ...fields.who, fields.name], "Save", async () => {
            await change("PUT", "/about", about(fields.read()));
            draw();
            say("Saved.");
        });
    }

    function changeDates() {
        const dates = T.dateFields(state.trip), shift = T.input("checkbox", ""), tick = el("label", "tick"), effect = el("div", "effect");
        shift.checked = true;
        effect.setAttribute("role", "status");
        add(tick, shift, " Move my plans along with the first day");
        let agreed = null;
        const lines = {moved: "Move to a new day", to_ideas: "Go to Ideas, because their day is no longer in the trip",
            outside: "Booked, so they keep their own date outside the trip"};
        const dialog = T.ask("Change dates", [...dates.parts, tick, effect], "See what changes", async () => {
            const wanted = {dates: dates.read(), shift: shift.checked}, asked = JSON.stringify([wanted, state.revision]);
            if (agreed === asked) {
                await change("POST", "/dates", {...wanted, apply: true});
                draw();
                say("Dates changed.");
                return true;
            }
            const {summary} = await change("POST", "/dates", {...wanted, apply: false});
            const found = Object.entries(lines).filter(([key]) => summary[key].length);
            effect.replaceChildren(...found.map(([key, words]) => { const p = el("p"); add(p, el("strong", "", words + ": "), summary[key].join(", ")); return p; }));
            if (!found.length) effect.append(el("p", "", "Nothing in your trip needs to move."));
            agreed = JSON.stringify([wanted, state.revision]);
            dialog.querySelector(".primary").textContent = "Change dates";
            return false;
        });
        dialog.addEventListener("change", () => { agreed = null; effect.replaceChildren(); dialog.querySelector(".primary").textContent = "See what changes"; });
    }

    async function copy() {
        const key = crypto.randomUUID();
        try { await T.call("POST", path + "/copy", {id: key}); location.href = "/trips/" + key; }
        catch (error) { T.problem(error.message); }
    }

    function deleteTrip() {
        T.ask("Delete this trip?", [el("p", "", `${state.trip.title} and everything in it will be deleted for good.`)], "Delete trip", async () => {
            await T.call("DELETE", path);
            typing = null;
            location.replace("/trips");
            return false;
        });
    }

    if (!accountId) { page.replaceChildren(T.signedOut()); return; }
    window.addEventListener("beforeunload", event => { if (typing !== null) event.preventDefault(); });
    document.addEventListener("click", event => {
        for (const open of document.querySelectorAll(".item-menu[open]")) if (!open.contains(event.target)) open.open = false;
    });
    document.addEventListener("keydown", event => {
        const open = event.key === "Escape" && document.querySelector(".item-menu[open]");
        if (open) { open.open = false; open.querySelector("summary").focus(); }
    });
    load().catch(error => {
        page.replaceChildren();
        const back = el("a", "", "Back to My trips");
        back.href = "/trips";
        T.problem(error.message, back);
    });
})();
