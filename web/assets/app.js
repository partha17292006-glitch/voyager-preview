"use strict";

const tripLabels = {
    flight: { title: "Flights", icon: "✈︎", singular: "flight" },
    hotel: { title: "Stays", icon: "⌂", singular: "hotel" },
    activity: { title: "Things to do", icon: "⌖", singular: "activity" },
};

const elements = Object.fromEntries(
    ["sidebar", "new-trip", "trip-list", "storage-note", "drawer-backdrop", "menu-button",
        "workspace-title", "conversation-scroll", "welcome", "conversation", "messages",
        "request-status", "composer", "prompt", "send", "price-hint"]
        .map(id => [id, document.getElementById(id)])
);

const storageKey = "voyager-session-v1";
const pendingTrips = new Set();
const mobileLayout = window.matchMedia("(max-width: 800px)");
const workspace = document.querySelector(".workspace");

function sessionToken() {
    const bytes = crypto.getRandomValues(new Uint8Array(32));
    return btoa(String.fromCharCode(...bytes)).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
}

function makeTrip() {
    return { id: crypto.randomUUID(), title: "New trip", messages: [], draft: "", retryableSections: [] };
}

function loadSession() {
    if (accountId) {
        const trip = makeTrip();
        return {trips:[trip], activeId:trip.id};
    }
    try {
        const saved = JSON.parse(sessionStorage.getItem(storageKey));
        if (saved?.token && Array.isArray(saved.trips) && saved.trips.some(trip => trip.id === saved.activeId)) {
            return saved;
        }
    } catch {
        // A corrupt or unavailable browser session can start fresh.
    }
    const initialTrip = makeTrip();
    return { token: sessionToken(), trips: [initialTrip], activeId: initialTrip.id };
}

const session = loadSession();

function saveSession() {
    if (accountId) return;
    try {
        sessionStorage.setItem(storageKey, JSON.stringify(session));
    } catch {
        elements["storage-note"].textContent = "Trip history may be lost if you reload this page.";
    }
}

function activeTrip() {
    return session.trips.find(trip => trip.id === session.activeId);
}

function create(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
}

function icon(className, symbol) {
    const mark = create("span", className, symbol);
    mark.setAttribute("aria-hidden", "true");
    return mark;
}

function action(label, handler, disabled = false) {
    const button = create("button", "action-button", label);
    button.type = "button";
    button.disabled = disabled;
    button.addEventListener("click", handler);
    return button;
}

function setDrawer(open, restoreFocus = true) {
    const visible = mobileLayout.matches && open;
    elements.sidebar.classList.toggle("is-open", visible);
    elements["drawer-backdrop"].hidden = !visible;
    elements["menu-button"].setAttribute("aria-expanded", String(visible));
    elements["menu-button"].setAttribute("aria-label", visible ? "Close trips menu" : "Open trips menu");
    workspace.inert = visible;
    if (visible) {
        document.getElementById("home").focus();
    } else if (restoreFocus && mobileLayout.matches) {
        elements["menu-button"].focus();
    }
}

function activate(trip) {
    if (trip.id !== session.activeId) window.assistantUI?.clear();
    if (trip.remote) return openRemote(trip);
    session.activeId = trip.id;
    elements.prompt.value = trip.draft;
    setDrawer(false, false);
    saveSession();
    setFullChat(trip.messages.length > 0);  // a past conversation opens in full, a new one in the chat window
    if (fullChat) openChat(false);
    else slideChat(true);
    render("reply");
    elements.prompt.focus();
}

function newTrip() {
    const spare = session.trips.find(trip => !trip.remote && !trip.messages.length && !trip.draft);
    const trip = spare || makeTrip();
    if (!spare) session.trips.unshift(trip);
    activate(trip);
}

function renderTripList() {
    const query = document.getElementById("trip-search").value.trim().toLowerCase();
    const entries = session.trips.filter(trip => (trip.remote || trip.messages.length || trip.draft) &&
        trip.title.toLowerCase().includes(query));
    if (!entries.length) {
        const empty = create("p", "trip-empty", query ? "No matching chats." : "Your chats will show here.");
        elements["trip-list"].replaceChildren(empty);
        if (olderTrips) elements["trip-list"].append(action("Load earlier trips", listEarlierTrips));
        return;
    }
    const buttons = entries.map(trip => {
        const row = create("div", "trip-row");
        const button = create("button", "trip-link");
        button.type = "button";
        button.title = trip.title;
        if (trip.id === session.activeId) button.setAttribute("aria-current", "true");
        const symbol = glyph(pendingTrips.has(trip.id) ? "time" : "chat");
        button.append(symbol, create("span", "trip-link-label", trip.title));
        button.addEventListener("click", () => activate(trip));
        const remove = create("button", "trip-delete");
        remove.type = "button";
        remove.setAttribute("aria-label", "Delete chat: " + trip.title);
        remove.title = "Delete chat";
        remove.disabled = pendingTrips.has(trip.id);  // A running turn finishes first.
        remove.append(glyph("trash"));
        remove.addEventListener("click", () => deleteTrip(trip));
        row.append(button, remove);
        return row;
    });
    if (olderTrips) buttons.push(action("Earlier trips", listEarlierTrips));
    elements["trip-list"].replaceChildren(...buttons);
}

