"use strict";
// Static inspiration is independent of provider prices and availability.
// id, name, country, days, themes (the first one is the caption), intro, then three ideas.
const places = [
    ["kyoto","Kyoto","Japan",4,"Culture","Walk from quiet temple gardens to the lanterns of Gion.","Higashiyama’s old streets","Arashiyama bamboo grove","A tasting walk through Nishiki Market"],
    ["goa","Goa","India",3,"Beaches","Split a few days between southern beaches, spice farms and old Portuguese streets.","Palolem Beach","The churches of Old Goa","The painted houses of Fontainhas"],
    ["dolomites","Dolomites","Italy",5,"Nature Adventure","Take the scenic route through the Italian Alps, with time for lakeside walks.","Lago di Braies","The meadows of Alpe di Siusi","A cable car ride above Ortisei"],
    ["jaipur","Jaipur","India",3,"Culture","Spend a few days among pink façades, hilltop forts and craft workshops.","The courtyards of Amber Fort","Hawa Mahal at first light","Block printing in Sanganer"],
    ["ladakh","Leh-Ladakh","India",7,"Adventure Nature","Cross high passes between monasteries and blue lakes. Keep the first two days easy to adjust to the altitude.","Pangong Tso","Thiksey Monastery","The dunes of Nubra Valley"],
    ["singapore","Singapore","Singapore",4,"City","Mix waterfront gardens and historic neighborhoods with long hawker centre lunches.","Gardens by the Bay","The shophouses of Kampong Glam","Dinner at Maxwell Food Centre"],
    ["varanasi","Varanasi","India",2,"Culture","See the Ganges by rowboat at dawn, then lose an afternoon in the old city’s lanes.","A sunrise boat ride past the ghats","The evening aarti at Dashashwamedh Ghat","The ruins of Sarnath"],
    ["bali","Bali","Indonesia",6,"Beaches Nature","Pair quiet mornings by the lake with village walks and an afternoon at the coast.","Ulun Danu Beratan Temple","The rice terraces of Jatiluwih","A sunset walk in Sanur"],
    ["munnar","Munnar","India",3,"Nature","Wake up to misty tea estates and spend the day on easy hill walks.","The tea estates around Kolukkumalai","Eravikulam National Park","The Tea Museum"],
    ["istanbul","Istanbul","Türkiye",4,"Culture City","Move between domes, bazaars and ferries on a city that spans two continents.","Hagia Sophia","The Grand Bazaar","A ferry along the Bosphorus"],
    ["udaipur","Udaipur","India",3,"Culture","Slow down beside the lakes, with palace courtyards by day and rooftops at dusk.","The City Palace","A boat ride on Lake Pichola","Sunset at Sajjangarh"],
    ["paris","Paris","France",4,"City","Build a few unhurried days around the Seine, art and neighborhood bakeries.","The Musée d’Orsay","A walk along the Seine","The cafés of Le Marais"],
    ["rishikesh","Rishikesh","India",2,"Adventure","Raft the Ganges in the morning and catch the riverside prayers in the evening.","White-water rafting from Shivpuri","The evening aarti at Parmarth Niketan","The walk to Neer Garh Waterfall"],
    ["swiss-alps","Swiss Alps","Switzerland",6,"Nature Adventure","Ride mountain railways between valley villages, waterfalls and high viewpoints.","The waterfalls of Lauterbrunnen","The train to Jungfraujoch","A lakeside day in Interlaken"],
    ["andaman","Andaman Islands","India",5,"Beaches Adventure","Hop between islands for clear water, coral reefs and quiet white sand.","Radhanagar Beach","Snorkelling off Swaraj Dweep","The Cellular Jail in Sri Vijaya Puram"],
    ["bangkok","Bangkok","Thailand",4,"City Culture","Take the river from temple to temple, then follow the food after dark.","Wat Arun","The Grand Palace","Street food on Yaowarat Road"],
    ["puri","Puri","India",2,"Culture Beaches","Combine a temple town, a long beach and one of India’s great stone monuments.","The Konark Sun Temple","A morning on Puri Beach","The artists’ village of Raghurajpur"],
    ["maldives","Maldives","Maldives",4,"Beaches","Stay on a small island and let the lagoon set the pace.","Snorkelling a house reef","A sandbank picnic","A walk through old Malé"],
    ["darjeeling","Darjeeling","India",3,"Nature","Take the toy train through tea country, with Kangchenjunga on the horizon.","Sunrise from Tiger Hill","The Himalayan Railway to Ghum","A tasting at Happy Valley Tea Estate"],
    ["dubai","Dubai","United Arab Emirates",4,"City Adventure","See the old creek and the tallest tower, then leave the city for the dunes.","The view from Burj Khalifa","An abra ride across Dubai Creek","A desert safari at sunset"],
    ["manarola","Manarola","Italy",3,"Beaches","Explore the Cinque Terre by train, stopping for sea views and local pesto.","Manarola harbor","The cliffside village of Corniglia","A swim in Monterosso"],
    ["agra","Agra","India",2,"Culture","Follow the Yamuna through Mughal gardens, marble tombs and red sandstone gates.","The Taj Mahal","Agra Fort","River views from Mehtab Bagh"],
    ["venice","Venice","Italy",3,"City Culture","Wander canals and quiet squares, then take a boat across the lagoon.","Rialto Market","The lanes of Cannaregio","The islands of Murano and Burano"],
    ["amalfi","Amalfi Coast","Italy",5,"Beaches","Take a slow coastal trip through lemon groves and pastel hillside towns.","The gardens at Villa Cimbrone","A boat ride to Positano","Amalfi’s cathedral square"]
].map(([id,name,country,days,themes,intro,...ideas])=>({id,name,country,days,themes:themes.split(" "),intro,ideas,
    photo:id==="amalfi"?"/assets/amalfi-coast.webp":"/assets/places/"+id+".webp"}));
