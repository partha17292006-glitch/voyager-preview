"use strict";
const screens = new Map([
    ["home","Home"], ["discover","Discover"], ["trips","My trips"],
    ["plan","Plan my trip"], ["workspace","Chat & itinerary"], ["login","Log in"]
]);
const versions = {current:"A · Current",figma:"B · Figma"};
const select = s => document.querySelector(s);
const review = select(".versions");
const summary = select("dialog");
const storage = "voyager-review-picks-v1";
const picks = {};
let active = "home", phone = false, theme = "light", timer;
try {
    const saved=JSON.parse(localStorage.getItem(storage));
    for (const id of screens.keys()) if (Object.hasOwn(versions,saved?.[id])) picks[id]=saved[id];
} catch { /* Private browsing may disable storage. */ }

function message(words) {
    const status = select("output");
    status.textContent=words;
    status.hidden=false;
    clearTimeout(timer);
    timer=setTimeout(()=>status.hidden=true,2900);
}

function resize() {
    for (const pane of review.children) {
        const box=pane.querySelector(".window");
        const width=box.clientWidth;
        if (!width) continue;
        const frame=box.querySelector("iframe");
        const canvas=phone?390:1440;
        const ratio=width/canvas;
        const height=phone?844:pane.classList.contains("large") ? Math.max(700,Math.round((innerHeight-235)/ratio)):960;
        frame.style.width=canvas+"px";
        frame.style.height=height+"px";
        frame.style.transform="scale("+ratio+")";
        box.style.height=Math.round(height*ratio)+"px";
    }
}

function mark() {
    select("#count").textContent=Object.keys(picks).length+" / "+screens.size;
    for (const tab of select("nav").children) {
        const id=tab.dataset.screen;
        tab.setAttribute("aria-current",String(id===active));
        tab.textContent=screens.get(id);
        if (picks[id]) {
            const picked=document.createElement("small");
            picked.textContent=versions[picks[id]][0];
            tab.append(picked);
        }
    }
    for (const article of review.children) {
        const id=article.dataset.version;
        const chosen=picks[active]===id;
        const button=article.querySelector(".choose");
        button.setAttribute("aria-pressed",String(chosen));
        button.textContent=chosen?"✓ Picked":"Pick "+versions[id][0];
    }
}

function choose(id) {
    if (picks[active]===id) delete picks[active];
    else picks[active]=id;
    try { localStorage.setItem(storage,JSON.stringify(picks)); }
    catch { message("Your choices will last until this page is closed."); }
    mark();
}

function view(id) {
    if (!screens.has(id)) return;
    active=id;
    history.replaceState(null,"","#"+id);
    for (const pane of review.children) {
        const frame=pane.querySelector("iframe");
        frame.title=screens.get(active)+" · "+versions[pane.dataset.version];
        const trip=active==="workspace"?"#trip=00000000-0000-4000-8000-000000000015":"";
        frame.src="/view/"+pane.dataset.version+"/"+active+"?theme="+theme+trip;
    }
    mark();
    select("nav [aria-current=true]").scrollIntoView({block:"nearest",inline:"nearest"});
    resize();
}

function device(isPhone) {
    phone=isPhone;
    document.body.classList.toggle("phone",phone);
    select("#desktop").setAttribute("aria-pressed",String(!phone));
    select("#phone").setAttribute("aria-pressed",String(phone));
    for (const pane of review.children) {
        pane.classList.remove("large");
        pane.querySelector(".expand span").textContent="Expand";
        pane.querySelector(".expand").setAttribute("aria-label","Expand");
    }
    resize();
}
function changeTheme(mode) {
    theme=mode;
    select("#theme").setAttribute("aria-pressed",String(theme==="dark"));
    for (const frame of document.querySelectorAll("iframe"))
        frame.contentWindow.postMessage({theme},location.origin);
}

for (const id of screens.keys()) {
    const tab=document.createElement("button");
    tab.dataset.screen=id;
    tab.onclick=()=>view(id);
    select("nav").append(tab);
}
for (const [id, name] of Object.entries(versions)) {
    const pane=select("template").content.firstElementChild.cloneNode(true);
    pane.dataset.version=id;
    pane.querySelector(".letter").textContent=name[0];
    pane.querySelector("h2").textContent=id==="current"?"Current design":"Figma design";
    pane.querySelector(".choose").onclick=()=>choose(id);
    const toggle=pane.querySelector(".expand");
    toggle.onclick=()=>{
        const big=pane.classList.toggle("large");
        toggle.querySelector("span").textContent=big?"Side by side":"Expand";
        toggle.setAttribute("aria-label",toggle.querySelector("span").textContent);
        resize();
    };
    pane.querySelector("iframe").onload=()=>changeTheme(theme);
    review.append(pane);
}
select("#next").onclick=()=>{
    const ids=[...screens.keys()];
    view(ids[(ids.indexOf(active)+1)%ids.length]);
    window.scrollTo(0,0);
};
select("#theme").onclick=()=>changeTheme(theme==="light"?"dark":"light");
select("#phone").onclick=()=>device(true);
select("#desktop").onclick=()=>device(false);
select("#summary").onclick=()=>{
    select("#list").replaceChildren();
    for (const [id,name] of screens) {
        const row=document.createElement("button");
        const value=document.createElement("span");
        value.textContent=versions[picks[id]]||"Undecided";
        row.append(name,value);
        row.onclick=()=>{summary.close();view(id);};
        select("#list").append(row);
    }
    select("textarea").hidden=true;
    select("#copy").textContent="Copy picks";
    summary.showModal();
};
select("#close").onclick=()=>summary.close();
select("#copy").onclick=async()=>{
    const text="My Voyager design picks\n"+Array.from(screens,([id,label])=>label+" — "+(versions[picks[id]]||"Undecided")).join("\n");
    try {
        await navigator.clipboard.writeText(text);
        select("#copy").textContent="Copied";
    } catch {
        const box=select("textarea");
        box.hidden=false;
        box.value=text;
        box.select();
    }
};
window.addEventListener("message", event=>{
    if (event.origin!==location.origin || !Array.from(document.querySelectorAll("iframe")).some(f=>f.contentWindow===event.source)) return;
    const {screen,info,theme:mode}=event.data||{};
    if (screens.has(screen)) view(screen);
    else if (typeof info==="string") message(info);
    else if (["dark","light"].includes(mode)) changeTheme(mode);
});
window.addEventListener("resize",()=>{
    if (window.innerWidth<760 && select("article.large")) device(true);
    else resize();
});
device(window.innerWidth<760);
const start=location.hash.slice(1);
view(screens.has(start)?start:"home");
