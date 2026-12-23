"use strict";

const libraryKey = "voyager-saved-v1";
let routeMap;
const profileFields=["cabin","pace","currency","flight_preferences","hotel_preferences","hotel_requirements",
    "activity_preferences","transfer_rate","departure_window","nonstop","budget_mode"];

function readLibrary() {
    if (accountId) return structuredClone(accountLibrary);
    try {
        const stored = JSON.parse(localStorage.getItem(libraryKey));
        if (Array.isArray(stored?.versions)) return stored;
    } catch { /* Browser storage may be unavailable. */ }
    return {versions: []};
}

async function saveLibrary(library, status, message) {
    if (accountId) {
        try {
            const saved = await accountApi("/library", "PUT", {...library,revision:libraryRevision});
            libraryRevision = saved.revision;
            accountLibrary = library;
            refreshSaved();
            status.textContent = message.replace("on this browser","to your account").replace("in this browser","to your account");
            return true;
        } catch (error) { status.textContent = error.message; return false; }
    }
    try {
        localStorage.setItem(libraryKey, JSON.stringify(library));
        refreshSaved();
        status.textContent = message;
        return true;
    } catch {
        status.textContent = "Could not save. Check browser storage or remove an old version.";
        return false;
    }
}

function workspacePage(title) {
    routeMap?.remove();
    routeMap = null;
    setDrawer(false, false);
    const modal = document.getElementById("plan-dialog");
    const body = document.getElementById("plan-body");
    document.getElementById("plan-title").textContent = title;
    body.replaceChildren();
    if (!modal.open) modal.showModal();
    modal.scrollTop = 0;
    return body;
}

function editPreferences() {
    const body=workspacePage("Travel preferences");
    const settings=create("form","form-grid preference-grid");
    const defaults=readLibrary().preferences||{};
    body.append(create("p","day-note","These defaults apply to new trip forms. You can change them for each search."),settings);
    for (const key of profileFields) {
        const label=fields[key].closest("label").cloneNode(true);
        label.hidden=false;
        const control=label.querySelector("input,select");
        control.disabled=false;
        if (control.tagName==="SELECT") control.value=(control.querySelector("[selected]")||control.options[0]).value;
        else control.value=control.defaultValue;
        if (defaults[key]!=null) control.value=Array.isArray(defaults[key])?defaults[key].join(", "):defaults[key];
        settings.append(label);
    }
    const save=create("button","action-button primary","Save preferences");
    save.type="submit";
    const status=create("p","day-note wide");
    status.setAttribute("role","status");
    settings.append(save,status);
    settings.onsubmit=async event=>{
        event.preventDefault();
        const library=readLibrary();
        library.preferences=Object.fromEntries(new FormData(settings));
        library.preferences.hotel_requirements=splitList(library.preferences.hotel_requirements);
        save.disabled=true;
        await saveLibrary(library,status,"Preferences saved.");
        save.disabled=false;
    };
}

function setupWorkspace() {
    const modal = document.getElementById("plan-dialog");
    document.getElementById("plan-close").onclick = () => modal.close();
    modal.onclose = () => {
        routeMap?.remove();
        routeMap = null;
    };
    document.getElementById("library-open").onclick = showLibrary;
    document.getElementById("save-profile").onclick = () => {
        const library = readLibrary();
        library.preferences = {};
        for (const key of profileFields) {
            if (fields[key]?.value) library.preferences[key] = key==="hotel_requirements" ? splitList(fields[key].value) : fields[key].value;
        }
        saveLibrary(library, document.getElementById("profile-status"),
            "Saved on this browser for new trip forms. Dates, budget amounts and passenger details are excluded.");
    };
}

