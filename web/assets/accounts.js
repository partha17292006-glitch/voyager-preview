"use strict";
const accountId = document.documentElement.dataset.account;
let accountLibrary = {versions:[]}, libraryRevision = -1, olderTrips = null;
const accountEvents = accountId && window.BroadcastChannel ? new BroadcastChannel("voyager-accounts") : null;
if (accountEvents) accountEvents.onmessage = () => location.reload();
if (accountId) window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });

async function voyagerFetch(path, options={}) {
    const headers = {"Content-Type":"application/json"};
    if (accountId) {
        headers["X-Voyager"] = "1";
        headers["X-Voyager-Account"] = accountId;
    } else headers.Authorization = "Bearer " + session.token;
    const response = await fetch(path, {...options, headers});
    if (accountId && [401,403].includes(response.status)) location.reload();
    return response;
}

async function accountApi(path, method="GET", body) {
    const response = await voyagerFetch("/account" + path, {method,body:JSON.stringify(body)});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Unable to reach your account. Please retry.");
    return data;
}

// History stores the exact prompt. Hide the parts the interface added for the planner.
function travelerLabel(text) {
    for (const mode of ["flight","hotel","activity"]) {
        const prefix = planModes[mode][1] + "\n";
        if (text.startsWith(prefix)) text = text.slice(prefix.length);
    }
    return text.replace(/ My choice is (?:option \d+ in \S+|r\d+\.\d+)\.$/, "");
}

async function openRemote(trip, earlier=false) {
    if (trip.loading) return;
    trip.loading = true;
    try {
        const page = await accountApi("/trips/"+trip.id+(earlier ? "?before="+trip.before : ""));
        const messages = [];
        for (const {label,data} of page.turns) {
            messages.push({role:"user",content:travelerLabel(label)}, assistantMessage(earlier ? null : trip,data));
        }
        trip.before=page.before;
        trip.messages.unshift(...messages);
        trip.remote=false;
        if (!earlier) activate(trip);
        else render("keep");
    } catch (error) { elements["storage-note"].textContent=error.message; }
    finally { trip.loading=false; }
}

async function showAccount(profile) {
    const body=workspacePage(profile.owner?"Manage users":"Your account");
    const note=create("p","day-note","Signed in as "+profile.username);
    body.append(note);
    if (!profile.owner) return;
    try {
        const {members,usage}=await accountApi("/members");
        if (!body.contains(note)) return;
        const stats=create("div","usage-grid");
        for (const [key,label] of [["turn","Messages"],["model","Model calls"],["tokens","Reported tokens"],["SerpApi","Travel searches"]]) {
            const cell=create("div");
            cell.append(create("strong","",(usage[key]||0).toLocaleString()),create("span","",label));
            stats.append(cell);
        }
        body.append(create("h3","","Usage · last 24 hours"),stats);
        body.append(create("h3","","Members"));
        if (!members.length) body.append(create("p","day-note","No one else has signed up yet."));
        for (const member of members) {
            const row=create("div","member-line");
            row.append(create("span","",member.name),action(member.enabled?"Disable":"Enable",async () => {
                try {
                    await accountApi("/members/"+member.id+(member.enabled?"/disable":"/enable"),"POST");
                    await showAccount(profile);
                } catch(error) { note.textContent=error.message; }
            }));
            body.append(row);
        }
    } catch(error) { note.textContent=error.message; }
}

function appendTrips(profile) {
    olderTrips=profile.before;
    for (const item of profile.trips) {
        if (!session.trips.some(t => t.id===item.id)) session.trips.push({...makeTrip(),...item,title:travelerLabel(item.title).replace(/\s+/g," "),remote:true});
    }
    renderTripList();
}

async function listEarlierTrips() {
    try { appendTrips(await accountApi("/workspace?before="+olderTrips)); }
    catch(error) { elements["storage-note"].textContent=error.message; }
}

async function loadAccount() {
    const note=elements["storage-note"];
    note.textContent="Loading saved trips…";
    document.querySelector("#account-box").hidden=false;
    document.querySelector("#logout").onclick=async () => {
        try {
            await accountApi("/logout","POST");
            accountEvents?.postMessage("signout");
            location.replace("/");
        } catch(error) { note.textContent=error.message; }
    };
    try {
        const profile=await accountApi("/workspace");
        accountLibrary={versions:[],...profile.library};
        libraryRevision=profile.revision;
        const link=document.querySelector("#account-open");
        link.textContent=profile.owner?"Manage users":"My account";
        link.onclick=()=>showAccount(profile);
        document.getElementById("profile-name").textContent=profile.username;
        document.getElementById("avatar").textContent=profile.username.slice(0,1).toUpperCase();
        note.textContent="";
        refreshSaved();
        appendTrips(profile);
    } catch(error) { note.textContent=error.message; }
}
