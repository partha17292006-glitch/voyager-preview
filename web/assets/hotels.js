"use strict";
// Hotels page. Provider text is added as text only, and links only when https.
(() => {
    const {el, add, rupees, when, link} = window.Voyager;
    const {$, value, list, people, travelers, start} = window.Finder;
    const ticked = () => [...document.querySelectorAll('input[name="facilities"]:checked')];

    /** A budget may be written as 15,000 or ₹1,50,000. */
    function budget() {
        let text = value("budget").replace(/\s/g, "").replace(/^₹/, "");
        if (/^(\d{1,3}(,\d{3})+|\d{1,2}(,\d\d)*,\d{3})$/.test(text)) text = text.replaceAll(",", "");
        return /^\d{1,9}$/.test(text) ? Number(text) : NaN;
    }

    function read() {
        const data = {}, errors = {};
        for (const [id, word] of [["check_in", "check-in"], ["check_out", "check-out"]]) {
            data[id] = value(id);
            if (!data[id]) errors[id] = `Choose a ${word} date.`;
        }
        if (data.check_in && data.check_out && data.check_out <= data.check_in) {
            errors.check_out = "The check-out date must be after the check-in date.";
        }
        travelers(data, errors);
        if (value("budget")) {
            data.budget = budget();
            if (!(data.budget > 0)) errors.budget = "Enter a whole amount in rupees, more than 0.";
        }
        if (value("hotel_type")) data.hotel_type = value("hotel_type");
        if (ticked().length) data.facilities = ticked().map(box => box.value);
        data.order = value("order");
        return {data, errors};
    }

    const line = () => [
        value("budget") ? "Up to " + (budget() > 0 ? rupees(budget() * 100) : "the price you typed") : "",
        value("hotel_type") ? $("hotel_type").selectedOptions[0].text : "",
        value("order") === "price" ? "Lowest price first" : "",
        ...ticked().map(box => box.parentElement.textContent.trim())].filter(Boolean).join(" · ");

    const count = request => request.adults + (request.child_ages?.length || 0);
    const dates = request => `${when(request.check_in, false)} to ${when(request.check_out, false)}`;
    const nights = request => {
        const number = (Date.parse(request.check_out) - Date.parse(request.check_in)) / 86400000;
        return number === 1 ? "1 night" : number + " nights";
    };
    const trip = request => [request.place.label.split(",")[0], dates(request),
        `${nights(request)} · ${people(count(request))}`];

    function card(hotel, request) {
        const known = typeof hotel.price === "number";
        const rating = typeof hotel.rating === "number"
            ? `Rated ${hotel.rating} out of 5` + (hotel.reviews ? ` by ${Number(hotel.reviews)} people` : "")
            : "No rating yet";
        const times = [hotel.check_in_time ? "Check-in " + hotel.check_in_time : "",
            hotel.check_out_time ? "Check-out " + hotel.check_out_time : ""].filter(Boolean).join(" · ");
        const facts = Array.isArray(hotel.amenities) ? hotel.amenities.slice(0, 12).map(String) : [];
        const url = String(hotel.source_url || "");
        return add(el("article", "card route-card"), el("h3", "", String(hotel.title)),
            add(el("div", "route-head"),
                add(el("div"), el("p", "price", known ? rupees(Math.round(hotel.price * 100)) : "Price not known"),
                    known ? el("p", "hint", `for ${nights(request)}, ` +
                        (hotel.tax_inclusive ? "tax included" : "tax may be extra")) : null),
                add(el("div"), el("p", "total-time", rating))),
            facts.length ? add(el("ul", "chips"), ...facts.map(fact => el("li", "", fact)))
                : el("p", "hint", "Facilities not listed"),
            times ? el("p", "", times) : null,
            url.startsWith("https://") ? link(url, "See this hotel") : null);
    }

    function render(response, request) {
        if (!["options", "nothing"].includes(response?.status)
            || !["options", "unpriced", "notes"].every(key => Array.isArray(response[key]))) throw new Error("bad");
        const body = add(el("div"), el("p", "lead", "In " + request.place.label),
            el("p", "hint", `${dates(request)} · ${nights(request)} · ${people(count(request))}`),
            ...response.options.map(hotel => card(hotel, request)));
        if (response.unpriced.length) {
            body.append(el("h3", "results-group", "Price not known"),
                ...response.unpriced.map(hotel => card(hotel, request)));
        }
        if (response.status === "nothing") {
            body.append(el("p", "notice", "No hotel matched. Try a higher budget or fewer must-haves."));
        }
        if (response.notes.length) body.append(add(el("div", "notice"), list(response.notes.map(String))));
        return {title: response.status === "options" ? "Your hotels" : "No hotel found", body};
    }

    start({
        path: "/hotels", button: "Find hotels", searching: "Finding hotels", couldNot: "We couldn't finish your search",
        icon: "M3 19v-6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v6M3 16h18M5 11V6q0-2 2-2h10q2 0 2 2v5M12 7v4",
        stages: [
            {kind: "hotel", name: "Hotels", waiting: "Searched for your dates", active: "Searching hotels", done: "Hotels searched"},
            {kind: "compare", name: "Your wishes", waiting: "Budget and must-haves", active: "Checking your wishes", done: "Wishes checked"}
        ],
        read, line, trip, render
    });
})();