function showLibrary() {
    const body = workspacePage("Saved");
    const library = readLibrary();
    savedPlaces(body,library);
    body.append(create("h3","subheading","Trip plans"));
    const status = create("p", "day-note", accountId ? "Saved privately to your account." : "Saved only in this browser. Clearing site data removes these copies.");
    body.append(status);
    if (library.preferences) {
        const profile = create("details", "plan-detail");
        profile.append(create("summary", "", "My form defaults"));
        for (const [key, value] of Object.entries(library.preferences)) {
            profile.append(create("p", "day-note", key.replaceAll("_", " ") + " · " + value));
        }
        profile.append(action("Forget preferences", async () => {
            delete library.preferences;
            if (await saveLibrary(library, status, "")) showLibrary();
        }));
        body.append(profile);
    }
    if (!library.versions.length) body.append(create("p", "", "Open a full trip and save a version to see it here."));
    for (const item of library.versions) {
        const row = create("article", "version-row");
        row.append(create("strong", "", item.title + " · " + item.plan.label),
            create("p", "day-note", "Version " + item.version + " · " + new Date(item.saved).toLocaleString() +
                " · " + item.plan.hotel.title));
        const controls = create("div", "option-actions");
        controls.append(action("Open version", () => openPlan(item)));
        if (item.request) controls.append(action("Replan a copy", () => {
            document.getElementById("plan-dialog").close();
            const copy = makeTrip();
            copy.details = item.request;
            copy.title = item.title;
            session.trips.unshift(copy);
            activate(copy);
            openTripForm();
        }));
        controls.append(action("Remove", async () => {
            if (!confirm("Remove this saved version?")) return;
            library.versions = library.versions.filter(v => v.key !== item.key);
            if (await saveLibrary(library, status, "")) showLibrary();
        }));
        row.append(controls);
        body.append(row);
    }
}

function dayMap(container, plan, day) {
    routeMap?.remove();
    routeMap = null;
    container.replaceChildren();
    const coords = plan.coordinates || {};
    const markers = [{name: plan.hotel.title, point: plan.hotel.coordinates, tag: "H"},
        ...day.visits.map((v, i) => ({name: plan.places[v.activity_id], point: coords[v.activity_id], tag: String(i+1)}))];
    const usable = markers.filter(m => m.point);
    if (!day.visits.length || !usable.length || !window.L) {
        container.append(create("p", "day-note", "Map unavailable for this day. See the schedule below."));
        return;
    }
    const mapBox = create("div", "route-map");
    mapBox.setAttribute("aria-label", "Map of daily stops");
    container.append(mapBox);
    const map = routeMap = L.map(mapBox, {scrollWheelZoom:false, attributionControl:false});
    const layer = L.layerGroup().addTo(map);
    if (usable.length === markers.length) {
        L.polyline([...usable.map(m => m.point), usable[0].point], {color:"#17654e",weight:3,dashArray:"6 5"}).addTo(layer);
    }
    for (const m of usable) {
        const symbol = L.divIcon({className:"map-number",html:m.tag,iconSize:[28,28]});
        L.marker(m.point,{icon:symbol,title:m.name}).bindPopup(create("strong","",m.name)).addTo(layer);
    }
    map.fitBounds(usable.map(m=>m.point),{padding:[35,35],maxZoom:14});
    const tiles = action("Load street map", () => {
        L.control.attribution({prefix:false}).addTo(map);
        L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
            maxZoom:19,attribution:'© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>'
        }).addTo(map);
        tiles.remove();
    });
    container.append(create("p","day-note","H = hotel. Numbers follow visit order. Dashed lines show sequence, not driving directions." +
        (usable.length < markers.length ? " Stops without coordinates are omitted." : "") +
        " Loading streets requests map tiles from OpenStreetMap."),tiles);
}