const placeLabel=place=>place.name===place.country?place.name:place.name+", "+place.country;

// A place can appear in several sections. Short trips count as weekends only within India.
const placeSections=[
    ["Weekend","Weekend getaways","Two or three days within India",p=>p.country==="India" && p.days<=3],
    ["Culture","Culture & heritage","Temples, palaces and old towns",p=>p.themes.includes("Culture")],
    ["Nature","Mountains & nature","Hills, lakes and open views",p=>p.themes.includes("Nature")],
    ["Beaches","Beaches & islands","Warm water and slow days",p=>p.themes.includes("Beaches")],
    ["City","City breaks","Food, streets and skylines",p=>p.themes.includes("City")],
    ["Adventure","Adventure","Rafting, high passes and dunes",p=>p.themes.includes("Adventure")]
];
const placeFilters=[["All"],...placeSections,
    ["India","Trips in India","",p=>p.country==="India"],
    ["International","International trips","",p=>p.country!=="India"]];

const pictograms={
    plus:"M12 5v14M5 12h14", search:"M17 17l4 4M19 10.5a8.5 8.5 0 1 1-17 0 8.5 8.5 0 0 1 17 0",
    heart:"M20.8 5.8a5.5 5.5 0 0 0-7.8 0l-1 1-1-1a5.5 5.5 0 0 0-7.8 7.8l1 1L12 22l7.8-7.4 1-1a5.5 5.5 0 0 0 0-7.8Z",
    panel:"M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM9 4v16",
    compass:"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM16.6 7.4l-2.9 6.3-6.3 2.9 2.9-6.3Z",
    sliders:"M3 6h5m4 0h9M3 12h11m4 0h3M3 18h3m4 0h11M12 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0M18 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0M10 18a2 2 0 1 1-4 0 2 2 0 1 1 4 0",
    logout:"M10 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h5m-1-8h12m-4-4 4 4-4 4",
    map:"M2.5 5.5 9 3l6 2.5L21.5 3v15.5L15 21l-6-2.5L2.5 21zM9 3v15.5M15 5.5V21",
    plane:"m20 7-5 5 1 8-2 1-4-7-4 3-1 3-2-2-2-2 3-1 3-4-6-4 1-2 8 1 5-4q3-2 5-1 2 2 0 6Z",
    bed:"M3 19v-6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v6M3 16h18M5 11V6q0-2 2-2h10q2 0 2 2v5M12 7v4",
    pin:"M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0ZM15 10a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
    left:"M15 6l-6 6 6 6",right:"M9 6l6 6-6 6",send:"m21 3-7 18-4-8-8-4 19-6Zm0 0L10 13",
    chat:"M21 11.5a9 9 0 0 1-9 9c-1.5 0-3.2-.4-4.2-.95L3 21l1.35-4.8A9 9 0 1 1 21 11.5Z",
    time:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l3 2"
};
function glyph(name) {
    const ns="http://www.w3.org/2000/svg";
    const svg=document.createElementNS(ns,"svg"), line=document.createElementNS(ns,"path");
    svg.setAttribute("viewBox","0 0 24 24");
    svg.setAttribute("class","glyph");
    svg.setAttribute("aria-hidden","true");
    line.setAttribute("d",pictograms[name]);
    svg.append(line);
    return svg;
}