pictograms.trash = "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6";

async function deleteTrip(trip) {
    if (pendingTrips.has(trip.id)) return;
    if (!confirm(`Delete "${trip.title}"? The chat and its search history are removed for good. Saved copies stay in your library.`)) return;
    if (accountId) {
        try {
            await accountApi("/trips/" + trip.id, "DELETE");
        } catch (error) {
            elements["storage-note"].textContent = error.message;
            return;
        }
        accountEvents?.postMessage("refresh");  // Other open tabs reload their list.
    }
    session.trips = session.trips.filter(item => item.id !== trip.id);
    if (session.activeId === trip.id) newTrip();
    else {
        saveSession();
        renderTripList();
    }
}

function safeSource(value) {
    try {
        const url = new URL(value);
        if (["https:", "http:"].includes(url.protocol) && !url.username && !url.password) return url.href;
    } catch {
        // Ignore incomplete or invalid provider links.
    }
    return "";
}

const dateFormat = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", timeZone: "UTC" });

function shortDate(value) {
    const date = new Date(value.slice(0, 10) + "T00:00:00Z");
    return Number.isNaN(date.getTime()) ? value.slice(0, 10) : dateFormat.format(date);
}

function localTime(value) {
    return shortDate(value) + " " + value.slice(11, 16);
}

function optionPrice(option) {
    if (typeof option.price === "number") {
        try {
            const format = new Intl.NumberFormat(undefined, { style: "currency", currency: option.currency, currencyDisplay: "code" });
            return format.format(option.price);
        } catch {
            return String(option.price);
        }
    }
    return option.price_text || (option.kind === "activity" ? "" : "Price unavailable");
}

function renderOption(option, trip, canSelect = false, headingLevel = "h3") {
    const card = create("article", "option-card");
    const row = create("div", "option-head");
    row.append(create(headingLevel, "", option.title));
    const price = optionPrice(option);
    if (price) row.append(create("span", "option-price", option.kind === "hotel" && option.price != null ? "Stay total " + price :
        option.journey && option.price != null ? "Fare " + price : price));
    card.append(row);

    if (option.kind === "flight") {
        if (option.cabin) card.append(create("p", "option-meta", "Cabin · " + option.cabin.replaceAll("_"," ")));
        if (option.quoted_at) card.append(create("p", "option-meta", "Saved quote · " + new Date(option.quoted_at).toLocaleString()));
        const journey = option.journey;
        if (journey) {
            const tags = create("div", "journey-labels");
            for (const label of journey.labels) tags.append(create("span", "", label));
            card.append(tags, create("strong", "journey-route", journey.route));
            if (journey.minutes != null || journey.total != null) {
                const summary = [];
                if (journey.total != null) summary.push("₹" + journey.total.toLocaleString("en-IN") + " incl. ₹" + journey.transfer_cost.toLocaleString("en-IN") + " transfers");
                if (journey.minutes != null) summary.push(Math.floor(journey.minutes / 60) + "h " + journey.minutes % 60 + "m");
                card.append(create("p", "journey-total", "Estimated " + (option.return_departure ? "round trip" : "journey") + " · " + summary.join(" · ")));
            }
        }
        const segments = (option.details || []).filter(line => line.includes("→") && line.includes("·"));
        if (segments.length || option.numbers?.length) {
            const numbers = option.numbers?.length ? option.numbers : segments.map(line => line.split("·")[0].trim()).filter(n => !n.includes("→"));
            if (numbers.length) card.append(create("p", "option-meta", "Flight numbers · " + numbers.join(" / ")));
        }
        const times = localTime(option.departure) + " → " + localTime(option.arrival);
        const stops = option.stops === 0 ? "Nonstop" : option.stops + (option.stops === 1 ? " stop" : " stops");
        card.append(create("p", "option-meta", times + " local time · " + stops));
        if (option.return_departure && option.return_arrival) {
            card.append(create("p", "option-meta", "Return " + localTime(option.return_departure) + " → " + localTime(option.return_arrival) + " local time"));
        }
    } else if (option.rating != null) {
        const label = option.kind === "hotel" ? "Guest rating " : "Rating ";
        card.append(create("p", "option-meta", label + option.rating + " / 5"));
    }

    if (option.kind === "hotel") {
        const facts = [];
        if (option.centre_km != null) facts.push(option.centre_km + " km from centre (straight line)");
        if (option.check_in_time) facts.push("Check-in " + option.check_in_time);
        if (option.check_out_time) facts.push("Check-out " + option.check_out_time);
        if (option.free_cancellation) facts.push("Free cancellation listed · verify rate");
        if (option.price != null && option.tax_inclusive === false) facts.push("Taxes unconfirmed");
        if (facts.length) card.append(create("p", "option-meta", facts.join(" · ")));
        if (option.visit_count != null) {
            const costs = [option.visit_count + " visits fit"];
            if (option.travel_minutes != null) costs.push(option.travel_minutes + " min driving");
            if (option.local_cost != null) costs.push("₹" + option.local_cost.toLocaleString("en-IN") + " local travel");
            if (option.effective_cost != null) costs.push("Stay + travel ≈ ₹" + option.effective_cost.toLocaleString("en-IN"));
            card.append(create("p", "journey-total", costs.join(" · ")));
        }
    }
    if (option.details?.length) {
        const disclosure = create("details", "option-details");
        const list = create("ul");
        list.append(...option.details.map(detail => create("li", "", detail)));
        disclosure.append(create("summary", "", "Details"), list);
        card.append(disclosure);
    }

    const actions = optionActions(option, trip, canSelect);
    if (option.kind !== "flight") {
        PlaceView.attach(card, option, option.kind === "hotel" ? "View hotel" : "View place", actions);
    }
    if (actions.childElementCount) card.append(actions);
    return card;
}

