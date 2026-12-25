"use strict";
// Itinerary page. Provider text is added as text only, and links only when https.
(() => {
    const {el, add, when, link} = window.Voyager;
    const {$, value, list, start} = window.Finder;
    const interests = () => ["interest_1", "interest_2"].map(value).filter(Boolean);
    const length = request => (Date.parse(request.last_day) - Date.parse(request.first_day)) / 86400000 + 1;
    const days = number => number === 1 ? "1 day" : number + " days";
    const dates = request => request.first_day === request.last_day ? when(request.first_day, false)
        : `${when(request.first_day, false)} to ${when(request.last_day, false)}`;
    const paces = {relaxed: "1 visit a day", balanced: "2 visits a day", packed: "4 visits a day"};
    const detail = request => `${days(length(request))} · up to ${paces[request.pace]}`;

    function read() {
        const data = {pace: value("pace")}, errors = {};
        for (const [id, word] of [["first_day", "first"], ["last_day", "last"]]) {
            data[id] = value(id);
            if (!data[id]) errors[id] = `Choose the ${word} day.`;
        }
        if (data.first_day && data.last_day) {
            if (data.last_day < data.first_day) errors.last_day = "The last day cannot be before the first day.";
            else if (length(data) > 10) errors.last_day = "We can plan at most 10 days. Choose an earlier last day.";
        }
        if (interests().length) data.interests = interests();
        return {data, errors};
    }

    function visit(stop) {
        const url = String(stop.url || "");
        const hours = stop.hours ? "Hours that day: " + stop.hours + (stop.hours_unknown ? " (check first)" : "")
            : "Hours unknown, check first";
        return add(el("li"), el("h4", "", `${stop.start} to ${stop.end} · ${stop.title}`),
            el("p", "hint", `${Number(stop.travel_minutes)} min travel before` + (stop.estimated ? " (estimated)" : "")),
            el("p", stop.hours_unknown ? "check-hours" : "", hours),
            typeof stop.rating === "number" ? el("p", "", `Rated ${stop.rating} out of 5`) : null,
            url.startsWith("https://") ? link(url, "See this place") : null);
    }

    function card(day) {
        const visits = Array.isArray(day.visits) ? day.visits : [];
        return add(el("article", "card route-card"), el("h3", "", `Day ${Number(day.day)} · ${when(day.on_date, false)}`),
            visits.length ? add(el("ol", "day-visits"), ...visits.map(visit))
                : el("p", "hint", "Nothing planned for this day."),
            visits.length ? el("p", "hint", `${Number(day.return_minutes)} min back to the centre` +
                (day.return_estimated ? " (estimated)" : "")) : null,
            ...(day.notes || []).map(note => el("p", "hint", String(note))));
    }

    const names = (title, items) => items.length
        ? [el("h3", "results-group", title), add(el("div", "card route-card"), list(items.map(String)))] : [];

    function render(response, request) {
        if (!["plan", "nothing"].includes(response?.status)
            || !["days", "left_out", "no_location", "notes"].every(key => Array.isArray(response[key]))) {
            throw new Error("bad");
        }
        const body = add(el("div"), el("p", "lead", "In " + request.place.label),
            el("p", "hint", `${dates(request)} · ${detail(request)}`));
        if (response.status === "nothing") {
            body.append(el("p", "notice", "No visits fit these days. Try other dates, a nearby town or other interests."));
        } else {
            body.append(...response.days.map(card));
        }
        body.append(...names("Places left out", response.left_out),
            ...names("Not planned: location unknown", response.no_location));
        if (response.notes.length) body.append(add(el("div", "notice"), list(response.notes.map(String))));
        return {title: response.status === "plan" ? "Your days" : "No plan made", body};
    }

    start({
        path: "/itinerary", button: "Plan my days", searching: "Planning your days",
        couldNot: "We couldn't finish your plan",
        icon: "M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0ZM15 10a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
        stages: [
            {kind: "activity", name: "Places", waiting: "Places to see", active: "Searching places", done: "Places found"},
            {kind: "schedule", name: "Your days", waiting: "Visit times and travel", active: "Planning your days",
                done: "Days planned"}
        ],
        read, line: () => interests().join(" · "),
        trip: request => [request.place.label.split(",")[0], dates(request), detail(request)],
        render
    });
})();
