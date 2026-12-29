"use strict";
// One trip: its days, ideas, notes and checklist. The server keeps the order and the dates.
window.mountTrip = function (id, dock) {
    const T = window.VoyagerTrips, {el, add, accountId} = window.Voyager;
    const root = T.root(), page = root.getElementById("trip"), toast = root.getElementById("toast");
    const path = "/trips/" + id;
    const KINDS = [["place", "Place to visit"], ["food", "Food"], ["stay", "Stay"], ["travel", "Travel"],
        ["activity", "Activity"], ["note", "Note"]];
    let state, tab = "itinerary", shut = new Set(), queue = Promise.resolve(), typing = null, timer, dragged = null, toastTimer;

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
            root.getElementById("problem").scrollIntoView({block: "center"});
            return false;
        }
    }

    async function load() {
        state = await T.call("GET", path);
        draw();
    }

    function clearToast() {
        clearTimeout(toastTimer);
        toast.classList.remove("shown");
        toast.replaceChildren();
    }

    function say(words, action) {
        clearTimeout(toastTimer);
        toast.replaceChildren(words, ...(action ? [action] : []));
        toast.classList.add("shown");
        toastTimer = setTimeout(clearToast, action ? 10000 : 2800);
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
            await change("PUT", `/items/${key}`, {item: {reference: item?.reference, kind: kind.value, title: title.value.trim(), day: on.value || null,
                end_day: !untilField.hidden && until.value || null, start: start.value || null, end: end.value || null,
                where: where.value.trim(), note: note.value.trim(),
                status: booked.checked && !tick.hidden ? "booked" : "planned"}});
            draw();
            say("Saved.");
        }, {extra: remove});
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
        const node = el("li", "entry"), time = add(el("span", "entry-icon"), T.icon(item.kind)), body = el("div", "entry-body");
        node.dataset.kind = item.kind;
        const title = T.button(item.title, "entry-title", () => edit(item)), facts = [];
        if (item.end && !item.start && !item.end_day) facts.push("Until " + item.end);
        if (item.end_day) facts.push(`${item.kind === "stay" ? "Check out" : "Arrive"} ${dayName(item.end_day)}${item.end ? " at " + item.end : ""}`);
        if (item.where) facts.push(item.where);
        const kind = el("span", "entry-kind", KINDS.find(([key]) => key === item.kind)[1]);
        const line = el("p", "entry-line");
        const timeLabel = item.end && !item.end_day ? item.start + " – " + item.end : item.start;
        add(line, item.start && el("strong", "entry-time", timeLabel), kind, item.status === "booked" && el("strong", "booked", "Booked"));
        add(body, title, line, ...facts.map(words => el("p", "entry-fact", words)), item.note && el("p", "entry-note", item.note));
        T.reference(body, item);
        if (dock && item.day && item.kind !== "note" && document.documentElement.dataset.assistant === "true") {
            body.append(T.button("Ask about this stop", "ask-stop", () => dockAsk(item.day, item)));
        }
        add(node, T.thumbnail(item) || time, body, menu(item, group));
        node.dataset.item = item.id;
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

    // ---- Days ------------------------------------------------------------------------------------

    function dockAsk(day, item) {
        const at = days().indexOf(day);
        const label = (state.trip.destinations.map(p => p.name).join(", ") || state.trip.title) + " · Day " + (at + 1) + (item ? " · " + item.title : "");
        T.ask(item ? "Share this day and focus on this stop?" : "Share this day?", [el("p", "", "Chat receives the trip dates, destinations, party size, child ages and this day’s stops, booking status, coordinates and times. Notes and checklists stay private. Shared facts can remain in chat history.")], "Share with chat", () => {
            window.assistantUI.attach({trip_id: id, revision: state.revision, day, ...(item ? {item_id: item.id} : {})}, label);
        });
    }

    async function addDay() {
        if (await quick("POST", "/days", {})) root.getElementById("add-day").scrollIntoView({block: "nearest"});
    }

    async function removeDay(day, at) {
        const before = {dates: {start: state.trip.start, end: state.trip.end}, items: Object.fromEntries(state.items.map(
            item => [item.id, {day: item.day, end_day: item.end_day, position: item.position}]))};
        const done = summary => {
            const ideas = summary.to_ideas.length;
            say(`Day ${at + 1} removed.${ideas ? ` ${T.counted(ideas, "plan")} moved to Ideas.` : ""}`, T.button("Undo", "text-button", async () => {
                if (await quick("POST", "/days/put-back", before)) say(`Day ${at + 1} is back.`);
            }));
        };
        if (!await quick("POST", "/days/remove", {day})) return;
        const {summary} = state;
        if (summary.applied) return done(summary);
        T.ask(`Remove day ${at + 1}?`, [el("p", "", "You have booked: " + summary.booked.join(", ") + "."),
            el("p", "", "What you booked keeps its own date. Your other plans after this day move one day earlier.")], "Remove day", async () => {
            await change("POST", "/days/remove", {day, sure: true});
            draw();
            done(state.summary);
        });
    }

    // ---- The page --------------------------------------------------------------------------------

    const names = () => state.trip.destinations.map(place => place.name.split(",")[0]).join(", ");
    const saveAbout = more => change("PUT", "/about", about(more)).then(() => { draw(); say("Saved."); });

    function head() {
        const trip = state.trip, box = el("header", "trip-head"), pills = el("div", "pills"), options = el("details", "item-menu trip-menu");
        const cover = trip.destinations.find(place => place.photo), top = el("div", cover ? "cover" : "cover plain");
        if (cover) {
            top.append(T.photo(cover, 960));
            const credit = el("a", "credit", "Photo credit");
            Object.assign(credit, {href: cover.photo.credit, target: "_blank", rel: "noopener noreferrer"});
            top.append(credit);
        }
        top.append(el("h1", "", trip.title));
        const start = T.range(trip.start, trip.end, "short");
        const pill = (words, label, icon, act) => {
            const node = T.button("", "", act);
            node.setAttribute("aria-label", label + ": " + words + ". Change");
            node.title = "Edit " + ({Where: "destinations", When: "dates", Who: "travelers"})[label] + " · " + words;
            return add(node, T.icon(icon), el("span", "", words));
        };
        add(pills, pill(names(), "Where", "pin", () => T.askWhere(trip.destinations, value => saveAbout({destinations: value}))),
            pill(start, "When", "calendar", changeDates), pill(T.people(trip), "Who", "people", () => T.askWho(trip, saveAbout)));
        const open = el("summary"), list = el("div", "menu-list");
        open.setAttribute("aria-label", "Options for this trip");
        open.append(el("span", "dots"));
        const row = (words, act, kind) => T.button(words, kind || "", () => { options.open = false; act(); });
        add(list, row("Rename", rename), row("Copy trip", copy), row("Delete trip", deleteTrip, "danger"));
        add(options, open, list);
        top.append(pills);
        add(box, top, options);
        return box;
    }

    function tabs() {
        const list = el("div", "tabs"), all = [["itinerary", "Itinerary"], ["ideas", "Ideas"], ["notes", "Notes"]];
        list.setAttribute("role", "tablist");
        list.append(...all.map(([key, words], at) => {
            const node = T.button(words, "", () => {
                if (key !== tab && !toast.querySelector("button")) clearToast();
                tab = key;
                draw();
                root.getElementById("tab-" + key).focus();
            });
            node.prepend(T.icon(key === "notes" ? "note" : key));
            const count = key === "ideas" && inOrder(null).length;
            if (count) node.append(el("span", "total", String(count)));
            node.id = "tab-" + key;
            node.setAttribute("role", "tab");
            node.setAttribute("aria-controls", "panel");
            node.setAttribute("aria-selected", String(key === tab));
            node.tabIndex = key === tab ? 0 : -1;
            node.onkeydown = event => {
                const step = {ArrowRight: 1, ArrowLeft: -1}[event.key];
                if (step) list.children[(at + step + all.length) % all.length].click();
            };
            return node;
        }));
        return list;
    }

    /** A part that opens and closes, and stays that way when the page is drawn again. */
    function fold(key, title, extra, ...children) {
        const box = el("details", "fold"), summary = el("summary"), words = el("h2", "", title);
        box.open = !shut.has(key);
        box.ontoggle = () => { if (box.open) shut.delete(key); else shut.add(key); };
        words.append(el("span", "", extra));
        add(summary, T.icon("down"), words);
        add(box, summary, ...children);
        return box;
    }

    function pick(day, suggestion) {
        T.pick({state, day, choices: dayChoices(), suggestion, dock, edit,
            async save(item, idea, key) {
                if (idea) await change("POST", "/items/" + idea.id + "/move", {day: item.day, before: null});
                else {
                    const original = dock?.results().find(option => option.reference?.option_id && option.reference.option_id === item.reference?.option_id);
                    if (original && item.day === original.date) Object.assign(item, {start: original.start || null, end: original.end || null, end_day: original.end_day || null});
                    await change("PUT", "/items/" + key, {item});
                }
                tab = item.day ? "itinerary" : "ideas";
                shut.delete(item.day || "ideas");
                draw();
                const target = [...page.querySelectorAll("[data-item]")].find(n => n.dataset.item === (idea?.id || key));
                target?.classList.add("just-added");
                target?.scrollIntoView({block: "center"});
                say(item.day ? "Added to " + dayName(item.day) : "Saved to Ideas");
            }});
    }

    function addCard(words, day) {
        const node = T.button("", "add-card", () => pick(day));
        node.setAttribute("aria-label", words);
        add(node, T.icon("plus"), el("span", "", words));
        return node;
    }

    function ideaCards(items) {
        const list = el("ul", "cards");
        list.append(...items.map(item => {
            const card = el("li", "card-idea"), open = T.button("", "card-open", () => edit(item));
            card.dataset.kind = item.kind;
            add(open, T.thumbnail(item) || T.icon(item.kind), el("strong", "", item.title), item.where && el("span", "", item.where));
            card.dataset.item = item.id;
            T.reference(card, item);
            add(card, open, menu(item, items));
            return card;
        }), add(el("li"), addCard("Add an idea", "")));
        list.ondragover = event => { if (dragged) event.preventDefault(); };
        list.ondrop = event => { event.preventDefault(); if (dragged) move(dragged, null, null); };
        return list;
    }

    function daySection(day, at, all) {
        const items = inOrder(day), wrap = el("section", "one-day"), body = el("div", "day-body");
        wrap.id = "day-" + day;
        for (const item of state.items.filter(item => item.end_day === day)) {
            body.append(el("p", "ending", `${item.kind === "stay" ? "Check out of" : "Arrive:"} ${item.title}${item.end ? " at " + item.end : ""}`));
        }
        const more = T.button("Add a plan", "add-button", () => pick(day));
        more.setAttribute("aria-label", `Add to day ${at + 1}`);
        more.prepend(T.icon("plus"));
        add(body, group(items, day), at === 0 && starter(), more);
        if (dock && document.documentElement.dataset.assistant === "true") body.append(T.button("Ask about this day", "ask-day", () => dockAsk(day)));
        const section = fold(day, "Day " + (at + 1), T.show(day, {weekday: "long"}), body);
        const date = el("span", "day-date");
        date.setAttribute("aria-hidden", "true");
        add(date, el("span", "", T.show(day, {month: "short"})), el("strong", "", T.show(day, {day: "numeric"})));
        const summary = section.querySelector("summary");
        summary.prepend(date);
        summary.setAttribute("aria-label", "Day " + (at + 1) + ", " + T.show(day, {dateStyle: "full"}));
        wrap.append(section);
        if (all.length > 1) {
            const remove = T.button("", "cross remove-day", () => removeDay(day, at));
            remove.title = "Remove day " + (at + 1);
            remove.setAttribute("aria-label", remove.title);
            remove.append(T.icon("trash"));
            wrap.append(remove);
        }
        return wrap;
    }

    const HIDDEN = "voyager-trip-start-" + id;
    function starter() {
        if (state.items.length || window.Voyager.stored(HIDDEN)) return null;
        const box = el("div", "starter");
        add(box, el("p", "", "Start with a place to visit, a meal or a booking."),
            T.cross("Hide this", () => { window.Voyager.store(HIDDEN, "1"); box.remove(); }));
        return box;
    }

    function itinerary() {
        const box = el("div", "trip-workspace"), schedule = el("div", "schedule");
        const ideas = inOrder(null), all = days(), title = el("h2", "plan-title", "Day by day");
        const outside = state.items.filter(item => item.day && (item.day < state.trip.start || item.day > state.trip.end))
            .sort((a, b) => a.day < b.day ? -1 : 1);
        title.append(el("span", "", T.counted(all.length, "day")));
        const shelf = fold("ideas", "Ideas", String(ideas.length),
            el("p", "hint", ideas.length ? "Use the menu on an idea to move it to a day." : "Save places here until you know which day to visit."), ideaCards(ideas));
        shelf.classList.add("idea-shelf");
        shelf.querySelector("h2").prepend(T.icon("ideas"));
        add(box, schedule, shelf);
        schedule.append(title);
        if (outside.length) {
            const section = el("section", "outside");
            add(section, el("h3", "", "Outside your trip dates"), el("p", "hint", "These are booked, so they keep their own dates."), group(outside));
            schedule.append(section);
        }
        const more = T.button("Add day", "add-day", addDay);
        more.id = "add-day";
        more.prepend(T.icon("plus"));
        add(schedule, ...all.map(daySection), more);
        return box;
    }

    const ideasTab = () => add(el("div"), el("h2", "plan-title", "Ideas"),
        el("p", "hint", "Save ideas for later. Use the menu on an idea to move it to a day."), ideaCards(inOrder(null)));
    const notesTab = () => add(el("div", "notes-tab"), notes(), checklist());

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
            if (await save([...ticks, {text: text.value.trim(), done: false}])) root.querySelector(".add-tick input").focus();
        };
        add(form, T.field("Add to the checklist", text), go);
        add(section, el("h2", "", "Checklist"), list, form);
        return section;
    }

    function notes() {
        const section = el("section", "side-part"), text = T.input("textarea", typing ?? state.trip.notes, {maxLength: 10000, rows: 6});
        const status = el("p", "hint note-status", typing === null ? "" : "Not saved yet");
        text.id = "trip-notes";
        text.placeholder = "Write down reminders, addresses or packing tips…";
        status.setAttribute("role", "status");
        const save = async () => {
            clearTimeout(timer);
            const sent = typing;
            if (sent === null) return;
            const now = () => root.querySelector(".note-status") || el("p");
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
        if (!dock) document.title = state.trip.title + " · Voyager";
        else { dock.named(state.trip); window.assistantUI?.invalidate(id, state.revision); }
        const focus = root.activeElement, hadNotes = focus?.id === "trip-notes" && [focus.selectionStart, focus.selectionEnd];
        const panel = el("div");
        panel.id = "panel";
        panel.setAttribute("role", "tabpanel");
        panel.setAttribute("aria-labelledby", "tab-" + tab);
        panel.append({itinerary, ideas: ideasTab, notes: notesTab}[tab]());
        page.replaceChildren(head(), tabs(), panel);
        if (hadNotes && tab === "notes") { const text = root.getElementById("trip-notes"); text.focus(); text.setSelectionRange(...hadNotes); }
    }

    function rename() {
        const title = T.input("text", state.trip.title, {maxLength: 120, autocomplete: "off"});
        T.ask("Rename trip", [T.field("Trip name", title)], "Save", () => {
            if (!title.value.trim()) throw new Error("Type a name.");
            return saveAbout({title: title.value.trim()});
        });
    }

    /** Only the first day is asked. Every plan moves with it, except what is booked, and the person sees that first. */
    function changeDates() {
        const effect = el("div", "effect"), last = T.between(state.trip.start, state.trip.end);
        effect.setAttribute("role", "status");
        const lines = {moved: "Move to a new date", outside: "Booked, so they keep their own date"};
        let agreed = null;
        T.askWhen(state.trip.start, async (start, dialog) => {
            const wanted = {dates: {start, end: T.nextDay(start, last)}, shift: true};
            if (agreed !== start) {
                const {summary} = await change("POST", "/dates", wanted), found = Object.entries(lines).filter(([key]) => summary[key].length);
                if (found.length) {
                    effect.replaceChildren(...found.map(([key, words]) => add(el("p"), el("strong", "", words + ": "), summary[key].join(", "))));
                    agreed = start;
                    dialog.querySelector(".primary").textContent = "Change dates";
                    return false;
                }
            }
            await change("POST", "/dates", {...wanted, apply: true});
            draw();
            say("Dates changed.");
        }, {parts: [effect], changed(dialog) { agreed = null; effect.replaceChildren(); dialog.querySelector(".primary").textContent = "Save"; }});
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
    const listeners = new AbortController();
    const listen = (target, type, handler) => target.addEventListener(type, handler, {signal: listeners.signal});
    listen(window, "beforeunload", event => { if (typing !== null) event.preventDefault(); });
    listen(root, "click", event => {
        for (const open of root.querySelectorAll(".item-menu[open]")) if (!open.contains(event.target)) open.open = false;
    });
    listen(root, "keydown", event => {
        const open = event.key === "Escape" && root.querySelector(".item-menu[open]");
        if (open) { open.open = false; open.querySelector("summary").focus(); }
    });
    const ready = load().then(() => true).catch(error => {
        page.replaceChildren();
        const back = el("a", "", "Back to My trips");
        back.href = "/trips";
        T.problem(error.message, back);
    });
    return {ready, pick, reload: load, canLeave: () => typing === null,
        dispose() { listeners.abort(); clearToast(); clearTimeout(timer); }};
};

if (document.getElementById("trip")) {
    const id = location.pathname.split("/").pop();
    document.getElementById("plan-with-chat").href = "/#trip=" + id;
    window.mountTrip(id);
}