function optionActions(option, trip, canSelect) {
    const actions = create("div", "option-actions");
    if (typeof canSelect === "string") {
        const label = option.kind === "hotel" ? "Use this stay" : "Use this flight";
        actions.append(action(label, () => {
            const content = "Use " + option.title + " for my trip.";
            trip.messages.push({role: "user", content});
            requestTurn(trip, {thread_id: trip.id, turn_id: crypto.randomUUID(),
                prompt: content + " My choice is " + canSelect + ".", ...window.assistantUI.payload()});
        }, pendingTrips.has(trip.id)));
    } else if (canSelect && option.kind === "hotel") {
        actions.append(action("Use this stay", () => {
            trip.messages.push({role: "user", content: "Plan my visits from " + option.title + "."});
            requestTurn(trip, {thread_id: trip.id, turn_id: crypto.randomUUID(), select_hotel_id: option.id});
        }, pendingTrips.has(trip.id)));
    } else if (canSelect) {
        actions.append(action("Use this flight", () => {
            trip.messages.push({ role: "user", content: "Use " + option.title + " for my trip." });
            requestTurn(trip, {thread_id: trip.id, turn_id: crypto.randomUUID(), select_flight_id: option.id});
        }, pendingTrips.has(trip.id)));
    }
    if (accountId) actions.append(tripPanel.button(option));
    const source = option.kind === "flight" && safeSource(option.source_url);
    if (source) {
        const link = create("a", "source-link", "View source ↗");
        link.href = source;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        actions.append(link);
    }
    return actions;
}

function chatChoice(result, option) {
    if (document.documentElement.dataset.assistant === "true" && /^r[0-9]+$/.test(result.dataset_id) && option.kind !== "activity") return result.dataset_id + "." + (result.options.indexOf(option) + 1);
    if (!result.chat || !result.dataset_id || option.kind === "activity") return false;
    return "option " + (result.options.indexOf(option) + 1) + " in " + result.dataset_id;
}

function resultTable(result, trip, selectable) {
    const scroll = create("div", "result-table-wrap");
    scroll.tabIndex = 0;
    scroll.setAttribute("role", "region");
    scroll.setAttribute("aria-label", tripLabels[result.section].title);
    const table = create("table", "result-table");
    const fields = [["Option", (o, i) => (i + 1) + ". " + o.title], [result.section === "hotel" ? "Stay total" : "Price", o => optionPrice(o) || "Unknown"]];
    if (result.section === "flight") {
        fields.push(["Flight", o => (o.numbers || []).join(" / ") || "Unknown"],
            ["Cabin", o => o.cabin?.replaceAll("_", " ") || "Unknown"],
            ["Departure", o => localTime(o.departure)], ["Arrival", o => localTime(o.arrival)],
            ["Stops", o => o.stops === 0 ? "Nonstop" : String(o.stops)]);
        if (result.options.some(o => o.return_departure)) fields.push(["Return", o => o.return_departure ? localTime(o.return_departure) : "—"]);
        if (result.options.some(o => o.quoted_at)) fields.push(["Quoted", o => o.quoted_at ? new Date(o.quoted_at).toLocaleString() : "—"]);
    } else {
        fields[0][1] = (o, i) => PlaceView.attach(create("div", "table-place", (i + 1) + ". " + o.title),
            o, o.kind === "hotel" ? "View hotel" : "View place");
        fields.push(["Rating", o => o.rating == null ? "Unknown" : o.rating + " / 5"]);
        if (result.section === "hotel") fields.push(["Taxes", o => o.tax_inclusive ? "Included" : "Unconfirmed"]);
    }
    fields.push(["Details", o => {
        const details = create("details", "option-details");
        details.append(create("summary", "", "View details"));
        for (const fact of o.details || []) details.append(create("p", "", fact));
        details.append(optionActions(o, trip, chatChoice(result, o) || (selectable && o.kind === "flight")));
        return details;
    }]);
    const comparison = result.display_format === "comparison";
    const rows = [fields.map(([label]) => label),
        ...result.options.map((o, i) => fields.map(([, field]) => field(o, i)))];
    const grid = comparison ? rows[0].map((_, i) => rows.map(row => row[i])) : rows;
    for (const [i, values] of grid.entries()) {
        const tr = create("tr");
        for (const [j, value] of values.entries()) {
            const cell = create(i === 0 || j === 0 ? "th" : "td");
            if (!i || !j) cell.scope = !i ? "col" : "row";
            cell.append(value);
            tr.append(cell);
        }
        table.append(tr);
    }
    scroll.append(table);
    return scroll;
}

