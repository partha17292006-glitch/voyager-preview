// Browser-only test harness. Serve real HTML assets and deterministic stream responses.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");

const trip = {
    reply:"Here are the results.", retryable_sections:["hotel"],
    sections:[
        {section:"activity",status:"ok",options:[{id:"a",kind:"activity",title:"Example Park",
            currency:"USD",source_url:"https://example.com/park",details:[],
            media:{photos:[{thumbnail:"https://lh3.googleusercontent.com/park"}]}}],
            days:[{day:1,activity_ids:["a"]}]},
        {section:"flight",status:"ok",historical:true,options:[{
            id:"archived",kind:"flight",title:"Fixture Air",currency:"INR",price:4200,
            cabin:"business",quoted_at:"2026-12-19T10:00:00Z",numbers:["FX2"],stops:0,
            departure:"2027-01-09T07:00:00",arrival:"2027-01-09T09:00:00",details:[]}]},
        {section:"hotel",display_format:"table",status:"ok",options:[{id:"h",kind:"hotel",
            title:"Garden hotel",currency:"INR",price:3500,tax_inclusive:true,details:[],
            media:{website_url:"https://hotel.example.org", photos:[{thumbnail:"https://lh3.googleusercontent.com/hotel"}]}}]},
        {section:"activity",display_format:"comparison",status:"ok",options:["Gallery","Town hall"].map(title =>
            ({id:title,kind:"activity",title,currency:"INR",details:[],rating:4.5}))},
        {section:"hotel",status:"error",message:"Hotel lookup unavailable.",options:[]}
    ]
};