function openPlan(item) {
    const {plan, budget} = item;
    const body = workspacePage(plan.label + " · " + (item.request?.destination || plan.flight.journey?.route || "Trip"));
    const money = n => n == null ? "Unknown" : (plan.currency === "INR" ? "₹" : plan.currency + " ") +
        (n/100).toLocaleString("en-IN", {maximumFractionDigits:2});
    const buttons = create("div", "option-actions");
    const status = create("p","day-note",item.saved ? "Version " + item.version + " · Saved " + new Date(item.saved).toLocaleString() : "");
    status.setAttribute("role","status");
    buttons.append(action("Save version", () => {
        const lib = readLibrary();
        const version = 1 + Math.max(0,...lib.versions.filter(v=>v.tripId===item.tripId).map(v=>v.version));
        lib.versions.unshift({...item, key:crypto.randomUUID(),saved:Date.now(),version});
        saveLibrary(lib,status,"Version " + version + " saved in this browser.");
    }),action("Download PDF",()=>downloadPlan(plan,status)), action("Saved plans",showLibrary));
    body.append(buttons,status);
    const cost = create("section","expense-chart");
    cost.append(create("h3","",money(plan.low_minor) + " – " + money(plan.high_minor)),
        create("p","day-note",(plan.unknowns.length ? "Partial estimate" : "Group estimate") +
            (budget ? " · Target " + money(budget.target_minor) : "") + " · Bars show shares of the upper estimate"));
    for (const row of plan.expenses) {
        const entry=create("div","cost-row");
        const bar=create("span","cost-track");
        const fill=create("span","cost-fill");
        fill.style.width = (100*(row.high_minor || 0)/Math.max(1,plan.high_minor)) + "%";
        bar.append(fill);
        entry.append(create("span","",row.name),bar,create("strong","",money(row.high_minor)));
        cost.append(entry);
    }
    if (plan.unknowns.length) cost.append(create("p","plan-warning","Unpriced · "+plan.unknowns.join(", ")));
    body.append(cost,create("h3","",plan.hotel.title),create("p","day-note",plan.flight.title+" · "+
        localTime(plan.flight.departure)+" → "+localTime(plan.flight.arrival)));
    if (plan.flight.return_departure) body.append(create("p","day-note","Return · "+localTime(plan.flight.return_departure)));
    const tabs=create("div","day-controls");
    const mapBox=create("div","map-wrap");
    const timeline=create("div","timeline");
    body.append(tabs,mapBox,timeline);
    function display(day) {
        for (const b of tabs.children) b.setAttribute("aria-pressed",String(b.dataset.day===String(day.day)));
        timeline.replaceChildren();
        for (const note of day.notes) timeline.append(create("p","day-note",note));
        if (!day.visits.length) timeline.append(create("p","day-note","Free time"));
        for (const [i,v] of day.visits.entries()) {
            const stop=create("article","timeline-stop");
            stop.append(create("span","visit-time",v.start+" – "+v.end),create("strong","",(i+1)+". "+plan.places[v.activity_id]),
                create("p","day-note",v.travel_minutes+" min transfer · "+(v.hours || "Hours unconfirmed")));
            timeline.append(stop);
        }
        if (day.visits.length) timeline.append(create("p","day-note",day.return_minutes+" min back · Local travel "+money(day.local_cost == null ? null : day.local_cost*100)));
        dayMap(mapBox,plan,day);
    }
    for (const day of plan.days) {
        const b=action(day.on_date ? shortDate(day.on_date) : "Day "+day.day,()=>display(day));
        b.dataset.day=day.day;
        tabs.append(b);
    }
    if (plan.days.length) display(plan.days.find(d=>d.visits.length) || plan.days[0]);
    for (const note of plan.warnings) body.append(create("p","day-note",note));
}

async function downloadPlan(plan,status) {
    try {
        const response = await voyagerFetch("/itinerary.pdf", {method:"POST",body:JSON.stringify(plan)});
        if (!response.ok) throw new Error();
        const link = create("a");
        link.href = URL.createObjectURL(await response.blob());
        link.download = "Voyager-"+plan.label+".pdf";
        link.click();
        setTimeout(()=>URL.revokeObjectURL(link.href),60000);
    } catch {
        status.textContent = "PDF export failed. Check that the local planner is running.";
    }
}