function renderSection(result, trip, latestFlight, reply) {
    const section = create("section", "result-section" + (result.status === "error" ? " has-error" : ""));
    const labels = tripLabels[result.section];
    const heading = create("div", "result-heading");
    heading.append(icon("result-icon " + result.section + "-icon", labels.icon), create("h2", "", labels.title));
    section.append(heading);
    if (result.message && result.message !== reply) section.append(create("p", "result-message", result.message));
    if (result.road_note) {
        const surface = create("div", "journey-total", result.road_note + " ");
        const roadUrl = safeSource(result.road_url);
        if (roadUrl) {
            const link = create("a", "source-link", roadUrl.includes("openstreetmap.org") ? "OpenStreetMap ↗" : "Check driving route ↗");
            link.href = roadUrl;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            surface.append(link);
        }
        section.append(surface);
    }
    const directSource = safeSource(result.source_url);
    if (directSource) {
        const actions = create("div", "option-actions");
        const link = create("a", "source-link", directSource.includes("geoapify.com") ? "Geoapify ↗" : result.section === "flight" ? "Check Google Flights ↗" : "View source ↗");
        link.href = directSource;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        actions.append(link);
        section.append(actions);
    }

    if (result.days?.length) {
        const options = new Map(result.options.map(option => [option.id, option]));
        for (const day of result.days) {
            const disclosure = create("details", "day-plan");
            disclosure.open = day.day === 1;
            let label = "Day " + day.day;
            if (day.on_date) label += " · " + shortDate(day.on_date);
            disclosure.append(create("summary", "", label));
            for (const note of day.notes || []) disclosure.append(create("p", "day-note", note));
            const visits = new Map((day.visits || []).map(v => [v.activity_id, v]));
            for (const id of day.activity_ids) {
                if (!options.has(id)) continue;
                const visit = visits.get(id);
                const card = renderOption(options.get(id), trip, false, "h3");
                if (visit) {
                    const time = create("div", "visit-time", visit.start + " – " + visit.end);
                    time.append(create("span", "", "~" + visit.travel_minutes + " min to get there"));
                    card.prepend(time);
                    const hours = visit.hours ? "Listed hours · " + visit.hours : "Opening hours unconfirmed";
                    card.append(create("p", "day-note", hours + (visit.provisional ? " · Verify this stop" : "")));
                }
                disclosure.append(card);
            }
            if (day.visits?.length) {
                let summary = "~" + day.return_minutes + " min back · " + day.travel_minutes + " min total travel";
                if (day.local_cost != null) summary += " · ~₹" + day.local_cost.toLocaleString("en-IN");
                disclosure.append(create("p", "day-note", summary));
            } else if (!day.activity_ids.length) {
                disclosure.append(create("p", "option-meta", "Free time"));
            }
            section.append(disclosure);
        }
        if (result.section === "activity" && /^r\d+$/.test(result.dataset_id)) {
            for (const day of result.days) for (const id of day.activity_ids) options.delete(id);
            if (options.size) {
                section.append(create("h3", "day-note", "Unscheduled stops"));
                for (const option of options.values()) section.append(renderOption(option, trip, false, "h3"));
            }
        }
    } else if (result.options?.length && ["table", "comparison"].includes(result.display_format)) {
        section.append(resultTable(result, trip, latestFlight.has(result) && !result.historical));
    } else if (result.options?.length) {
        const list = create("div", "option-list");
        const currentStays = result.section === "hotel" && result.base_name &&
            result === trip.messages.flatMap(m => m.sections || []).findLast(r => r.section === "hotel" && !r.historical);
        for (const option of result.options) {
            const base = option.kind === "hotel" && result.base_name && option === result.options[0];
            const card = renderOption(option, trip, chatChoice(result, option) || (!result.historical && (latestFlight.has(result) || (currentStays && !base))));
            if (base) card.prepend(create("p", "base-badge", "Itinerary base"));
            list.append(card);
        }
        section.append(list);
    }

    if (result.fetched_at && result.status === "ok") {
        const fetched = new Date(result.fetched_at);
        if (!Number.isNaN(fetched.getTime())) {
            section.append(create("p", "search-time", "Searched " + fetched.toLocaleString([], { dateStyle: "medium", timeStyle: "short" })));
        }
    }
    return section;
}