async function run() {
    const browser = await chromium.launch({channel:process.env.BROWSER_CHANNEL || "chrome"});
    try {
        const page = await browser.newPage();
        page.setDefaultTimeout(4000);
        const requests = [], errors = [];
        page.on("pageerror", e => errors.push(e.message));
        await page.route("**/*", async route => {
            const req = route.request();
            const url = new URL(req.url());
            if (url.host === "lh3.googleusercontent.com") return route.fulfill({path:path.resolve(__dirname,"../web/assets/places/agra.webp")});
            if (url.host !== "localhost") return route.abort();
            if (url.pathname === "/chat/stream") {
                const payload = req.postDataJSON();
                requests.push({payload, auth:req.headers().authorization});
                if (requests.length === 1) return route.abort("timedout");
                const response = requests.length === 2 ? trip :
                    requests.length === 5 ? {reply:"A saved stay.", retryable_sections:[],
                        completion:{engine:"chat", status:"complete"},
                        sections:[{...trip.sections[2],display_format:"cards",dataset_id:"view_demo"}]} :
                    {reply:"Stay recovered.", sections:[], retryable_sections:[]};
                const frames = [{type:"start"},
                    {type:"step",node:"model-1",title:"Supervisor",kind:"model",status:"done",data:{round:1,tokens:132}},
                    {type:"step",node:"plan",title:"Execution plan",kind:"plan",status:"done",data:{count:2,
                        tasks:[{step:"1",operation:"search_travel",after:[]},{step:"2",operation:"present_results",after:["1"]}]}},
                    {type:"step",node:"tool-1",title:"search_travel",kind:"tool",status:"running",
                        data:{arguments:{services:["flight","hotel"],refresh:false}}},
                    {type:"step",node:"tool-1-flight",parent:"tool-1",title:"Flights",kind:"agent",status:"running",data:{}},
                    {type:"step",node:"tool-1-hotel",parent:"tool-1",title:"Hotels",kind:"agent",status:"running",data:{}},
                    {type:"step",node:"tool-1-flight",parent:"tool-1",title:"Flights",kind:"agent",status:"done",data:{options:2}},
                    {type:"step",node:"tool-1-hotel",parent:"tool-1",title:"Hotels",kind:"agent",status:"failed",data:{retryable:true}},
                    {type:"step",node:"tool-1",title:"search_travel",kind:"tool",status:"done",data:{result:{status:"partial"}}},
                    {type:"step",node:"validate",title:"Check trip objective",kind:"validation",status:"done",
                        data:{outcome:"partial",unavailable:["hotel"],retry:false}},
                    {type:"result",response}];
                if (requests.length === 6) frames.splice(1,frames.length-2,
                    {type:"step",node:"travel",title:"travel_tool",kind:"tool",status:"done",data:{}},
                    {type:"step",node:"specialist",parent:"travel",title:"Hotel agent",kind:"specialist",
                        status:"running",data:{brief:"Find a stay in Jaipur"}},
                    {type:"step",node:"round",parent:"specialist",title:"Hotel agent round",kind:"model",status:"done",data:{}},
                    {type:"step",node:"attempt-1",parent:"round",title:"Model request",kind:"model_attempt",status:"failed",data:{}},
                    {type:"step",node:"attempt-2",parent:"round",title:"Model request",kind:"model_attempt",status:"done",data:{}},
                    {type:"step",node:"specialist",parent:"travel",title:"Hotel agent",kind:"specialist",status:"done",data:{options:2}});
                return route.fulfill({contentType:"application/x-ndjson",body:frames.map((frame,i) =>
                    JSON.stringify({...frame,seq:i+1,elapsed_ms:i,turn_id:payload.turn_id})+"\n").join("")});
            }
            if (["/travel","/plan"].includes(url.pathname)) return route.fulfill({contentType:"text/html",body:"<!doctype html><title>Route planner</title><link rel=\"stylesheet\" href=\"/assets/voyager.css\">"});
            const root = path.resolve(__dirname,"../web");
            const file = path.resolve(root,url.pathname === "/" ? "index.html" : url.pathname.slice(1));
            if (!file.startsWith(root+path.sep) || !fs.existsSync(file)) return route.abort();
            return route.fulfill({path:file});
        });
        await page.emulateMedia({reducedMotion:"no-preference"});
        await page.goto("http://localhost/");
        await page.evaluate(()=>document.fonts.ready);
        assert.equal(await page.locator(".pen-line path").evaluate(el=>getComputedStyle(el).animationName),"write-line");
        await page.click("#next-places");
        assert.equal(await page.locator("#destinations strong").first().innerText(),"Goa");
        await page.click("#previous-places");
        await page.waitForSelector("#destinations .leaving",{state:"detached"});
        assert.equal(await page.locator("#destinations .destination").count(),4);
        await page.click("#browse");
        assert.equal(await page.locator("#plan-dialog").evaluate(d =>
            d.clientHeight === innerHeight && d.offsetWidth === innerWidth), true);
        assert.equal(await page.locator(".field-guide .atlas-nav [aria-current]").innerText(), "Discover");
        assert.equal(await page.locator(".place-section .atlas-count").first().innerText(), "9 destinations");
        const themeBefore = await page.getAttribute("html","data-theme");
        await page.click(".field-guide .theme-toggle");
        assert.notEqual(await page.getAttribute("html","data-theme"), themeBefore);
        await page.click(".field-guide .theme-toggle");
        assert.equal(await page.getAttribute("html","data-theme"), themeBefore);
        const discover = await page.evaluate(async () => {
            const broken = [];
            for (const place of places) {
                const image = new Image();
                image.src = place.photo;
                await image.decode().catch(() => broken.push(place.id));
                if (!broken.includes(place.id) && image.naturalWidth < 800) broken.push(place.id + " is small");
            }
            const shown = new Set([...document.querySelectorAll("#plan-body .destination strong")].map(el => el.textContent));
            return {broken, count:places.length, ids:new Set(places.map(p => p.id)).size,
                incomplete:places.filter(p => p.ideas.length !== 3 || !p.intro || !p.days || !p.themes.length).map(p => p.id),
                missing:places.filter(p => !shown.has(p.name)).map(p => p.id),
                sections:[...document.querySelectorAll(".place-section h3")].map(el => el.textContent),
                empty:placeFilters.slice(1).filter(f => !places.some(f[3])).map(f => f[0]),
                split:places.filter(p => placeFilters.slice(-2).filter(f => f[3](p)).length !== 1).map(p => p.id)};
        });
        assert.deepEqual(discover,{broken:[],count:24,ids:24,incomplete:[],missing:[],empty:[],split:[],
            sections:["Weekend getaways","Culture & heritage","Mountains & nature","Beaches & islands","City breaks","Adventure"]});
        for (const [width,height] of [[320,600],[375,700],[768,900],[1366,680],[1920,950]]) {
            await page.setViewportSize({width,height});
            const spill = await page.evaluate(() => {
                const modal = document.getElementById("plan-dialog"), edge = modal.getBoundingClientRect();
                return {scroll:modal.scrollWidth > modal.clientWidth, cards:[...modal.querySelectorAll(".filter-row button,.destination,.place-label")]
                    .filter(el => el.getBoundingClientRect().right > edge.right+1).length,
                    labels:[...modal.querySelectorAll(".place-label")].filter(el => el.scrollWidth > el.clientWidth+1
                        || el.getBoundingClientRect().top < el.parentElement.getBoundingClientRect().top).map(el => el.textContent)};
            });
            assert.deepEqual(spill,{scroll:false,cards:0,labels:[]},"Discover at "+width+"px");
        }
        await page.setViewportSize({width:1280,height:720});
        const repeated = page.locator("#places-culture-jaipur .open-place");
        await repeated.evaluate(button => button.scrollIntoView({block:"center"}));
        const position = await page.locator("#plan-dialog").evaluate(d => d.scrollTop);
        assert(position > 0);
        await repeated.click();
        await page.getByRole("button",{name:"Back to collection"}).click();
        assert(await repeated.evaluate(button => button === document.activeElement));
        assert(Math.abs(await page.locator("#plan-dialog").evaluate(d => d.scrollTop) - position) < 2);
        await page.getByRole("button",{name:"India",exact:true}).click();
        assert.equal(await page.locator(".compact .destination").count(),11);
        assert.equal(await page.evaluate(() => document.activeElement.textContent),"India");
        await page.locator(".compact .open-place").filter({hasText:"Rishikesh"}).click();
        await page.getByRole("button",{name:"Back to collection"}).click();
        assert.equal(await page.locator('.filter-row [aria-pressed="true"]').innerText(),"India");
        await page.getByRole("button",{name:"Culture",exact:true}).click();
        assert.deepEqual(await page.locator(".compact strong").allTextContents(),
            ["Kyoto","Jaipur","Varanasi","Istanbul","Udaipur","Bangkok","Puri","Agra","Venice"]);
        await page.locator(".compact .open-place").first().click();
        // A place opens the trip form with that place, not the chat.
        await page.getByRole("button",{name:"Plan a trip to Kyoto"}).click();
        await page.waitForURL("http://localhost/plan#to="+encodeURIComponent("Kyoto, Japan"));
        await page.goBack();
        await page.locator("#chat-bubble").waitFor();
        assert.equal(await page.locator("#flow-toggle").isVisible() || await page.locator("#edit-trip").isVisible(),false,"chat tools only in full chat");
        await page.click("#new-trip");
        await page.fill("#prompt","Kyoto for the Gion lanes");
        await page.evaluate(()=>{activeTrip().title="Kyoto, Japan";saveSession();render();});
        await page.click("#new-trip");
        await page.click("#toggle-search");
        await page.fill("#trip-search","kYOto");
        await page.click(".trip-link");
        assert.match(await page.inputValue("#prompt"),/Gion|Arashiyama/);
        await page.click("#toggle-search");
        assert.equal(requests.length,0);
        // The home page offers the two planners as links, and the chat in a round button at the bottom right.
        await page.addInitScript(()=>addEventListener("pagereveal",event=>{window.glided=Boolean(event.viewTransition);}));
        const ways = page.locator(".plan-ways a");
        assert.deepEqual(await ways.evaluateAll(els=>els.map(el=>[el.textContent,el.getAttribute("href")])),
            [["Plan my trip","/plan"],["Route planner","/travel"],["Hotels","/hotels"],["Itinerary","/itinerary"]]);
        await page.click("#chat-close");
        for (const open of [()=>ways.nth(1).click(), ()=>ways.nth(1).press("Enter")]) {
            await open();
            await page.waitForURL("http://localhost/travel");
            await page.waitForFunction(()=>window.glided!==undefined);  // set at the first paint, after load
            assert.equal(await page.evaluate(()=>window.glided),true,"the page change is animated");
            await page.goBack();
            await page.locator("#chat-bubble").waitFor();
        }
        // An unsent trip saved with a tab that is gone comes back as a full trip.
        await page.evaluate(()=>{activeTrip().mode="hotel";saveSession();});
        await page.reload();
        assert.equal(await page.evaluate(()=>activeTrip().mode),"trip");
        assert.equal(await page.locator("#prompt").isVisible(),false);
        await page.hover("#chat-bubble");
        await page.locator("#chat-hint").waitFor({state:"visible"});
        assert.match(await page.innerText("#chat-hint"),/chatting/);
        for (const width of [320,390,1280]) {
            await page.setViewportSize({width,height:700});
            await page.click("#chat-bubble");
            await page.waitForFunction(()=>!document.getElementById("chat-panel").getAnimations().length);
            const seen = await page.evaluate(()=>{
                const box=id=>document.getElementById(id).getBoundingClientRect(), panel=box("chat-panel"), bubble=box("chat-bubble");
                return {page:document.documentElement.scrollWidth>innerWidth, inside:panel.left>=0 && panel.top>=0 && bubble.right<=innerWidth && bubble.bottom<=innerHeight,
                    round:bubble.width===bubble.height, corner:innerWidth-bubble.right<=24 && innerHeight-bubble.bottom<=24, clear:panel.bottom<=bubble.top,
                    focus:document.activeElement.id};
            });
            assert.deepEqual(seen,{page:false,inside:true,round:true,corner:true,clear:true,focus:"prompt"},"Chat at "+width+"px");
            await page.keyboard.press("Escape");
            await page.locator("#chat-panel").waitFor({state:"hidden"});
        }
        await page.click("#chat-bubble");
        await page.fill("#prompt","Find flights and hotels");
        await page.click("#send");
        // The first message stays in the window. Only the expand button makes the chat fill the page.
        await page.locator("#chat-scroll .message.user").waitFor();
        const size = await page.locator("#chat-panel").boundingBox();
        assert(size.width>=400 && size.width<=480 && size.height>=450 && size.height<=640,JSON.stringify(size));
        assert(await page.locator("#welcome").isVisible());
        await page.click("#chat-expand");
        assert.equal(await page.evaluate(()=>workspace.classList.contains("chat-moving")),true,"expanding is animated");
        await page.waitForFunction(()=>!workspace.classList.contains("chat-moving"));
        assert.equal(await page.locator("#welcome").isVisible(),false);
        assert.equal(await page.locator("#chat-dock").isVisible(),false);
        await page.locator("#conversation-scroll .message.user").waitFor();
        await page.click("#chat-shrink");
        await page.locator("#chat-scroll .message.user").waitFor();
        await page.waitForFunction(()=>!workspace.classList.contains("chat-moving"));
        await page.click("#chat-expand");
        await page.waitForFunction(()=>!workspace.classList.contains("chat-moving"));
        await page.click("#flow-toggle");
        await page.click("#home");
        assert.equal(await page.locator("#welcome").isVisible(),true);
        assert.equal(await page.locator("#flow-panel").isVisible(),false,"Home closes the workflow");
        assert.equal(await page.getAttribute("#home","aria-current"),"page");
        await page.click("#chat-bubble");
        await page.locator("#chat-scroll .message.user").waitFor();
        await page.click("#chat-expand");
        const retry = page.getByRole("button",{name:"Retry request"});
        await retry.waitFor();
        await page.reload();
        await retry.click();
        await page.locator(".assistant-copy").waitFor();
        assert(requests[0].auth);
        assert.equal(requests[0].payload.prompt,"Find flights and hotels");
        assert.deepEqual(requests[0], requests[1]);
        assert.equal(await page.locator(".message.user").count(),1);
        assert.equal(await page.locator(".message.assistant").count(),1);
        assert.equal(await page.locator(".day-plan a").getAttribute("href"),"https://example.com/park");
        assert.match(await page.locator(".day-plan").innerText(),/Example Park/);
        const archived = page.locator(".option-card").filter({hasText:"Fixture Air"});
        assert.match(await archived.innerText(), /business/);
        assert.match(await archived.innerText(), /Saved quote/);
        assert.match(await archived.innerText(), /FX2/);
        assert.equal(await archived.locator("button").count(), 0);
        assert.equal(await page.locator(".result-table").count(), 2);
        assert.equal(await page.locator(".day-plan .place-photo").count(), 1);
        assert.equal(await page.locator(".result-table .place-photo").count(), 1);
        assert.equal(await page.locator(".result-table .place-links a").getAttribute("href"), "https://hotel.example.org/");
        assert.match(await page.locator(".result-table").first().innerText(), /Garden hotel/);
        assert.equal(await page.locator(".result-table").last().locator("tr").first().locator("th").count(), 3);
        await page.click("#flow-toggle");
        assert.deepEqual(await page.locator(".flow-agents button strong").allTextContents(), ["Flights", "Hotels"]);
        assert.match(await page.locator("#flow-time").innerText(),/132 tokens/);
        assert.equal(await page.locator("#flow-status").innerText(), "Partial results");
        assert.match(await page.locator("#flow-body").innerText(), /Check trip objective/);
        assert.match(await page.locator('[data-key="validate"]').innerText(), /Partial results/);
        await page.click('[data-key="plan"]');
        assert.match(await page.locator("#flow-body").innerText(), /After step 1/);
        await page.click('[data-view="graph"]');
        await page.click('[data-key="tool-1"]');
        assert.match(await page.locator("#flow-body").innerText(),/flight, hotel/);
        await page.click("#flow-close");
        await page.getByRole("button",{name:"Retry hotel search"}).click();
        await page.getByText("Stay recovered.").waitFor();
        assert.deepEqual(requests[2].payload.retry_sections,["hotel"]);
        assert.equal(requests[2].payload.thread_id,requests[1].payload.thread_id);
        assert.notEqual(requests[2].payload.turn_id,requests[1].payload.turn_id);
        await page.click("#edit-trip");
        const form = page.locator("#trip-form");
        await form.locator('[name="scope"]').selectOption("flight,hotel,activity");
        const notes = {flight_preferences:"Early, unless it costs more", hotel_preferences:"Quiet, near the centre",
            activity_preferences:"I like historic palaces, but skip museums."};
        for (const [name, value] of Object.entries({...notes, hotel_requirements:"Pool, parking", origin:"Delhi",
                destination:"Jaipur", departure_date:"2030-04-12", return_date:"2030-04-15"})) {
            await form.locator('[name="'+name+'"]').fill(value);
        }
        await form.locator("#save-profile").click();
        await form.locator('[type="submit"]').click();
        await page.waitForFunction(() => !document.querySelector("#trip-form").closest("dialog").open);
        assert.deepEqual(requests[3].payload.search.changes.hotel_requirements, ["Pool", "parking"]);
        for (const [name, value] of Object.entries(notes)) assert.equal(requests[3].payload.search.changes[name], value);
        await page.fill("#prompt","Show my saved stay");
        await page.click("#send");
        await page.getByRole("button",{name:"Use this stay"}).click();
        await page.waitForFunction(() => document.querySelectorAll(".assistant-copy").length >= 5);
        assert.match(requests[5].payload.prompt, /option 1 in view_demo/);
        assert.equal(requests[5].payload.select_hotel_id, undefined);
        await page.click("#flow-toggle");
        assert.deepEqual(await page.locator(".flow-agents button strong").allTextContents(), ["Hotel agent"]);
        assert.deepEqual(await page.locator("#flow-stats strong").allTextContents(), ["1","2","0","0","1"]);
        await page.click('[data-key="specialist"]');
        assert.match(await page.locator("#flow-body").innerText(), /Find a stay in Jaipur/);
        assert.match(await page.locator("#flow-body").innerText(), /Hotel agent round/);
        await page.click("#flow-close");
        await page.evaluate(() => {
            const sections = [25, 26, 27].map((day,i) => ({
                section:"flight", status:"ok", chat:true, dataset_id:"view_" + i, display_format:"table",
                options:[18000, [13123,14310,17087][i]].map(price => ({title:"Fixture Air",kind:"flight",
                    numbers:["FX"],price,currency:"INR",details:[],stops:0,
                    departure:"2026-12-"+day+"T07:00:00",arrival:"2026-12-"+day+"T09:00:00"}))
            }));
            const message = {role:"assistant", sections, content:[
                "## Your flights", "", "| Date | Fare |", "|---|---|", "| **25 Dec** | 13,123 |", "",
                "1. Choose a date", "2. Compare flights", "", "[Source](https://example.com)",
                "[Unsafe](javascript:alert(1)) <img src=x onerror=alert(1)>"
            ].join("\n")};
            document.getElementById("messages").replaceChildren(renderMessage(message, activeTrip(), new Set()));
        });
        const copy = page.locator(".assistant-copy");
        assert.equal(await copy.locator("h2").innerText(),"Your flights");
        assert.equal(await copy.locator("table tbody strong").innerText(),"25 Dec");
        assert.equal(await copy.locator("ol li").count(),2);
        assert.equal(await copy.locator("a").count(),1);
        assert.equal(await copy.locator("img,script").count(),0);
        assert.equal(await page.locator(".flight-disclosure").count(),3);
        assert.equal(await page.locator(".flight-disclosure[open]").count(),0);
        const lastDate = page.locator(".flight-disclosure").last();
        assert.match(await lastDate.locator(":scope > summary").innerText(), /17,087/);
        await lastDate.locator(":scope > summary").click();
        assert.ok(await lastDate.locator(".result-table").isVisible());
        await page.setViewportSize({width: 375, height: 800});
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
        const fits = await page.evaluate(()=>{
            const sample=replyBody(["| Flight | Departure | Arrival | Fare |","|---|---|---|---|",
                "| Air India | 08:00 | 10:10 | ₹8,430 |"].join("\n"));
            document.querySelector(".assistant-body").append(sample);
            const table=sample.querySelector(".reply-table-wrap");
            return table.scrollWidth<=table.clientWidth;
        });
        assert.ok(fits,"A compact fare comparison should fit at 375px");
        await page.emulateMedia({reducedMotion:"reduce"});
        await page.click("#menu-button");
        await page.click("#new-trip");
        await page.click("#chat-close");
        await page.click("#next-places");
        await page.click("#previous-places");
        assert.equal(await page.locator("#welcome").evaluate(el=>el.getAnimations({subtree:true}).length),0);
        assert.equal(await page.locator(".pen-line path").evaluate(el=>getComputedStyle(el).animationName),"none");
        await page.click("#chat-bubble");
        await page.fill("#prompt","Plan a 4-day trip to Kyoto");
        assert.equal(requests.length,6);
        await page.click("#send");
        await page.waitForSelector(".assistant-copy");
        assert.match(requests[6].payload.prompt,/^Plan a 4-day trip to Kyoto/);
        await page.fill("#prompt","What about Friday?");
        await page.click("#send");
        await page.waitForFunction(()=>document.querySelectorAll(".assistant-copy").length===2);
        assert.equal(requests[7].payload.prompt,"What about Friday?");
        assert.equal(await page.locator(".message.arriving").count(),1);
        assert.ok(await page.locator(".message:last-child").evaluate(el=>el.classList.contains("arriving")));
        assert.equal(await page.locator(".message.arriving").evaluate(el=>el.getAnimations().length),0);
        // A long title once stretched the chat over the workflow panel and widened phone pages.
        await page.evaluate(() => {
            const trip = activeTrip();
            trip.title = "plan a complete trip from bhubaneshwar to delhi next week with the cheapest flights and best hotels";
            trip.plan = {scope:["flight","hotel"],brief:{destination:"Delhi",adults:1},services:{},missing:["When?"]};
            trip.messages = Array.from({length:8}, () => [{role:"user",content:trip.title},
                {role:"assistant",content:"Sure.\n\nWhich dates suit you?",sections:[]}]).flat();
            const trace = workflowView.begin(trip,{turn_id:"layout",prompt:"x"});
            trace.events = [{seq:1,elapsed_ms:1,node:"t",kind:"tool",title:"travel_tool",status:"done",data:{}},
                {seq:2,elapsed_ms:2,node:"s",parent:"t",kind:"specialist",title:"Hotel agent",status:"done",data:{}}];
            workflowView.finish(trace);
            render("end");
        });
        for (const [width, height] of [[1920,950],[1583,770],[1440,800],[1366,680],[1100,700],[1099,700],[801,700],[768,900],[375,700],[320,600]]) {
            await page.setViewportSize({width,height});
            for (const open of [false,true]) {
                if (open) { await page.evaluate(()=>{setFullChat(true);render("end");}); await page.click("#flow-toggle"); }
                const spill = await page.evaluate(() => {
                    const box = el => el.getBoundingClientRect();
                    const chat = document.querySelector(".workspace"), panel = document.getElementById("flow-panel");
                    const wide = [...chat.children, ...chat.querySelectorAll(".topbar-inner > *,#conversation,#trip-plan,.message,.composer")]
                        .filter(el => el.getClientRects().length && (box(el).right > box(chat).right+1 || box(el).left < box(chat).left-1))
                        .map(el => el.id || el.className);
                    const covered = !panel.hidden && !panel.classList.contains("flow-overlay") && box(chat).right > box(panel).left+1;
                    const root = document.documentElement;
                    return {wide, covered, x:root.scrollWidth > innerWidth, y:root.scrollHeight > innerHeight};
                });
                assert.deepEqual(spill,{wide:[],covered:false,x:false,y:false},width+"px, workflow "+(open?"open":"closed"));
                if (open) {
                    const node = await page.locator(".flow-node.compact").evaluate(el => [getComputedStyle(el).marginBottom,
                        parseFloat(getComputedStyle(el.querySelector("strong")).fontSize) <= 13]);
                    assert.deepEqual(node,["0px",true],"Gallery styles must not reach workflow cards");
                    await page.click("#flow-close");
                    await page.evaluate(()=>{setFullChat(false);openChat(true);render("end");});
                }
            }
        }
        await page.setViewportSize({width:1583,height:770});
        await page.click("#chat-expand");
        const planOpen = value => page.waitForFunction(v => document.getElementById("trip-plan").open === v,value);
        await page.setViewportSize({width:1583,height:770});
        await page.evaluate(() => { document.getElementById("trip-plan").open = true; });
        await page.click("#flow-toggle");
        await planOpen(false);
        await page.click("#trip-plan summary");
        await planOpen(true);
        await page.click("#trip-plan summary");
        await page.click("#flow-close");
        await page.evaluate(() => { document.getElementById("trip-plan").open = true; });
        await page.click("#flow-toggle");
        await planOpen(false);
        await page.click("#flow-close");
        await planOpen(true);
        // Dark mode follows the system until the traveler chooses, and text stays readable in both themes.
        await page.setViewportSize({width:1280,height:800});
        const contrast = () => page.evaluate(() => {
            const rgb = s => s.match(/[\d.]+/g).slice(0,3).map(Number);
            const lum = c => c.map(v => { v /= 255; return v <= 0.03928 ? v/12.92 : ((v+0.055)/1.055)**2.4; })
                .reduce((sum, v, i) => sum + v*[0.2126,0.7152,0.0722][i], 0);
            const ratio = (a, b) => { const [x, y] = [lum(rgb(a)), lum(rgb(b))].sort((p, q) => q-p); return (x+0.05)/(y+0.05); };
            const behind = el => {
                for (; el; el = el.parentElement) {
                    const c = getComputedStyle(el).backgroundColor;
                    if (c !== "transparent" && !/,\s*0\)$/.test(c)) return c;
                }
                return getComputedStyle(document.documentElement).backgroundColor;
            };
            return Object.fromEntries([["title","#workspace-title"],["chat",".trip-link"],["note",".sidebar-note"],
                                       ["new trip","#new-trip"],["link","#browse"]].map(([name, sel]) => {
                const el = document.querySelector(sel);
                return [name, Math.round(ratio(getComputedStyle(el).color, behind(el))*10)/10];
            }));
        });
        await page.emulateMedia({colorScheme:"dark"});
        await page.evaluate(() => localStorage.removeItem("voyager-theme"));
        await page.reload();
        assert.equal(await page.getAttribute("html","data-theme"),"dark");
        const darkContrast = await contrast();
        await page.click("#theme-toggle");
        await page.reload();
        assert.equal(await page.getAttribute("html","data-theme"),"light");
        assert.equal(await page.getAttribute("#theme-toggle","aria-pressed"),"false");
        const lightContrast = await contrast();
        for (const [name, value] of Object.entries(darkContrast)) {
            assert(value >= 4.5 && lightContrast[name] >= 4.5, `${name}: dark ${value}, light ${lightContrast[name]}`);
        }
        await page.click("#theme-toggle");  // Back to the system theme, so the saved choice is cleared.
        assert.equal(await page.evaluate(() => localStorage.getItem("voyager-theme")),null);
        await page.emulateMedia({colorScheme:"light"});
        await page.waitForFunction(() => document.documentElement.dataset.theme === "light");  // follows the system again

        // The sidebar slides away and back, remembers that, and resizes from its edge.
        const railWidth = () => page.locator("#sidebar").evaluate(el => Math.round(el.getBoundingClientRect().width));
        const firstColumn = () => page.locator(".app").evaluate(el => getComputedStyle(el).gridTemplateColumns.split(" ")[0]);
        const sidebarShown = shown => page.waitForFunction(v => (getComputedStyle(document.getElementById("sidebar")).visibility === "visible") === v, shown);
        await page.click("#rail-toggle");
        await sidebarShown(false);
        assert.equal(await firstColumn(),"0px");
        assert.equal(await page.getAttribute("#rail-toggle","aria-expanded"),"false");
        await page.reload();
        assert.equal(await firstColumn(),"0px");
        await page.keyboard.press("Control+b");
        await sidebarShown(true);
        const edge = page.locator(".rail-resizer");
        await edge.focus();
        await page.keyboard.press("End");
        assert.equal(await railWidth(),400);
        await page.keyboard.press("ArrowLeft");
        assert.equal(await page.getAttribute(".rail-resizer","aria-valuenow"),"384");
        const grip = await edge.boundingBox();
        await page.mouse.move(grip.x+5, grip.y+200);
        await page.mouse.down();
        await page.mouse.move(grip.x-300, grip.y+200, {steps:4});
        await page.mouse.up();
        assert.equal(await railWidth(),200);
        const themeButton = page.locator("#theme-toggle");
        const hitbox = await themeButton.boundingBox();
        const sidebar = await page.locator("#sidebar").boundingBox();
        assert.ok(hitbox.x + hitbox.width <= sidebar.x + sidebar.width - 8, "theme switch clears the resize handle");
        await themeButton.click();
        await themeButton.click();
        await page.reload();
        assert.equal(await railWidth(),200);
        await page.locator(".rail-resizer").dblclick();
        assert.equal(await railWidth(),Math.round(Math.min(275,Math.max(225,1280*0.185))));
        assert.equal(await page.evaluate(() => localStorage.getItem("voyager-rail-width")),null);
        // Local chats are deleted from browser storage, with no request to the server.
        await page.setViewportSize({width:1280,height:800});
        const sent=requests.length, before=await page.locator(".trip-row").count();
        const open=page.locator(".trip-row").filter({has:page.locator('[aria-current="true"]')});
        const title=await open.innerText();
        page.once("dialog",dialog=>dialog.accept());
        await open.hover();
        await open.locator(".trip-delete").click();
        await page.waitForFunction(n=>document.querySelectorAll(".trip-row").length===n-1,before);
        assert.equal(await page.locator(".message").count(),0);
        assert(!(await page.evaluate(()=>JSON.stringify(sessionStorage))).includes(title));
        assert.equal(requests.length,sent);
        assert.deepEqual(errors,[]);
        console.log("HTML checks passed: reload, same-turn retry, source links, parallel search branches, tool inspector, tables, comparisons, mobile width, panel overlap at ten sizes, Discover sections and photos, hotel-only retry, free-text preferences, local delete, dark mode and the sidebar.");
    } finally {
        await browser.close();
    }
}
run().catch(error=>{console.error(error);process.exitCode=1;});