const planModes={
    trip:["Five days in Bali for two, with beaches and local food…","Plan trip","flight,hotel,activity"],
    flight:["Mumbai to Delhi next Friday, nonstop if possible…","Find flights","flight"],
    hotel:["A quiet hotel in Jaipur for two nights in March…","Find stays","hotel"],
    activity:["Three days in Kyoto for temples and street food…","Plan days","activity"]
};
const reducedMotion=matchMedia("(prefers-reduced-motion: reduce)");
function moveIndicator() {
    const selected=document.querySelector('.planner-modes [aria-pressed="true"]');
    if (!selected?.offsetWidth) return;
    const line=document.querySelector(".mode-indicator");
    line.style.width=selected.offsetWidth+"px";
    line.style.transform="translateX("+selected.offsetLeft+"px)";
}
function updatePlanner(trip) {
    const home=!trip.messages.length, mode=trip.mode||"trip";
    const bar=document.getElementById("composer-area");
    const host=home?document.getElementById("planner-slot"):workspace;
    if (bar.parentElement!==host) host.append(bar);
    elements.prompt.placeholder=home?planModes[mode][0]:"Ask a follow-up or change your plans…";
    const label=home?planModes[mode][1]:"Send";
    elements.send.querySelector(".send-label").textContent=label;
    elements.send.setAttribute("aria-label",label);
    for (const button of document.querySelectorAll(".planner-modes button")) {
        button.setAttribute("aria-pressed",String(button.dataset.mode===mode));
    }
    if (home) moveIndicator();
}

function planPrompt(trip, text) {
    if (trip.messages.length || !trip.mode || trip.mode==="trip") return text;
    return planModes[trip.mode][1]+"\n"+text;
}