function renderComparison(comparison, budget, trip, latest, request) {
    const panel = create("section", "comparison");
    panel.append(create("h2", "", "Your trip options"), create("p", "comparison-note", comparison.message));
    const meta = [];
    if (comparison.checked) meta.push(comparison.checked + " combinations checked");
    if (comparison.locked.length) meta.push("Fixed choices · " + comparison.locked.join(" and "));
    if (comparison.oldest_quote) meta.push("Oldest search · " + new Date(comparison.oldest_quote).toLocaleString());
    if (meta.length) panel.append(create("p", "day-note", meta.join(" / ")));
    const grid = create("div", "plan-grid");
    for (const plan of comparison.plans) {
        const card = create("article", "plan-card");
        const currency = plan.currency === "INR" ? "₹" : plan.currency + " ";
        const money = amount => currency + (amount / 100).toLocaleString("en-IN", {maximumFractionDigits: 2});
        const range = (low, high) => low === null ? "Unknown" : money(low) + (low === high ? "" : " – " + money(high));
        const heading = create("div", "plan-heading");
        heading.append(create("h3", "", plan.label));
        if (plan.unknowns.length) heading.append(create("span", "plan-warning", "Incomplete"));
        else if (plan.over_target_minor) heading.append(create("span", "plan-warning", "Over target"));
        card.append(heading, create("strong", "plan-price", range(plan.low_minor, plan.high_minor)));
        card.append(create("div", "day-note", (plan.unknowns.length ? "Priced items only" : "Group estimate") +
            " · " + plan.party + (plan.party === 1 ? " traveler" : " travelers")));
        if (budget) {
            const meter = create("progress", "budget-meter");
            meter.max = budget.ceiling_minor;
            meter.value = plan.high_minor;
            meter.setAttribute("aria-label", "Upper estimate against maximum");
            const over = plan.over_target_minor;
            const delta = over ? money(over) + " over target (" + (100 * over / budget.target_minor).toFixed(1) + "%)"
                : money(budget.target_minor - plan.high_minor) + " below target";
            card.append(meter, create("p", over ? "plan-warning" : "day-note",
                plan.unknowns.length ? "Budget fit unconfirmed" : delta + " at high end"));
        }
        const flight = plan.flight;
        card.append(create("p", "plan-route", (flight.journey?.route || flight.title) + " · " + flight.title),
            create("p", "day-note", localTime(flight.departure) + " → " + localTime(flight.arrival)));
        if (flight.return_departure) card.append(create("p", "day-note", "Return " + localTime(flight.return_departure)
            + (flight.return_arrival ? " → " + localTime(flight.return_arrival) : "")));
        card.append(PlaceView.attach(create("div", "plan-route", plan.hotel.title), plan.hotel, "View hotel"));
        const facts = [Object.keys(plan.places).length + " visits"];
        if (plan.travel_minutes != null) facts.push(Math.floor(plan.travel_minutes / 60) + "h " + plan.travel_minutes % 60 + "m total travel");
        card.append(create("p", "day-note", facts.join(" · ")), create("p", "plan-reason", plan.reason));
        if (plan.unknowns.length) card.append(create("p", "plan-warning", "Unpriced · " + plan.unknowns.join(", ")));
        const costs = create("details", "plan-detail");
        costs.append(create("summary", "", "Cost breakdown"));
        const quoted = create("p", "plan-route", "Quoted subtotal · " + money(plan.quoted_minor));
        costs.append(quoted);
        for (const item of plan.expenses) {
            const row = create("div", "expense");
            row.append(create("strong", "", item.name), create("span", "", range(item.low_minor, item.high_minor)),
                create("small", "", item.kind + " · " + item.basis));
            costs.append(row);
        }
        costs.append(create("p", "day-note", "Per person · " + range(Math.round(plan.low_minor / plan.party), Math.round(plan.high_minor / plan.party))));
        const days = create("details", "plan-detail");
        days.append(create("summary", "", "Day-by-day itinerary"));
        for (const day of plan.days) {
            days.append(create("p", "plan-route", "Day " + day.day + (day.on_date ? " · " + shortDate(day.on_date) : "")));
            for (const note of day.notes) days.append(create("p", "day-note", note));
            if (!day.visits.length) days.append(create("p", "day-note", "Free time"));
            for (const v of day.visits) {
                const title = plan.places[v.activity_id];
                days.append(PlaceView.attach(create("div", "day-note", v.start + "–" + v.end + " · " + title +
                    (v.provisional ? " · Verify" : "")), {title, media: plan.place_media?.[v.activity_id]}));
            }
        }
        card.append(costs, days);
        for (const note of plan.warnings) card.append(create("p", "day-note", note));
        const links = create("div", "option-actions");
        const href = safeSource(flight.source_url);
        if (href) {
            const link = create("a", "source-link", "Flight ↗");
            link.href = href;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            links.append(link);
        }
        if (latest && comparison.locked.length < 2) {
            links.prepend(action("Use this plan", () => {
                trip.messages.push({role: "user", content: "Keep the flight and hotel in " + plan.label + "."});
                const choice = comparison.chat ? {
                    prompt: "Use the " + plan.label + " plan with flight " + flight.numbers.join("/") +
                        " departing " + flight.departure + " and hotel " + plan.hotel.title + "."
                } : {select_plan_id: plan.id};
                requestTurn(trip, {thread_id: trip.id, turn_id: crypto.randomUUID(), ...choice});
            }, pendingTrips.has(trip.id)));
        }
        const inspect = action("View plan & map", () => openPlan({plan, budget, request, title: trip.title,
            searched: comparison.oldest_quote, tripId: trip.id}));
        inspect.classList.add("inspect-plan");
        card.append(inspect, links);
        grid.append(card);
    }
    if (grid.childElementCount) panel.append(grid);
    if (comparison.plans.length) panel.append(create("p", "day-note", "Expand a plan to see its own schedule. Individual search results are separate."));
    return panel;
}

