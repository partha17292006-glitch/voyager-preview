"use strict";

const workflowView = (() => {
    const $ = id => document.getElementById("flow-" + id);
    const panel = $("panel"), toggle = $("toggle"), body = $("body"), viewport = $("viewport");
    const narrow = matchMedia("(max-width: 1099px)");
    const storage = "voyager-workflows-v1";
    const names = {running:"Running", done:"Complete", failed:"Failed", clarify:"Needs input",
        partial:"Partial results", skipped:"Skipped", reused:"Reused", waiting:"Waiting", interrupted:"Interrupted"};
    const icons = {done:"✓", failed:"!", reused:"↻", skipped:"–", clarify:"?", waiting:"", interrupted:"!"};
    const agents = ["flight","hotel","activity"];
    const labels = ["Flights","Hotels","Activities"];
    const tabs = [...panel.querySelectorAll("[data-view]")];
    const duration = ms => ms > 0 && ms < 1 ? "<1 ms" : ms < 1000 ? Math.round(ms) + " ms" : (ms / 1000).toFixed(1) + " s";
    const plural = (n, word) => n + " " + word + (n === 1 ? "" : "s");
    const pretty = key => key.replaceAll("_"," ").replace(/^./, c => c.toUpperCase());
    const stepStatus = e => e.kind === "validation" && e.data.outcome === "partial" ? "partial" : e.status;
    let traces = [], current, tripId, view = "graph", selected, zoom = 100, expand = false;
    let focusReturn, ticker, scheduled = false, follow = true;

    try {
        const saved = accountId ? null : JSON.parse(sessionStorage.getItem(storage));
        if (Array.isArray(saved)) traces = saved.filter(t => t && Array.isArray(t.events));
        for (const t of traces) if (t.state === "running") t.state = "interrupted";
    } catch { /* Session storage can be disabled. */ }

    function persist() {
        if (accountId) return;
        // Give chat messages priority if the tab is close to its storage quota.
        const completed = traces.filter(t => t.state !== "running").slice(-40);
        const saved = [...completed, ...traces.filter(t => t.state === "running")];
        while (saved.length) {
            try {
                const json = JSON.stringify(saved);
                if (json.length <= 650000) {
                    sessionStorage.setItem(storage, json);
                    return;
                }
            } catch { /* Evict the oldest trace before retrying. */ }
            saved.shift();
        }
        try { sessionStorage.removeItem(storage); } catch { /* Memory only. */ }
    }

    function begin(trip, payload) {
        const t = {id: crypto.randomUUID(), trip:trip.id, turn:payload.turn_id, state:"running", start:Date.now(),
            elapsed:0, events:[], source:payload.prompt ? "Message" : payload.search ? "Trip form" :
                payload.retry_sections ? "Retry" : "Selection"};
        traces.push(t);
        while (traces.length > 40) {
            const i = traces.findIndex(item => item.state !== "running");
            if (i < 0) break;
            traces.splice(i, 1);
        }
        if (trip.id === activeTrip().id) choose(t);
        persist();
        return t;
    }

    function choose(t) {
        current = t;
        follow = true;
        selected = null;
        view = "graph";
        viewport.scrollTop = 0;
        refresh();
    }

    function sync(trip) {
        if (tripId !== trip.id) {
            tripId = trip.id;
            choose(traces.findLast(t => t.trip === trip.id));
        } else refresh();
    }

    function finish(t, error) {
        if (error) {
            t.state = error.retryable ? "interrupted" : "failed";
            if (t.receivedError) t.state = "failed";
            t.error = error.error;
        } else {
            const searches = new Set(t.events.filter(e => e.title === "search_travel" && e.kind === "tool").map(e => e.node));
            const outcomes = t.events.filter(e => (e.kind === "agent" || (e.kind === "cache" && searches.has(e.parent))) &&
                ["done","failed","reused"].includes(e.status));
            const check = t.events.findLast(e => e.kind === "validation");
            t.state = t.outcome ? ({complete:"done", partial:"partial", needs_input:"clarify"}[t.outcome] || "partial") :
                check ? (check.data.retry ? "interrupted" :
                ({complete:"done", partial:"partial", needs_input:"clarify"}[check.data.outcome] || "partial")) :
                t.events.some(e => e.status === "clarify") ? "clarify" :
                outcomes.some(e => e.status === "failed") ? (outcomes.every(e=>e.status==="failed") ? "failed" : "partial") : "done";
        }
        if (!t.terminal) t.elapsed = Date.now() - t.start;
        persist();
        if (current === t) refresh();
    }

    async function read(response, t) {
        const reader = response.body.getReader(), decoder = new TextDecoder();
        let buffer = "", seq = 0;
        try {
            for (;;) {
                const chunk = await reader.read();
                buffer += decoder.decode(chunk.value, {stream:!chunk.done});
                const lines = buffer.split("\n");
                buffer = lines.pop();
                for (const line of lines) {
                    if (!line.trim()) continue;
                    const e = JSON.parse(line);
                    if (e.turn_id !== t.turn || e.seq !== ++seq) throw new Error("Invalid event order");
                    t.elapsed = e.elapsed_ms;
                    if (e.type === "result" || e.type === "error") {
                        t.terminal = true;
                        t.receivedError = e.type === "error";
                        if (e.response?.completion?.engine === "chat") t.outcome = e.response.completion.status;
                        return t.receivedError ? {code:e.code, data:{detail:e.detail}} : {code:200, data:e.response};
                    }
                    if (e.type === "step") {
                        t.events.push(e);
                        if (!scheduled) {
                            scheduled = true;
                            requestAnimationFrame(() => {
                                scheduled = false;
                                if (current?.state === "running") refresh();
                            });
                        }
                    }
                }
                if (chunk.done) throw new Error("Missing final event");
            }
        } finally { reader.releaseLock(); }
    }

    function layout() {
        const visible = !panel.hidden, overlay = visible && (narrow.matches || expand);
        document.querySelector(".app").classList.toggle("flow-open", visible && !overlay);
        panel.classList.toggle("flow-overlay", overlay);
        $("expand").hidden = narrow.matches;
        $("expand").setAttribute("aria-label", expand ? "Restore workflow" : "Expand workflow");
        $("expand").title = $("expand").getAttribute("aria-label");
        toggle.setAttribute("aria-expanded", String(visible));
        document.querySelector(".workspace").inert = overlay || document.getElementById("sidebar").classList.contains("is-open");
        document.getElementById("sidebar").inert = overlay;
        if (overlay && !panel.contains(document.activeElement)) $("close").focus();
    }

    function open(t = current) {
        if (panel.hidden) focusReturn = document.activeElement;
        panel.hidden = false;
        if (t !== current) choose(t);
        layout();
        refresh();
        $("close").focus({preventScroll:true});
    }

    function close() {
        panel.hidden = true;
        expand = false;
        layout();
        clearInterval(ticker);
        (focusReturn?.isConnected ? focusReturn : toggle).focus({preventScroll:true});
    }

    function link(container, id) {
        const t = traces.find(item => item.id === id);
        if (!t) return;
        const button = create("button","flow-link","View workflow");
        button.type = "button";
        button.onclick = () => open(t);
        container.append(button);
    }

    function inspect(key) {
        selected = key;
        setView("inspector");
    }

    function setView(next) {
        view = next;
        follow = true;
        viewport.scrollTop = 0;
        viewport.scrollLeft = 0;
        refresh();
        if (next === "inspector") viewport.focus({preventScroll:true});
    }

    function nodes(t) {
        const map = new Map();
        for (const e of t.events) {
            const n = map.get(e.node) || {...e, start:e.elapsed_ms, input:{}, output:{}};
            n.status = stepStatus(e);
            n[e.status === "running" ? "input" : "output"] = e.data;
            n.end = e.elapsed_ms;
            if (n.status === "running" && t.state !== "running") n.status = "interrupted";
            map.set(e.node, n);
        }
        return map;
    }

    function badge(status) {
        const el = create("span","flow-dot",icons[status] || "");
        el.dataset.state = status;
        el.setAttribute("aria-hidden","true");
        return el;
    }

    function card(n, compact = false) {
        const btn = create("button","flow-node" + (compact ? " compact" : ""));
        btn.type = "button";
        btn.dataset.state = n.status;
        btn.dataset.key = n.node;
        btn.disabled = n.status === "waiting";
        const info = create("span","flow-node-copy");
        const agent = agents.indexOf(n.node);
        info.append(create("strong","",agent >= 0 ? labels[agent] : n.kind === "tool" ? pretty(n.title) : n.title));
        const inputs = n.input?.inputs;
        const date = inputs?.departure_date || inputs?.check_in_date;
        if (compact && date) info.append(create("small","",date));
        const summary = n.kind === "plan" ? plural(n.output.count,"task") + " · View dependencies" :
            n.output?.options != null ? plural(n.output.options,"option") :
            n.output?.visits != null ? plural(n.output.visits,"visit") :
            n.output?.combinations_checked != null ? plural(n.output.combinations_checked,"combination") :
            n.output?.plans != null ? plural(n.output.plans,"plan") : "";
        const state = names[n.status] || n.status;
        info.append(create("small","",n.activeChild || (summary && n.status === "done" ? summary : state)));
        btn.setAttribute("aria-label",info.querySelector("strong").textContent + ", " + state);
        btn.append(badge(n.status),info);
        if (!compact) btn.append(create("span","flow-duration", n.end > n.start ? duration(n.end-n.start) : "›"));
        btn.onclick = () => inspect(n.node);
        return btn;
    }

    function connector(branch, state) {
        const svg = document.createElementNS("http://www.w3.org/2000/svg","svg");
        svg.setAttribute("viewBox","0 0 300 24");
        svg.setAttribute("preserveAspectRatio","none");
        svg.setAttribute("aria-hidden","true");
        svg.setAttribute("class","flow-edge");
        if (branch === "join") svg.style.transform = "scaleY(-1)";
        const lanes = branch ? state.length : 1;
        for (let i=0; i<lanes; i++) {
            const pos = (i+.5)*300/lanes;
            const path = document.createElementNS(svg.namespaceURI,"path");
            path.setAttribute("d",pos === 150 ? "M150 0V24" : "M150 0V4 Q150 12 "+(pos < 150 ? 142 : 158)+" 12 H"+(pos < 150 ? pos+8 : pos-8)+" Q"+pos+" 12 "+pos+" 20 V24");
            path.setAttribute("class",Array.isArray(state) ? state[i] : state);
            svg.append(path);
        }
        return svg;
    }

    function graph(map) {
        const wrap = create("div","flow-map");
        wrap.style.zoom = zoom + "%";
        let branch = null;
        const groups = new Set();
        function add(n) {
            if (wrap.childElementCount) wrap.append(connector(branch ? "join" : "",branch || n.status));
            wrap.append(card(n));
            branch = null;
        }
        function addGroup(group) {
            for (const agent of group) {
                agent.activeChild = [...map.values()].findLast(child =>
                    child.parent === agent.node && child.status === "running")?.title;
            }
            branch = group.slice(0, 3).map(x => x.status);
            const row = create("div","flow-agents");
            row.style.gridTemplateColumns = "repeat(" + Math.min(3, group.length) + ", minmax(0,1fr))";
            row.append(...group.map(x => card(x,true)));
            wrap.append(connector("fork",branch),row);
        }
        for (const n of map.values()) {
            if (n.parent && n.parent !== "supervisor") continue;
            if (n.title === "travel_tool" && n.kind === "tool") {
                add(n);
                const children = [...map.values()].filter(c => c.parent === n.node);
                const specialists = children.filter(c => c.kind === "specialist");
                if (specialists.length) addGroup(specialists);
                for (const step of children.filter(c => c.kind === "coordination")) add(step);
            } else if (n.title === "search_travel" && n.kind === "tool") {
                add(n);
                const services = [...map.values()].filter(child => child.parent === n.node &&
                    (child.kind === "agent" || child.kind === "cache"));
                if (services.length) addGroup(services);
            } else if (n.kind === "agent" || n.input.batch) {
                const batch = n.input.batch || "legacy";
                if (groups.has(batch)) continue;
                groups.add(batch);
                const group = n.kind === "agent" ?
                    agents.map((key,i) => map.get(key) || {node:key,title:labels[i],status:"waiting"}) :
                    [...map.values()].filter(item => item.input.batch === batch);
                addGroup(group);
            } else add(n);
        }
        if (!map.size) wrap.append(create("p","flow-placeholder","Waiting for the planner…"));
        return wrap;
    }

    function timeline(t) {
        const list = create("div","flow-list");
        const titles = new Map(t.events.map(e => [e.node,e.title]));
        for (const e of t.events) {
            const row = create("button","flow-entry");
            row.type = "button";
            row.dataset.key = String(e.seq);
            const copy = create("span","flow-node-copy");
            copy.append(create("strong","",e.title), create("small","",(e.parent ? (titles.get(e.parent) || pretty(e.parent))+" · " : "")+names[stepStatus(e)]));
            row.append(badge(stepStatus(e)),copy,create("span","flow-duration","+"+duration(e.elapsed_ms)));
            row.onclick = () => inspect(e.node);
            list.append(row);
        }
        return list;
    }

    function inspector(map) {
        const box = create("div","flow-inspection");
        const n = map.get(selected) || map.get("merge") || map.values().next().value;
        if (!n) return create("p","flow-placeholder","Select a step once the run starts.");
        const head = create("div","flow-inspect-head");
        head.append(badge(n.status),create("h3","",n.title),create("span","flow-duration",names[n.status]));
        box.append(head);
        if (n.end > n.start) box.append(create("p","flow-duration","Elapsed · "+duration(n.end-n.start)));
        if (n.parent && map.has(n.parent)) {
            const up = create("button","flow-link","↑ "+map.get(n.parent).title);
            up.type = "button";
            up.onclick = () => inspect(n.parent);
            box.append(up);
        }
        function section(title, data) {
            if (!Object.keys(data).length) return;
            const dl = create("dl","flow-fields");
            for (const [key,value] of Object.entries(data)) {
                if (value && typeof value === "object" && !Array.isArray(value)) {
                    section(pretty(key),value);
                    continue;
                }
                let text = value;
                if (Array.isArray(value)) text = value.map(item => typeof item === "object" ?
                    Object.entries(item).map(([k,v]) => pretty(k)+" "+v).join(" · ") : item).join(", ") || "None";
                dl.append(create("dt","",pretty(key)),create("dd","",String(text)));
            }
            if (dl.childElementCount) box.append(create("h4","",title),dl);
        }
        section("Input",n.input);
        if (n.kind === "plan" && n.output.tasks) {
            box.append(create("h4","","Execution order"));
            for (const task of n.output.tasks) {
                const label = task.after.length ? "After step " + task.after.join(", ") : "Ready after validation";
                box.append(create("strong","",task.step + ". " + pretty(task.operation)),create("p","flow-duration",label));
            }
        } else section("Output",n.output);
        const children = [...map.values()].filter(item => item.parent === n.node);
        if (children.length) {
            box.append(create("h4","","Steps and calls"));
            for (const child of children) box.append(card(child));
        }
        const raw = create("details","flow-json");
        raw.open = Boolean(body.querySelector(".flow-json[open]") && body.querySelector(".flow-json")?.dataset.key === n.node);
        raw.dataset.key = n.node;
        raw.append(create("summary","","Inspect JSON"),create("pre","",JSON.stringify({input:n.input,output:n.output},null,2)));
        box.append(raw);
        return box;
    }

    function refresh() {
        clearInterval(ticker);
        const t = current;
        toggle.classList.toggle("is-live", t?.state === "running");
        if (panel.hidden) return;
        const map = t ? nodes(t) : new Map();
        const running = t?.state === "running";
        const count = predicate => [...map.values()].filter(predicate).length;
        const status = t ? (t.state === "partial" ? "Partial results" : names[t.state]) : "Ready";
        if ($("status").textContent !== status) $("status").textContent = status;
        $("status").dataset.state = t?.state || "waiting";
        const tokens = [...map.values()].reduce((sum,n)=>sum+(n.output.tokens || 0),0);
        const updateTime = () => $("time").textContent = t ? t.source + " · " + duration(running ? Date.now()-t.start : t.elapsed)
            + (tokens ? " · " + tokens.toLocaleString() + " tokens" : "") : "";
        updateTime();
        if (running) ticker = setInterval(updateTime,200);
        $("stats").replaceChildren();
        const attempts = count(n=>n.kind==="model_attempt");
        const rounds = count(n=>n.kind==="model");
        const modelStats = attempts ? [["Rounds",rounds],["Model calls",attempts]] : [["Model calls",rounds]];
        $("stats").style.gridTemplateColumns = "repeat(" + (modelStats.length + 3) + ",minmax(0,1fr))";
        for (const [label, value] of [...modelStats,["API calls",count(n=>n.kind==="provider")],
            ["Cache hits",count(n=>n.kind==="cache")],["Failures",count(n=>n.status==="failed")]]) {
            const item = create("div","");
            item.append(create("strong","",value),create("small","",label));
            $("stats").append(item);
        }
        tabs.forEach(tab => tab.setAttribute("aria-pressed",String(tab.dataset.view === view)));
        $("zoom").hidden = view !== "graph";
        $("hint").textContent = view === "inspector" ? "Sanitized data · This tab only" : "Select a step to inspect it";
        viewport.classList.toggle("flow-grid",view === "graph");
        const focus = body.contains(document.activeElement) ? document.activeElement.dataset.key : null;
        const scroll = viewport.scrollTop;
        body.replaceChildren();
        if (t?.error) body.append(create("p","flow-error",t.error));
        if (!t) {
            const empty = create("div","flow-empty");
            empty.append(toggle.querySelector("svg").cloneNode(true),create("h3","","Watch your trip take shape"),
                create("p","","Send a message or use Trip details. The steps, searches and decisions will appear here as Voyager works."));
            body.append(empty);
        } else body.append(view === "graph" ? graph(map) : view === "timeline" ? timeline(t) : inspector(map));
        if (focus) [...body.querySelectorAll("button")].find(b => b.dataset.key === focus)?.focus({preventScroll:true});
        viewport.scrollTop = running && follow && !focus && view !== "inspector" ? viewport.scrollHeight : scroll;
    }

    toggle.onclick = () => panel.hidden ? open() : close();
    $("close").onclick = close;
    $("expand").onclick = () => { expand = !expand; layout(); };
    narrow.addEventListener("change",layout);
    for (const event of ["wheel","touchstart","pointerdown","keydown"]) {
        viewport.addEventListener(event, () => { follow = false; }, {passive:true});
    }
    window.addEventListener("pagehide",persist);
    document.addEventListener("keydown", e => {
        if (!panel.hidden && e.key === "Escape" && !document.querySelector("dialog[open]")) close();
    });
    for (const tab of tabs) tab.onclick = () => setView(tab.dataset.view);
    for (const btn of panel.querySelectorAll("[data-zoom]")) btn.onclick = () => {
        zoom = Number(btn.dataset.zoom) ? Math.max(70,Math.min(160,zoom + 10*Number(btn.dataset.zoom))) : 100;
        $("zoom").children[1].textContent = zoom + "%";
        refresh();
    };
    return {begin, finish, sync, link, read, open};
})();
