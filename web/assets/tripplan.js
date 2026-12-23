"use strict";

// The live Trip Plan. It mirrors facts saved by the server and shows only services the traveler asked for.
function planMoney(amount, currency) {
    if (typeof amount !== "number") return "Price unknown";
    try {
        return new Intl.NumberFormat("en-IN", {style:"currency", currency, maximumFractionDigits:0}).format(amount);
    } catch {
        return [currency, amount].filter(Boolean).join(" ");
    }
}

function planHeadline(plan) {
    const b = plan.brief;
    const from = plan.scope.includes("flight") && b.origin;
    const route = from && b.destination ? from + " → " + b.destination : b.destination || from || "New trip";
    const start = b.departure_date || b.check_in;
    const end = b.return_date || b.check_out;
    const children = b.child_ages?.length || 0;
    return [route, start && shortDate(start) + (end ? " – " + shortDate(end) : ""),
        b.adults && b.adults + (b.adults === 1 ? " adult" : " adults"),
        children && children + (children === 1 ? " child" : " children")].filter(Boolean).join(" · ");
}

function planService(name, info) {
    const row = create("section", "plan-row");
    row.append(create("h3", "", tripLabels[name].title));
    const chosen = info.selected;
    if (info.stale) row.append(create("p", "plan-alert", "Your details changed. These need a new search."));
    if (chosen) {
        row.append(create("p", "plan-choice", chosen.title), create("p", "", planMoney(chosen.price, chosen.currency)
            + (name === "hotel" ? " for the stay" : " for everyone")));
        if (chosen.departure) row.append(create("p", "plan-quiet", localTime(chosen.departure) + " → " + localTime(chosen.arrival)));
        if (chosen.return_departure) row.append(create("p", "plan-quiet", "Returns " + localTime(chosen.return_departure)));
    } else if (info.count) {
        row.append(create("p", "", info.count + (info.count === 1 ? " option" : " options")
            + (typeof info.from_price === "number" ? " from " + planMoney(info.from_price, info.currency) : "")));
    } else {
        const text = {not_searched:"Not searched yet", empty:"No matches found", error:"Search failed. Ask me to retry."};
        row.append(create("p", "plan-quiet", text[info.status] || "Needs more details"));
    }
    if (info.itinerary?.rows) {
        const days = create("ol", "plan-days");
        for (const day of info.itinerary.rows) {
            const item = create("li");
            item.append(create("strong", "", "Day " + day.day + (day.date ? " · " + shortDate(day.date) : "")));
            for (const visit of day.visits) item.append(create("span", "", visit));
            if (!day.visits.length) item.append(create("span", "plan-quiet", "Free or travel time"));
            days.append(item);
        }
        row.append(days);
    }
    return row;
}

function planCosts(estimate) {
    const row = create("section", "plan-row");
    row.append(create("h3", "", "Estimated cost"));
    if (estimate.kind === "full") {
        for (const p of estimate.plans || []) row.append(create("p", "", p.label + " · "
            + planMoney(p.low, p.currency) + " – " + planMoney(p.high, p.currency)));
        if (!estimate.plans?.length) row.append(create("p", "", estimate.message));
        return row;
    }
    row.append(create("p", "plan-choice", planMoney(estimate.total, estimate.currency)));
    if (estimate.unpriced?.length) row.append(create("p", "plan-alert", "Some choices have no price, so this is incomplete."));
    else if (estimate.within_budget != null) {
        row.append(create("p", estimate.within_budget ? "plan-quiet" : "plan-alert", estimate.within_budget
            ? "Within your budget" : "Over your budget of " + planMoney(estimate.budget_target, estimate.currency)));
    }
    return row;
}

// Beside the chat the plan can stay open. Above it, an open plan would cover the messages.
let planWide, planFolded = false;
new ResizeObserver(([entry]) => {
    const wide = entry.contentRect.width >= 1040;
    if (wide === planWide) return;
    planWide = wide;
    const panel = document.getElementById("trip-plan");
    if (!wide) {
        planFolded = panel.open;
        panel.open = false;
    } else if (planFolded) {
        planFolded = false;
        panel.open = true;
    }
}).observe(document.querySelector(".workspace"));

function renderTripPlan(trip) {
    const panel = document.getElementById("trip-plan");
    const plan = trip.plan;
    panel.hidden = !plan;
    panel.parentElement.classList.toggle("has-plan", Boolean(plan));
    if (!plan) return;
    if (panel.dataset.trip !== trip.id) {
        panel.dataset.trip = trip.id;
        planFolded = false;
        panel.open = workspace.clientWidth >= 1040;
    }
    const b = plan.brief;
    const heading = create("summary");
    heading.append(create("span", "plan-title", "Trip plan"), create("span", "plan-headline", planHeadline(plan)));
    const body = create("div", "plan-body");
    const facts = [b.journey, b.cabin?.replaceAll("_", " "), b.nonstop && "nonstop only",
        b.budget && "budget " + planMoney(b.budget, b.currency) + (b.budget_basis === "person" ? " each" : ""),
        b.pace && b.pace + " pace", b.interests, b.flight_preferences, b.hotel_preferences,
        ...(b.required_amenities || []), ...(b.notes || [])].filter(Boolean);
    if (facts.length) {
        const list = create("ul", "plan-facts");
        list.append(...facts.map(fact => create("li", "", fact)));
        body.append(list);
    }
    // Readings the traveler did not state outright come first, so a wrong one is caught before they read on.
    if (plan.assumptions?.length) {
        const row = create("section", "plan-row plan-open");
        const list = create("ul");
        list.append(...plan.assumptions.map(text => create("li", "", text)));
        row.append(create("h3", "", "Please check"), list);
        body.append(row);
    }
    for (const name of plan.scope) {
        if (Object.hasOwn(tripLabels, name)) body.append(planService(name, plan.services[name] || {}));
    }
    if (plan.estimate) body.append(planCosts(plan.estimate));
    const open = [...(plan.issues || []), ...(plan.missing || [])];
    if (open.length) {
        const row = create("section", "plan-row plan-open");
        const list = create("ul");
        list.append(...open.map(question => create("li", "", question)));
        row.append(create("h3", "", "Still needed"), list);
        body.append(row);
    }
    panel.replaceChildren(heading, body);
}