function renderMessage(message, trip, latestFlight) {
    const item = create("article", "message " + message.role);
    if (message.role === "user") {
        item.append(create("span", "visually-hidden", "You"), create("p", "user-copy", message.content));
        return item;
    }
    const body = create("div", "assistant-body");
    body.append(create("p", "assistant-label", "Voyager"), replyBody(message.content));
    workflowView.link(body, message.traceId);
    if (message.comparison) {
        const latest = trip.messages.findLast(m => m.comparison || m.sections?.length);
        body.append(renderComparison(message.comparison, message.budget, trip, latest === message, message.request));
    }
    const sections = message.sections || [];
    const multipleDates = new Set(sections.map(flightDay).filter(Boolean)).size > 1;
    for (const result of sections) {
        if (!Object.hasOwn(tripLabels, result.section)) continue;
        if (!result.options?.length && !result.days?.length && !result.source_url && result.message === message.content) continue;
        const section = renderSection(result, trip, latestFlight, message.content);
        body.append(multipleDates && flightDay(result) ? flightDisclosure(result, section) : section);
    }
    if (message.assistant) window.assistantUI.render(body, message.assistant, trip);
    item.append(icon("assistant-mark"), body);
    return item;
}

function renderRequestStatus(trip) {
    const status = elements["request-status"];
    status.replaceChildren();
    const panel = create("div", "status-panel");
    if (pendingTrips.has(trip.id)) {
        const message = create("p", "planning", "Planning your trip");
        message.setAttribute("role", "status");
        const dots = icon("loading-indicator");
        dots.append(create("i"),create("i"),create("i"));
        message.append(dots);
        panel.append(message);
        workflowView.link(panel, trip.failedRequest?.traceId);
    } else if (trip.failedRequest) {
        panel.classList.add("error");
        const message = create("p", "", trip.failedRequest.error);
        message.setAttribute("role", "alert");
        panel.append(message);
        panel.append(action("Edit trip details", openTripForm));
        workflowView.link(panel, trip.failedRequest.traceId);
        if (trip.failedRequest.retryable) {
            panel.append(action("Retry request", () => requestTurn(trip, trip.failedRequest.payload)));
        }
    } else if (trip.retryableSections.length) {
        const sections = trip.retryableSections;
        const label = sections.length === 1 && Object.hasOwn(tripLabels, sections[0])
            ? "Retry " + tripLabels[sections[0]].singular + " search" : "Retry failed searches";
        panel.append(action(label, () => requestTurn(trip, {
            thread_id: trip.id,
            turn_id: crypto.randomUUID(),
            retry_sections: sections,
        })));
    }
    if (panel.childElementCount) status.append(icon("assistant-mark"), panel);
}

function updateComposer(trip) {
    const prompt = elements.prompt;
    prompt.style.height = "auto";
    prompt.style.height = Math.min(prompt.scrollHeight, 142) + "px";
    elements.send.disabled = pendingTrips.has(trip.id) || !prompt.value.trim();
}

function render(scrollTo = "keep") {
    const trip = activeTrip();
    workflowView.sync(trip);
    document.getElementById("edit-trip").disabled = pendingTrips.has(trip.id);
    const hasMessages = trip.messages.length > 0;
    updatePlanner(trip);
    tripPanel.sync(trip);
    elements.welcome.hidden = fullChat;
    elements.conversation.hidden = !hasMessages;
    elements["workspace-title"].textContent = hasMessages && fullChat ? trip.title : "Trip planner";
    elements["workspace-title"].title = hasMessages && fullChat ? trip.title : "";
    if (fullChat) {
        elements["workspace-title"].setAttribute("role", "heading");
        elements["workspace-title"].setAttribute("aria-level", "1");
    } else {
        elements["workspace-title"].removeAttribute("role");
        elements["workspace-title"].removeAttribute("aria-level");
    }
    renderTripList();
    renderTripPlan(trip);
    if (hasMessages) {
        const results = trip.messages.flatMap(message => message.sections || []);
        const recentFlights = results.filter(result => result.section === "flight" && !result.historical);
        const latestFlight = new Set();
        for (const result of recentFlights.reverse()) {
            latestFlight.add(result);
            if (!result.additional_page) break;
        }
        elements.messages.replaceChildren(...trip.messages.map(message => renderMessage(message, trip, latestFlight)));
        if (trip.before) elements.messages.prepend(action("Show earlier messages", () => openRemote(trip, true)));
        elements["price-hint"].hidden = !results.some(result => result.options?.some(option => option.price != null));
        renderRequestStatus(trip);
    } else {
        elements.messages.replaceChildren();
        elements["request-status"].replaceChildren();
        elements["price-hint"].hidden = true;
    }
    updateComposer(trip);
    const scroller = fullChat ? elements["conversation-scroll"] : document.getElementById("chat-scroll");
    const lastReply = elements.messages.lastElementChild;
    if (scrollTo === "reply" && !trip.failedRequest && lastReply?.classList.contains("assistant")) {
        scroller.scrollTop += lastReply.getBoundingClientRect().top - scroller.getBoundingClientRect().top - 20;
    } else if (scrollTo !== "keep" && hasMessages) {
        scroller.scrollTop = scroller.scrollHeight;
    } else if (!hasMessages) {
        scroller.scrollTop = 0;
    }
}