let noticeTimer, galleryStart=0, savingPlace=false;
function notice(text) {
    const box=document.getElementById("messages-notice");
    const modal=document.querySelector("dialog[open]");
    (modal||workspace).append(box);
    box.textContent=text;
    box.hidden=false;
    clearTimeout(noticeTimer);
    noticeTimer=setTimeout(()=>{box.hidden=true;},3000);
}
function refreshSaved() {
    const library=readLibrary(), ids=library.destinations||[];
    const count=document.getElementById("saved-count");
    count.textContent=String(ids.length+library.versions.length);
    count.hidden=count.textContent==="0";
    for (const button of document.querySelectorAll("[data-heart]")) {
        const place=places.find(p=>p.id===button.dataset.heart);
        const saved=ids.includes(place.id);
        button.setAttribute("aria-pressed",String(saved));
        button.setAttribute("aria-label",(saved?"Unsave ":"Save ")+place.name);
        button.title=button.getAttribute("aria-label");
        button.disabled=savingPlace || Boolean(accountId && libraryRevision<0);
    }
}
function favorite(place,changed) {
    const button=create("button","save-place");
    button.type="button";
    button.dataset.heart=place.id;
    button.append(glyph("heart"));
    button.onclick=async()=>{
        if (savingPlace) return;
        const library=readLibrary(), ids=library.destinations||[];
        const remove=ids.includes(place.id);
        library.destinations=remove?ids.filter(id=>id!==place.id):[place.id,...ids];
        savingPlace=true;
        refreshSaved();
        const status=create("span");
        try {
            if (await saveLibrary(library,status,"")) {
                if (changed) changed();
                if (!reducedMotion.matches && button.isConnected) {
                    button.firstElementChild.animate([
                        {transform:"scale(.8)"},{transform:"scale(1.32)"},{transform:"scale(1)"}
                    ],{duration:320,easing:"ease-out"});
                }
                notice(place.name+(remove?" removed from Saved":" saved"));
            } else notice(status.textContent);
        } finally { savingPlace=false; refreshSaved(); }
    };
    return button;
}
function destinationCard(place,back) {
    const card=create("article","destination");
    const button=create("button","open-place");
    button.type="button";
    button.onclick=()=>showPlace(place,back);
    const photo=create("img");
    photo.alt="";
    photo.src=place.photo;
    photo.loading="lazy";
    const label=create("span","place-label"), meta=create("span","place-meta");
    meta.append(place.country,create("span","meta-dot","·"),place.days+" days");
    label.append(create("strong","",place.name),meta);
    button.append(photo,label);
    card.append(button, favorite(place,back===showLibrary?showLibrary:null));
    return card;
}
function drawGallery(direction=0) {
    const holder=document.getElementById("destinations");
    galleryStart=(galleryStart+direction+places.length)%places.length;
    if (!direction) {
        holder.replaceChildren(...places.slice(0,4).map(place=>destinationCard(place)));
    } else {
        // Keep the three overlapping cards, including their loaded photographs.
        holder.querySelector(".leaving")?.remove();
        const next=direction>0;
        const incoming=destinationCard(places[(galleryStart+(next?3:0))%places.length]);
        const outgoing=next?holder.firstElementChild:holder.lastElementChild;
        outgoing.remove();
        if (next) holder.append(incoming);
        else holder.prepend(incoming);
        if (!reducedMotion.matches) {
            const [first,second,third]=holder.children;
            const row=first.offsetTop===third.offsetTop;
            const distance=row?second.offsetLeft-first.offsetLeft:24;
            const timing={duration:350,fill:"backwards",easing:"cubic-bezier(.2,.75,.24,1)"};
            for (const [i,card] of Array.from(holder.children).entries()) {
                card.getAnimations().forEach(animation=>animation.cancel());
                card.animate([
                    {transform:"translateX("+direction*distance+"px)",opacity:row && card!==incoming?1:0},
                    {transform:"translateX(0)",opacity:1}
                ],{...timing,delay:row?0:i*25});
            }
            if (row) {
                // Slide the departing card beyond the crop without leaving it focusable.
                outgoing.inert=true;
                outgoing.classList.add("leaving");
                outgoing.style.width=first.offsetWidth+"px";
                outgoing.style.left=(next?0:holder.lastElementChild.offsetLeft)+"px";
                holder.append(outgoing);
                const exit=outgoing.animate([{transform:"none"},
                    {transform:"translateX("+(-direction*distance)+"px)"}],timing);
                exit.onfinish=exit.oncancel=()=>outgoing.remove();
            }
        }
    }
    refreshSaved();
}
function showPlaces(filter="All") {
    const body=workspacePage("Discover destinations");
    const filters=create("div","filter-row");
    for (const [key] of placeFilters) {
        const control=action(key,()=>{
            showPlaces(key);
            document.querySelector('#plan-body .filter-row [aria-pressed="true"]').focus({preventScroll:true});
        });
        control.setAttribute("aria-pressed",String(key===filter));
        filters.append(control);
    }
    body.append(filters);
    for (const [key,title,note,matches] of filter==="All"?placeSections:placeFilters.filter(([key])=>key===filter)) {
        const section=create("section","place-section"), head=create("div","place-section-head");
        const heading=create("h3","subheading",title), grid=create("div","destination-grid compact");
        heading.id="places-"+key.toLowerCase();
        section.setAttribute("aria-labelledby",heading.id);
        head.append(heading);
        if (note) head.append(create("p","day-note",note));
        grid.append(...places.filter(matches).map(p=>destinationCard(p,()=>showPlaces(filter))));
        section.append(head,grid);
        body.append(section);
    }
    const credits=create("a","photo-credits","Photo credits");
    credits.href="/assets/places/credits.html";
    credits.target="_blank";
    credits.rel="noopener";
    body.append(credits);
    refreshSaved();
}
function savedPlaces(body,library) {
    body.append(create("h3","subheading","Destinations"));
    const saved=(library.destinations||[]).map(id=>places.find(p=>p.id===id)).filter(Boolean);
    if (saved.length) {
        const grid=create("div","destination-grid compact");
        grid.append(...saved.map(place=>destinationCard(place,showLibrary)));
        body.append(grid);
    } else body.append(create("p","day-note","Tap the heart on a destination to save it here."));
    body.append(action("Discover destinations",()=>showPlaces()));
    refreshSaved();
}
function showPlace(place, back) {
    const body=workspacePage(placeLabel(place));
    if (back) body.append(action("Back to collection",back));
    const cover=create("div","place-cover"),photo=create("img");
    photo.src=place.photo; photo.alt="";
    cover.append(photo,favorite(place));
    body.append(cover,create("p","guide-caption",place.themes[0]+" · "+place.days+" days"),
        create("p","guide-intro",place.intro),create("h3","subheading","Ideas for your trip"));
    const list=create("ul","guide-list");
    for (const idea of place.ideas) list.append(create("li","",idea));
    const controls=create("div","guide-actions");
    const start=(mode)=>{
        document.getElementById("plan-dialog").close();
        const spare=session.trips.find(t=>!t.remote && !t.messages.length && !t.draft);
        const trip=spare || makeTrip();
        if (!spare) session.trips.unshift(trip);
        activate(trip);
        trip.title=placeLabel(place);
        trip.mode=mode;
        const target=placeLabel(place);
        const prompt={trip:"Plan a "+place.days+"-day trip to "+target+". I’d love to include "+place.ideas.join(", ")+".",
            hotel:"I’d like to stay in "+target+" for "+(place.days-1)+" nights.",
            flight:"I’m flying to "+target+".",activity:"Plan "+place.days+" days in "+target+" including "+place.ideas.join(", ")+"."};
        elements.prompt.value=prompt[mode];
        updatePlanner(trip); updateDraft();
        elements.prompt.focus();
        elements.prompt.scrollIntoView({block:"center"});
    };
    const mode=activeTrip().messages.length?"trip":activeTrip().mode||"trip";
    const plan=action(mode==="trip"?"Plan "+place.days+" days in "+place.name:planModes[mode][1]+(mode==="flight"?" to ":" in ")+place.name,()=>start(mode));
    plan.classList.add("primary");
    controls.append(plan);
    if (mode!=="trip") controls.append(action("Plan a full trip",()=>start("trip")));
    body.append(list,controls);
    refreshSaved();
}
function setupDiscovery() {
    const byId=id=>document.getElementById(id);
    for(const el of document.querySelectorAll("[data-symbol]")) el.prepend(glyph(el.dataset.symbol));
    const indicatorObserver=new ResizeObserver(moveIndicator);
    indicatorObserver.observe(document.querySelector(".planner-modes"));
    for (const button of document.querySelectorAll(".planner-modes button")) indicatorObserver.observe(button);
    for(const button of document.querySelectorAll(".planner-modes button")) button.onclick=()=>{
        activeTrip().mode=button.dataset.mode;
        updatePlanner(activeTrip());updateComposer(activeTrip());saveSession();elements.prompt.focus();
    };
    byId("browse").onclick=byId("all-places").onclick=()=>showPlaces();
    byId("hero-place").onclick=()=>showPlace(places.find(p=>p.id==="amalfi"));
    byId("previous-places").onclick=()=>drawGallery(-1);
    byId("next-places").onclick=()=>drawGallery(1);
    byId("preferences-open").onclick=()=>{setDrawer(false,false);editPreferences();};
    const search=byId("trip-search");
    search.oninput=renderTripList;
    byId("toggle-search").onclick=()=>{
        search.hidden=!search.hidden;
        byId("toggle-search").setAttribute("aria-expanded",String(!search.hidden));
        if (!search.hidden) search.focus();
        else {search.value="";renderTripList();}
    };
    const collapse=byId("rail-toggle");
    collapse.onclick=()=>{
        const folded=document.querySelector(".app").classList.toggle("rail-folded");
        collapse.setAttribute("aria-expanded",String(!folded));
        collapse.setAttribute("aria-label",folded?"Expand sidebar":"Collapse sidebar");
    };
    drawGallery();
}
