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
    plus:"M12 5v14M5 12h14", home:"M3.5 11 12 4l8.5 7M6 9.5V20h12V9.5M10 20v-6h4v6", search:"M17 17l4 4M19 10.5a8.5 8.5 0 1 1-17 0 8.5 8.5 0 0 1 17 0",
    heart:"M20.8 5.8a5.5 5.5 0 0 0-7.8 0l-1 1-1-1a5.5 5.5 0 0 0-7.8 7.8l1 1L12 22l7.8-7.4 1-1a5.5 5.5 0 0 0 0-7.8Z",
    panel:"M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM9 4v16",
    compass:"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM16.6 7.4l-2.9 6.3-6.3 2.9 2.9-6.3Z",
    sliders:"M3 6h5m4 0h9M3 12h11m4 0h3M3 18h3m4 0h11M12 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0M18 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0M10 18a2 2 0 1 1-4 0 2 2 0 1 1 4 0",
    logout:"M10 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h5m-1-8h12m-4-4 4 4-4 4",
    map:"M2.5 5.5 9 3l6 2.5L21.5 3v15.5L15 21l-6-2.5L2.5 21zM9 3v15.5M15 5.5V21",
    plane:"m20 7-5 5 1 8-2 1-4-7-4 3-1 3-2-2-2-2 3-1 3-4-6-4 1-2 8 1 5-4q3-2 5-1 2 2 0 6Z",
    bed:"M3 19v-6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v6M3 16h18M5 11V6q0-2 2-2h10q2 0 2 2v5M12 7v4",
    pin:"M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0ZM15 10a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
    route:"M8 18.5a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0M21 5.5a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0M8 18.5h8.5a3.25 3.25 0 0 0 0-6.5h-9a3.25 3.25 0 0 1 0-6.5H16",
    left:"M15 6l-6 6 6 6",right:"M9 6l6 6-6 6",send:"m21 3-7 18-4-8-8-4 19-6Zm0 0L10 13",
    chat:"M21 11.5a9 9 0 0 1-9 9c-1.5 0-3.2-.4-4.2-.95L3 21l1.35-4.8A9 9 0 1 1 21 11.5Z",
    expand:"M14 4h6v6M20 4l-7 7M10 20H4v-6M4 20l7-7",shrink:"M20 10h-6V4M14 10l7-7M4 14h6v6M10 14l-7 7",close:"M6 6l12 12M18 6 6 18",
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
let chatMove;
/** The chat bubble on the home page. Inside a conversation the message box is part of the page. */
function openChat(open) {
    chatMove?.cancel();
    const panel=document.getElementById("chat-panel");
    panel.hidden=!open;
    document.getElementById("chat-hint").hidden=open;
    const bubble=document.getElementById("chat-bubble");
    bubble.setAttribute("aria-expanded",String(open));
    bubble.setAttribute("aria-label",open?"Close chat":"Plan by chatting");
}
const chatOpen=()=>document.getElementById("chat-bubble").getAttribute("aria-expanded")==="true";
/** The window grows out of the round button and goes back into it. */
function slideChat(open) {
    if (open===chatOpen()) return;
    openChat(open);
    if (reducedMotion.matches) return;
    const panel=document.getElementById("chat-panel");
    panel.hidden=false;
    chatMove=panel.animate([{opacity:0,transform:"scale(.08)"},{opacity:1,offset:.45},{opacity:1,transform:"none"}],
        {duration:open?420:300,easing:open?"cubic-bezier(.2,.8,.2,1)":"cubic-bezier(.6,0,.8,.3)",direction:open?"normal":"reverse",fill:open?"none":"forwards"});
    if (!open) chatMove.onfinish=()=>openChat(false);
}
// The chat opens as a window over the home page and fills the page only when the traveler asks. Kept for a reload of this tab.
let fullChat=false;
try { fullChat=sessionStorage.getItem("voyager-full-chat")==="1"; } catch { /* private mode */ }
function setFullChat(full) {
    fullChat=full;
    try { sessionStorage.setItem("voyager-full-chat",full?"1":"0"); } catch { /* private mode */ }
}
function resizeChat(full) {
    const change=()=>{
        setFullChat(full);
        openChat(!full);
        render("reply");
        elements.prompt.focus();
    };
    if (!document.startViewTransition || reducedMotion.matches) return change();
    workspace.classList.add("chat-moving");  // the window and the full page glide into each other, see appearance.css
    const move=document.startViewTransition(change);
    move.ready.catch(()=>{});  // skipped, for example in a hidden tab: the size still changes
    move.finished.finally(()=>workspace.classList.remove("chat-moving"));
}
function updatePlanner(trip) {
    const started=trip.messages.length>0;
    if (!started) trip.mode="trip"; // Older unsent trips can have a tab that is gone.
    const byId=id=>document.getElementById(id);
    workspace.classList.toggle("chat-full",fullChat);
    byId("chat-dock").hidden=fullChat;
    byId("chat-shrink").hidden=!fullChat;
    byId("chat-intro").hidden=started;
    // These two belong to the chat, so they show only when it fills the page.
    if (!fullChat && !byId("flow-panel").hidden) byId("flow-close").click();
    byId("flow-toggle").hidden=byId("edit-trip").hidden=!fullChat;
    if (fullChat) byId("home").removeAttribute("aria-current");
    else byId("home").setAttribute("aria-current","page");
    const bar=byId("composer-area"), bars=fullChat?workspace:byId("chat-slot");
    if (bar.parentElement!==bars) bars.append(bar);
    const talk=elements.conversation, talks=fullChat?elements["conversation-scroll"]:byId("chat-scroll");
    if (talk.parentElement!==talks) talks.append(talk);
    elements.prompt.placeholder=started?"Ask a follow-up or change your plans…":planModes.trip[0];
    const label=started?"Send":planModes.trip[1];
    elements.send.querySelector(".send-label").textContent=label;
    elements.send.setAttribute("aria-label",label);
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
function showPlaces(filter="All", scrollTop=0) {
    const body=workspacePage("Discover destinations");
    const modal=body.closest("dialog");
    modal.classList.add("field-guide");
    const guide=document.getElementById("field-guide").content.cloneNode(true);
    const header=guide.querySelector(".atlas-header");
    const footer=guide.querySelector("footer");
    const theme=document.getElementById("theme-toggle").cloneNode(true);
    theme.removeAttribute("id");
    theme.onclick=()=>document.getElementById("theme-toggle").click();
    header.querySelector(".atlas-chat").before(theme);
    header.querySelector("[data-chat-icon]").replaceWith(glyph("chat"));
    header.querySelector('[aria-current]').onclick=event=>{
        event.preventDefault();
        modal.scrollTop=0;
    };
    if (!accountId) footer.querySelector('[data-go="logout"]').remove();
    for (const control of guide.querySelectorAll("[data-go]")) {
        control.onclick=()=>{
            if (control.dataset.go!=="library-open") modal.close();
            document.getElementById(control.dataset.go).click();
        };
    }
    // Several collections can contain the same city. Return to the exact card.
    const returnTo=selector=>position=>{
        showPlaces(filter,position);
        body.querySelector(selector)?.focus({preventScroll:true});
    };
    const hero=guide.querySelector(".guide-photo");
    hero.onclick=()=>showPlace(places.find(p=>p.id==="jaipur"),returnTo(".guide-photo"));
    hero.querySelector("span").prepend(glyph("pin"));
    document.getElementById("plan-close").before(header);
    body.append(guide.querySelector(".guide-banner"));
    const filters=create("div","filter-row");
    for (const [key] of placeFilters) {
        const control=action(key,()=>{
            showPlaces(key,modal.scrollTop);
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
        const matchesHere=places.filter(matches);
        head.append(create("span","atlas-count",matchesHere.length+" destinations"));
        grid.append(...matchesHere.map(p=>{
            const id=heading.id+"-"+p.id;
            const card=destinationCard(p,returnTo("#"+id+" .open-place"));
            card.id=id;
            return card;
        }));
        section.append(head,grid);
        body.append(section);
    }
    body.append(footer);
    modal.scrollTop=scrollTop;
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
    const position=document.getElementById("plan-dialog").scrollTop;
    const body=workspacePage(placeLabel(place));
    if (back) {
        const previous=action("Back to collection",()=>back(position));
        body.append(previous);
        previous.focus({preventScroll:true});
    }
    const cover=create("div","place-cover"),photo=create("img");
    photo.src=place.photo; photo.alt="";
    cover.append(photo,favorite(place));
    body.append(cover,create("p","guide-caption",place.themes[0]+" · "+place.days+" days"),
        create("p","guide-intro",place.intro),create("h3","subheading","Ideas for your trip"));
    const list=create("ul","guide-list");
    for (const idea of place.ideas) list.append(create("li","",idea));
    const controls=create("div","guide-actions");
    const plan=action("Plan a trip to "+place.name,()=>{
        setFullChat(false);  // "Back to home" then shows the home page
        location.href="/plan#to="+encodeURIComponent(placeLabel(place));
    });
    plan.classList.add("primary");
    controls.append(plan);
    body.append(list,controls);
    refreshSaved();
}
function setupDiscovery() {
    const byId=id=>document.getElementById(id);
    for(const el of document.querySelectorAll("[data-symbol]")) el.prepend(glyph(el.dataset.symbol));
    const close=()=>{slideChat(false);byId("chat-bubble").focus();};
    byId("chat-bubble").onclick=()=>{
        if (chatOpen()) return close();
        slideChat(true);
        elements.prompt.focus();
    };
    byId("chat-close").onclick=close;
    byId("chat-expand").onclick=()=>resizeChat(true);
    byId("chat-shrink").onclick=()=>resizeChat(false);
    byId("chat-dock").addEventListener("keydown",event=>{ if (event.key==="Escape" && chatOpen()) close(); });
    byId("my-trips").onclick=()=>{ location.href="/trips"; };
    byId("home").onclick=()=>{
        setFullChat(false);
        openChat(false);
        setDrawer(false,false);
        render();
        elements["conversation-scroll"].scrollTop=0;
    };
    byId("browse").onclick=byId("all-places").onclick=()=>showPlaces();
    byId("hero-place").onclick=()=>showPlace(places.find(p=>p.id==="amalfi"));
    byId("previous-places").onclick=()=>drawGallery(-1);
    byId("next-places").onclick=()=>drawGallery(1);
    const search=byId("trip-search");
    search.oninput=renderTripList;
    byId("toggle-search").onclick=()=>{
        search.hidden=!search.hidden;
        byId("toggle-search").setAttribute("aria-expanded",String(!search.hidden));
        if (!search.hidden) search.focus();
        else {search.value="";renderTripList();}
    };
    drawGallery();
}