function sendPrompt(trip, message, { keepDraft = false, label = message } = {}) {
    if (!message || pendingTrips.has(trip.id)) return;
    if (!trip.messages.length) {
        trip.title = message.replace(/\s+/g, " ").slice(0, 100);
    }
    if (!keepDraft) {
        trip.draft = "";
        elements.prompt.value = "";
    }
    trip.messages.push({ role: "user", content: label });
    requestTurn(trip, { thread_id: trip.id, turn_id: crypto.randomUUID(), prompt: message, ...window.assistantUI.payload() });
}

function assistantMessage(trip, data, traceId) {
    if (["chat", "assistant"].includes(data.completion?.engine)) {
        for (const section of data.sections || []) section.chat = true;
        if (data.comparison) data.comparison.chat = true;
    }
    if (trip && data.trip) trip.details = data.trip;
    if (trip && data.trip_plan) trip.plan = data.trip_plan;
    if (trip && data.requested_sections?.length) trip.scope = data.requested_sections;
    let content = data.reply;
    if (data.budget_summary) {
        const {currency, target_minor, ceiling_minor} = data.budget_summary;
        content += "\n\nGroup budget · " + currency + " " + (target_minor / 100).toLocaleString("en-IN")
            + (target_minor === ceiling_minor ? " strict maximum" : " · flexible up to " + (ceiling_minor / 100).toLocaleString("en-IN"))
            + (data.comparison ? "." : ". Individual search results do not include a complete trip total.");
    }
    if (trip) trip.retryableSections = data.retryable_sections;
    return { role: "assistant", traceId, content, sections: data.sections,
        comparison: data.comparison, budget: data.budget_summary, request: data.trip, assistant: data.assistant };
}

async function requestTurn(trip, payload) {
    if (pendingTrips.has(trip.id)) return;
    pendingTrips.add(trip.id);
    const trace = workflowView.begin(trip, payload);
    trip.failedRequest = { payload, traceId:trace.id, error: "This request was interrupted. Retry to continue.", retryable: true };
    saveSession();
    if (trip === activeTrip()) {
        render("end");
        elements.messages.lastElementChild?.classList.add("arriving");
    } else renderTripList();

    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 90000);
    try {
        const response = await voyagerFetch("/chat/stream", {
            method: "POST",
            body: JSON.stringify(payload),
            signal: controller.signal,
        });
        const {code, data} = response.ok ? await workflowView.read(response, trace) :
            {code:response.status, data:await response.json().catch(() => null)};
        if (code !== 200) {
            trip.failedRequest = {
                payload,
                error: typeof data?.detail === "string" ? data.detail : "Voyager could not process this request.",
                retryable: code === 429 || code >= 500,
            };
        } else if (typeof data?.reply !== "string" || !Array.isArray(data.sections) || !Array.isArray(data.retryable_sections)) {
            trip.failedRequest = { payload, error: "The planner returned an unexpected response.", retryable: true };
        } else {
            trip.messages.push(assistantMessage(trip, data, trace.id));
            trip.failedRequest = null;
        }
    } catch (error) {
        const message = error.name === "AbortError" ? "The planner timed out." : "Cannot reach the planner right now.";
        trip.failedRequest = { payload, error: message, retryable: true };
    } finally {
        clearTimeout(timeout);
        if (trip.failedRequest) trip.failedRequest.traceId = trace.id;
        workflowView.finish(trace, trip.failedRequest);
        pendingTrips.delete(trip.id);
        saveSession();
        if (trip === activeTrip()) {
            render("reply");
            if (!trip.failedRequest) elements.messages.lastElementChild?.classList.add("arriving");
        } else renderTripList();
    }
}

function updateDraft() {
    const trip = activeTrip();
    const wasVisible = Boolean(trip.draft);
    trip.draft = elements.prompt.value;
    updateComposer(trip);
    if (!trip.messages.length && wasVisible !== Boolean(trip.draft)) renderTripList();
    saveSession();
}

elements["new-trip"].addEventListener("click", newTrip);
elements["menu-button"].addEventListener("click", () => setDrawer(true));
elements["drawer-backdrop"].addEventListener("click", () => setDrawer(false));
mobileLayout.addEventListener("change", () => setDrawer(false, false));
window.addEventListener("keydown", event => {
    if (event.key === "Escape" && elements.sidebar.classList.contains("is-open")) setDrawer(false);
});

elements.prompt.addEventListener("input", updateDraft);
let previousWidth;
new ResizeObserver(([entry]) => {
    if (entry.contentRect.width === previousWidth) return;
    previousWidth = entry.contentRect.width;
    updateComposer(activeTrip());
}).observe(elements.prompt);
elements.prompt.addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
    if (mobileLayout.matches && window.matchMedia("(pointer: coarse)").matches) return;
    event.preventDefault();
    if (!elements.send.disabled) elements.composer.requestSubmit();
});

elements.composer.addEventListener("submit", event => {
    event.preventDefault();
    const text = elements.prompt.value.trim();
    if (text) sendPrompt(activeTrip(),planPrompt(activeTrip(),text),{label:text});
});

const dialog = document.getElementById("trip-dialog");
const form = document.getElementById("trip-form");
const fields = form.elements;
const splitList = value => value.split(",").map(v => v.trim()).filter(Boolean);

function updateTripForm() {
    const parts = fields.scope.value.split(",");
    const full = parts.length === 3;
    if (full) parts.push("full");
    form.querySelector("[data-budget-tip]").hidden = !full;
    const inr = fields.currency.value.toUpperCase() === "INR";
    fields.food_per_day.placeholder = inr ? "Auto · ₹500–900" : "Enter allowance";
    fields.ticket_per_visit.placeholder = inr ? "Auto · ₹200–500" : "Enter allowance";
    if (parts.includes("flight") && fields.trip_type.value === "round_trip") parts.push("return");
    for (const label of form.querySelectorAll("[data-part]")) {
        label.hidden = !label.dataset.part.split(" ").some(part => parts.includes(part));
        label.querySelector("input,select").disabled = label.hidden;
    }
    form.querySelector("[data-flight-tip]").hidden = !parts.includes("flight");
    const travelers = Number(fields.adults.value) + splitList(fields.child_ages.value).length;
    const total = Number(fields.budget.value) * (fields.budget_basis.value === "person" ? travelers : 1);
    const limit = fields.budget_mode.value === "strict" ? total : total * 1.1;
    document.getElementById("budget-preview").value = total > 0
        ? "Group target · " + fields.currency.value.toUpperCase() + " " + total.toLocaleString("en-IN")
            + " · Maximum " + limit.toLocaleString("en-IN", {maximumFractionDigits: 2}) : "";
}

function openTripForm() {
    const trip = activeTrip();
    if (pendingTrips.has(trip.id)) return;
    form.reset();
    document.getElementById("profile-status").textContent = "";
    const prior = trip.details || readLibrary().preferences || {};
    const failed = trip.failedRequest?.payload.search;
    const values = {...prior, ...failed?.changes};
    const scope = failed?.sections || trip.scope || planModes[trip.mode||"trip"][2].split(",");
    fields.scope.value = Object.keys(tripLabels).filter(k => scope.includes(k)).join(",");
    for (const [key, value] of Object.entries(values)) {
        const field = fields.namedItem(key);
        if (field && value != null) field.value = Array.isArray(value) ? value.join(", ") : String(value);
    }
    if (/^[A-Z]{3}$/.test(values.origin || "")) fields.departure_airport.value ||= values.origin;
    if (/^[A-Z]{3}$/.test(values.destination || "")) fields.arrival_airport.value ||= values.destination;
    updateTripForm();
    dialog.showModal();
    dialog.scrollTop = 0;
}

document.getElementById("edit-trip").addEventListener("click", openTripForm);
document.getElementById("close-trip").addEventListener("click", () => dialog.close());
form.addEventListener("input", updateTripForm);
form.addEventListener("submit", event => {
    event.preventDefault();
    const trip = activeTrip();
    const sections = fields.scope.value.split(",");
    const changes = {};
    const clear = [];
    for (const [key, raw] of new FormData(form)) {
        if (key === "scope" || key === "choice_mode") continue;
        const value = raw.trim();
        if (key === "child_ages") changes[key] = splitList(value).map(Number);
        else if (key === "hotel_requirements") changes[key] = splitList(value);
        else if (!value) clear.push(key);
        else if (fields.namedItem(key).type === "number") changes[key] = Number(value);
        else if (key.endsWith("_airport") || key === "currency") changes[key] = value.toUpperCase();
        else if (key === "nonstop") changes[key] = value === "true";
        else changes[key] = value;
    }
    const label = fields.scope.selectedOptions[0].text + " · " + changes.destination;
    if (!trip.messages.length) trip.title = label;
    trip.messages.push({role: "user", content: label});
    dialog.close();
    requestTurn(trip, {thread_id: trip.id, turn_id: crypto.randomUUID(), search: {sections, changes, clear, reset_choices: sections.length === 3 && fields.choice_mode.value === "reset"}});
});

setupWorkspace();
setupDiscovery();
tripPanel.setup();
elements.prompt.disabled = false;
const accountReady = accountId ? loadAccount() : Promise.resolve();
elements.prompt.value = activeTrip().draft;
saveSession();
render("reply");
window.assistantUI.setup();

// Entry points from the travel library. Leave chat and trip deep links untouched.
const entry = new Map([["#discover","browse"], ["#new-chat","new-trip"], ["#saved","library-open"]]).get(location.hash);
if (entry) {
    history.replaceState(history.state, "", location.pathname + location.search);
    if (entry === "library-open") accountReady.then(() => document.getElementById(entry).click());
    else document.getElementById(entry).click();
}
