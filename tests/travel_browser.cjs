// The Travel options page: first against prepared answers, then against the real app on invented places.
// TRAVEL_SHOTS=<folder> also saves screenshots there.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process");
const http = require("node:http");
const path = require("node:path");
const fs = require("node:fs");

const root = path.resolve(__dirname, "..");
const python = process.env.PYTHON || path.join(root, "venv", "Scripts", "python.exe");
const env = {...process.env, PYTHON_DOTENV_DISABLED: "1", PYTHONUTF8: "1", LANGSMITH_TRACING: "false",
    GROQ_API_KEY: "", SERP_API_KEY: "", OPENAI_API_KEY: "", ORS_API_KEY: "", TAVILY_API_KEY: "",
    GEOAPIFY_API_KEY: "", RAILCORE_API_KEY: ""};
const shots = process.env.TRAVEL_SHOTS;
const HOSTILE = '<img src=x onerror="window.hacked=1">';
const CSP = "default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; " +
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'";
const day = offset => new Date(Date.now() + offset * 86400000).toISOString().slice(0, 10);

// ---- Routes with changes: written by hand in the shape of RouteOption, so no search code is needed ----

const DATE = day(30);
const at = clock => `${DATE}T${clock}:00`;
const FROM = "Old Market, Balasore, Odisha", TO = "Beach Road, Calangute, Goa";
const places = {[FROM]: {label: FROM, lat: 21.49, lon: 86.93, country: "in"},
                [TO]: {label: TO, lat: 15.54, lon: 73.75, country: "in"}};

function leg(mode, startName, endName, start, end, more = {}) {
    const minutes = (Date.parse(at(end) + "Z") - Date.parse(at(start) + "Z")) / 60000;
    return {mode, start_name: startName, end_name: endName, start: at(start), end: at(end), minutes,
        km: mode === "cab" ? 14 : null, low: 250, high: 340, estimated: mode === "cab", details: [], link: "", ...more};
}
const cab = (from, to, start, end) => leg("cab", from, to, start, end);
const train = (number, from, to, start, end, more) => leg("train", from, to, start, end, {low: 900, high: 900,
    details: [`${number} Coastal Superfast Express`, "3A, ₹450 per person", "12 seats available"],
    link: "https://www.irctc.co.in/nget/train-search?train=" + number, ...more});
const flight = (from, to, start, end) => leg("flight", from, to, start, end, {low: 9800, high: 9800,
    details: ["6E 512 IndiGo", "Non-stop"], link: "https://www.google.com/travel/flights?q=6E512"});

function option(kind, legs, labels) {
    const sum = key => legs.reduce((total, item) => total + item[key], 0);
    const start = legs[0].start, end = legs.at(-1).end;
    return {kind, legs, start, end, minutes: (Date.parse(end + "Z") - Date.parse(start + "Z")) / 60000,
        low: sum("low"), high: sum("high"), sure: true, labels};
}

const AIRPORT = "Biju Patnaik International Airport";
function longRoutes() {
    // Two trains and a flight with a cab at both changes: seven steps. The gap of 4 minutes is not shown.
    const seven = option("train+train+flight", [
        cab(FROM, "Balasore", "01:00", "01:30"),
        train("12841", "Balasore", "Cuttack Junction", "02:15", "04:45"),
        cab("Cuttack Junction", "Barang", "05:05", "05:30"),
        train("18410", "Barang", "Bhubaneswar", "07:40", "08:10", {estimated: true,
            details: ["18410 Sri Jagannath Express", "2S, ₹90 per person (estimate)", "Seats not known"]}),
        cab("Bhubaneswar", AIRPORT, "08:30", "09:00"),
        flight(AIRPORT, "Goa Dabolim Airport", "11:10", "13:35"),
        cab("Goa Dabolim Airport", TO, "14:05", "15:20")], ["Separate tickets", "Waiting list", "Cheapest"]);
    const sameStation = option("train+train+train", [
        cab(FROM, "Balasore", "01:00", "01:30"),
        train("12841", "Balasore", "Visakhapatnam Junction", "02:15", "09:00"),
        train("17240", "Visakhapatnam Junction", "Vijayawada Junction", "11:10", "16:00"),
        train("17419", "Vijayawada Junction", "Vasco Da Gama", "17:00", "22:00"),
        cab("Vasco Da Gama", TO, "22:24", "23:40")], ["Separate tickets", "Night cab"]);
    const mixed = option("train+train+flight", [
        cab(FROM, "Balasore", "02:00", "02:30"),
        train("12841", "Balasore", "Cuttack Junction", "03:15", "05:00"),
        train("18410", "Cuttack Junction", "Bhubaneswar", "06:30", "07:10"),
        cab("Bhubaneswar", AIRPORT, "07:34", "08:00"),
        flight(AIRPORT, "Goa Dabolim Airport", "10:00", "12:25"),
        cab("Goa Dabolim Airport", TO, "12:55", "14:10")], ["Separate tickets", "Fastest"]);
    const single = option("train", [
        cab(FROM, "Balasore", "05:00", "05:30"),
        train("12841", "Balasore", "Madgaon", "06:15", "20:00"),
        cab("Madgaon", TO, "20:20", "21:30")], ["Waiting list"]);
    return [seven, sameStation, mixed, single];
}

/** The lines the real endpoint sends: a start, then the result, each with the run id and a number. */
async function routeAnswers(page, current) {
    await page.route("**/travel/places", request =>
        request.fulfill({json: [places[request.request().postDataJSON().text]]}));
    await page.route("**/travel/stream", request => {
        const runId = request.request().postDataJSON().run_id;
        const response = {status: "options", options: current.options, unpriced: [], left_out: [], missing: [],
            notes: [], requests: {}};
        return request.fulfill({contentType: "application/x-ndjson",
            body: [{type: "start"}, {type: "result", response}]
                .map((frame, seq) => JSON.stringify({...frame, turn_id: runId, seq}) + "\n").join("")});
    });
}

async function changingRoutes(browser, origin) {
    const errors = [];
    const page = await watch(browser, errors);
    const current = {options: longRoutes()};
    await routeAnswers(page, current);
    await page.goto(origin + "/travel");
    assert(await page.locator('#train_class option[value="2S"]').count() === 1);
    await fill(page, FROM, TO);
    await page.click("#find");
    await heading(page, "Your routes");
    assert.equal(await cards(page).count(), 4);
    const [seven, sameStation, mixed, single] = [0, 1, 2, 3].map(i => cards(page).nth(i));

    assert.deepEqual(await seven.locator("h3 .mode").allInnerTexts(),
        ["Cab", "Train", "Cab", "Train", "Cab", "Flight", "Cab"]);
    assert.deepEqual(await seven.locator(".changes p").allInnerTexts(), [
        "Change: Cuttack Junction to Barang station", `Change: Bhubaneswar station to ${AIRPORT}`]);
    assert.deepEqual(await sameStation.locator(".changes p").allInnerTexts(),
        ["Change at Visakhapatnam Junction and Vijayawada Junction"]);
    assert.deepEqual(await mixed.locator(".changes p").allInnerTexts(),
        ["Change at Cuttack Junction", `Change: Bhubaneswar station to ${AIRPORT}`]);
    assert.equal(await single.locator(".changes").count(), 0);
    assert.equal(await single.locator(".tickets").count(), 0);
    assert.equal(await seven.locator(".chips li", {hasText: "Separate tickets"}).getAttribute("class"), "warn");
    assert((await seven.innerText()).includes("A train seat on this route is not confirmed"));
    assert((await single.innerText()).includes("The train seat is not confirmed"));
    assert(!(await seven.locator(".tickets").isVisible()), "the ticket warning belongs to the open card");

    const check = async (name, open) => {
        for (const theme of ["light", "dark"]) {
            await page.evaluate(value => document.documentElement.dataset.theme = value, theme);
            for (const width of [320, 390, 1280]) {
                await page.setViewportSize({width, height: 900});
                await page.waitForTimeout(200);  // colour transitions
                await checkLayout(page, `${name} ${theme} ${width}`);
                // Nothing inside a card may stick out of it, and a title arrow never starts a line.
                assert.deepEqual(await page.evaluate(() => [...document.querySelectorAll(".route-card")]
                    .flatMap(card => [...card.querySelectorAll("*")].filter(el => el.getClientRects().length
                        && el.getBoundingClientRect().right > card.getBoundingClientRect().right + 0.5))
                    .map(el => el.outerHTML.slice(0, 80))), [], `${name} ${theme} ${width}`);
                if (!shots) continue;
                for (const [index, card] of ["seven", "same-station", "mixed", "single"].entries()) {
                    if (width !== 320 && (index === 1 || index === 3) && open) continue;
                    await cards(page).nth(index).screenshot(
                        {path: path.join(shots, `${card}-${open ? "open" : "closed"}-${theme}-${width}.png`)});
                }
            }
        }
        await page.evaluate(() => document.documentElement.dataset.theme = "light");
        await page.setViewportSize({width: 1280, height: 900});
    };
    await check("changes", false);

    // The keyboard opens a card.
    await seven.locator("summary").focus();
    await page.keyboard.press("Enter");
    await seven.locator("details[open]").waitFor();
    for (const card of [sameStation, mixed, single]) await card.locator("summary").click();
    await check("changes-open", true);

    assert.equal(await seven.locator(".tickets").innerText(), "These are separate tickets. If the first one runs " +
        "late, the next one does not wait and may not be refunded.");
    assert(await seven.locator(".tickets").isVisible());
    assert.equal(await seven.locator(".timeline .step:not(.wait)").count(), 7);
    assert.deepEqual(await seven.locator(".timeline .wait").allInnerTexts(), [
        "Wait 45 min at Balasore", "Wait 20 min at Cuttack Junction", "Wait 2 h 10 min at Barang",
        "Wait 20 min at Bhubaneswar", `Wait 2 h 10 min at ${AIRPORT}`, "Wait 30 min at Goa Dabolim Airport"]);
    // Under 5 minutes is not a wait: 4 minutes are left out here and 5 are shown.
    const short = longRoutes()[3];
    short.legs[1].start = at("05:34");
    short.legs[2].start = at("20:05");
    const maps = async card => (await card.getByRole("link", {name: "See the road on Google Maps"}).all())
        .reduce(async (list, item) => {
            const url = new URL(await item.getAttribute("href"));
            return [...await list, [url.searchParams.get("origin"), url.searchParams.get("destination")]];
        }, []);
    assert.deepEqual(await maps(seven), [
        [FROM, "Balasore railway station"],
        ["Cuttack Junction", "Barang railway station"],
        ["Bhubaneswar railway station", AIRPORT],
        ["Goa Dabolim Airport", TO]]);
    assert.deepEqual(await maps(mixed), [
        [FROM, "Balasore railway station"], ["Bhubaneswar railway station", AIRPORT], ["Goa Dabolim Airport", TO]]);
    assert.deepEqual(await maps(single), [[FROM, "Balasore railway station"], ["Madgaon railway station", TO]]);
    const booking = card => card.locator(".source-link", {hasText: /IRCTC|Flights/})
        .evaluateAll(links => links.map(item => item.href));
    for (const [card, index] of [[seven, 0], [sameStation, 1], [mixed, 2], [single, 3]]) {
        const expected = current.options[index].legs.filter(item => item.mode !== "cab").map(item => item.link);
        assert.deepEqual(await booking(card), expected);
    }
    assert((await seven.innerText()).includes("2S, ₹90 per person (estimate)"));

    // Names with < and & are shown as written.
    const odd = "Barang <b>East</b> & Sons", named = longRoutes()[0];
    named.legs[2].end_name = named.legs[3].start_name = odd;
    named.legs[3].details = ["<i>18410</i> A & B Express"];
    current.options = [named, short];
    await page.getByRole("button", {name: "Edit form"}).click();
    await page.click("#find");
    await heading(page, "Your routes");
    await openAllSteps(page);
    assert.equal(await page.locator("#results-body b, #results-body i").count(), 0);
    assert((await cards(page).first().locator(".changes").innerText()).includes(`to ${odd} station`));
    assert((await cards(page).first().locator(".timeline").innerText()).includes("<i>18410</i> A & B Express"));
    assert.equal((await maps(cards(page).first()))[1][1], odd + " railway station");
    assert.deepEqual(await cards(page).nth(1).locator(".wait").allInnerTexts(), ["Wait 5 min at Madgaon"]);
    assert.deepEqual(errors, []);
    await page.context().close();
}

// Prepared answers come from the real models and search on the invented map, so they cannot drift from the server.
const PREPARE = String.raw`
import json, sys
from datetime import date, datetime, timedelta
from evaluation.travel_fixtures import simulated_travel
from travel.models import TravelForm
from travel.places import find_places
from travel.run import Sources, find_routes

today = date.today()
steps = []
with simulated_travel():
    start, end = find_places("Sample City")[0], find_places("Testpur")[0]
    namesakes = find_places("Rampura")
    form = TravelForm(start=start, end=end, date=today + timedelta(days=30), adults=2)
    result = find_routes(form, datetime.now(), Sources(), lambda event: steps.append(
        {k: v for k, v in event.items() if k != "at"}))
assert result.status == "options", result
dump = lambda item: item.model_dump(mode="json")
sys.stdout.write(json.dumps({"start": dump(start), "end": dump(end), "namesakes": [dump(p) for p in namesakes],
                             "result": dump(result), "steps": steps}))
`;

let prepared;  // made in run(), after the checks that need no search code
const prepare = () => JSON.parse(execFileSync(python, ["-B", "-W", "ignore", "-"],
    {cwd: root, env, input: PREPARE, maxBuffer: 2e7, windowsHide: true}).toString("utf8"));

// ---- A stand-in server that can stream slowly, cut a connection and refuse requests ----------

const next = {places: null, stream: null};
const seen = [];
const types = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".woff2": "font/woff2",
               ".webp": "image/webp", ".png": "image/png"};

function json(res, status, body) {
    res.writeHead(status, {"Content-Type": "application/json"});
    res.end(JSON.stringify(body));
}

const found = body => [200, body.text === "Sample City" ? [prepared.start]
    : body.text === "Testpur" ? [prepared.end] : []];

const server = http.createServer((req, res) => {
    let text = "";
    req.on("data", part => text += part);
    req.on("end", () => {
        const url = new URL(req.url, "http://localhost");
        const body = text ? JSON.parse(text) : undefined;
        if (req.method === "POST") seen.push({path: url.pathname, body, headers: req.headers});
        if (url.pathname === "/travel") {
            let page = fs.readFileSync(path.join(root, "web/travel.html"), "utf8");
            if (url.searchParams.has("account")) {
                page = page.replace('<html lang="en">', '<html lang="en" data-account="account-1">');
            }
            res.writeHead(200, {"Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": CSP});
            return res.end(page);
        }
        if (url.pathname === "/travel/places") return json(res, ...(next.places || found)(body));
        if (url.pathname === "/travel/stream") return next.stream(res, body);
        const web = path.join(root, "web"), file = path.resolve(web, "." + url.pathname);
        if (!file.startsWith(web + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
            res.writeHead(404);
            return res.end();
        }
        res.writeHead(200, {"Content-Type": types[path.extname(file)] || "application/octet-stream"});
        res.end(fs.readFileSync(file));
    });
});

let seq = 0;
const line = (res, runId, frame) => res.write(JSON.stringify({...frame, turn_id: runId, seq: ++seq}) + "\n");

function begin(res, runId) {
    res.writeHead(200, {"Content-Type": "application/x-ndjson"});
    line(res, runId, {type: "start"});
}

const answer = response => (res, body) => {
    begin(res, body.run_id);
    for (const step of prepared.steps) line(res, body.run_id, step);
    line(res, body.run_id, {type: "result", response});
    res.end();
};

const streams = () => seen.filter(request => request.path === "/travel/stream");

// ---- Checks used on both servers ------------------------------------------------------------

/** No sideways scrolling, controls large enough to touch and text readable against its background. */
async function checkLayout(page, where) {
    const result = await page.evaluate(() => {
        const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== "hidden"
            && !el.closest(".visually-hidden") && (!el.closest("details:not([open])") || el.closest("summary"));
        const small = [...document.querySelectorAll("main button, header button, header a, main input, main select, " +
            "main summary, main a")].filter(visible).filter(el => {
            const box = (el.type === "checkbox" ? el.closest("label") : el).getBoundingClientRect();
            return box.height < 39.5 || box.width < 39.5;
        }).map(el => el.outerHTML.slice(0, 80));
        const canvas = document.createElement("canvas").getContext("2d", {willReadFrequently: true});
        const rgba = colour => {
            canvas.clearRect(0, 0, 1, 1);
            canvas.fillStyle = colour;
            canvas.fillRect(0, 0, 1, 1);
            return [...canvas.getImageData(0, 0, 1, 1).data];
        };
        const background = el => {
            for (; el; el = el.parentElement) {
                const colour = rgba(getComputedStyle(el).backgroundColor);
                if (colour[3] > 200) return colour;
            }
            return rgba(getComputedStyle(document.body).backgroundColor);
        };
        const light = ([r, g, b]) => [r, g, b].map(c => c / 255).map(c => c <= 0.04045 ? c / 12.92
            : ((c + 0.055) / 1.055) ** 2.4).reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
        const faint = [...document.querySelectorAll("body *")].filter(el => visible(el) && !el.closest("svg, option")
            && !el.closest(".plan-hero-text") && [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()))
            .map(el => {
                const [a, b] = [light(rgba(getComputedStyle(el).color)), light(background(el))];
                return {text: el.textContent.trim().slice(0, 40), ratio: (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)};
            }).filter(item => item.ratio < 4.5);
        return {wide: Math.max(0, document.documentElement.scrollWidth - innerWidth), small, faint};
    });
    assert.deepEqual(result, {wide: 0, small: [], faint: []}, where);
}

async function everyLayout(page, name) {
    for (const theme of ["light", "dark"]) {
        await page.evaluate(value => document.documentElement.dataset.theme = value, theme);
        for (const width of [390, 768, 1280]) {
            await page.setViewportSize({width, height: 900});
            await page.waitForTimeout(200);  // colour transitions
            await checkLayout(page, `${name} ${theme} ${width}`);
            if (shots && width !== 768) {
                await page.screenshot({path: path.join(shots, `${name}-${theme}-${width}.png`), fullPage: true});
            }
        }
    }
    await page.evaluate(() => document.documentElement.dataset.theme = "light");
    await page.setViewportSize({width: 1280, height: 900});
}

async function watch(browser, errors) {
    const context = await browser.newContext({viewport: {width: 1280, height: 900}, reducedMotion: "reduce"});
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    page.on("pageerror", error => errors.push(error.message));
    page.on("console", message => {
        // The browser logs every refused request. Those are what the error tests ask for.
        if (message.type() === "error" && !/^Failed to load resource/.test(message.text())) errors.push(message.text());
    });
    return page;
}

const heading = (page, text) => page.getByRole("heading", {name: text, exact: true}).waitFor();
const text = (page, selector) => page.locator(selector).innerText();
const focused = page => page.evaluate(() => document.activeElement.id);
const cards = page => page.locator("#results-body article");

async function fill(page, from, to, date = day(30)) {
    await page.fill("#from", from);
    await page.fill("#to", to);
    await page.fill("#date", date);
}

/** Nothing typed may be left in the browser's storage or in the address. */
async function nothingKept(page, ...typed) {
    const kept = await page.evaluate(() => JSON.stringify([{...localStorage}, {...sessionStorage}, location.href,
        document.cookie, history.state]));
    for (const value of typed) assert(!kept.toLowerCase().includes(value.toLowerCase()), value + " was kept: " + kept);
    assert.equal(new URL(page.url()).search.replace("?account", ""), "");
}

async function openAllSteps(page) {
    for (const summary of await page.locator("#results-body article summary").all()) await summary.click();
}

// ---- Part 1: prepared answers ----------------------------------------------------------------

async function preparedAnswers(browser, origin) {
    const errors = [];
    const page = await watch(browser, errors);
    await page.goto(origin + "/travel");
    assert.equal(await page.getAttribute(".back-link", "href"), "/");
    assert(await page.isVisible(".plan-guide .guide-steps"));
    assert(await page.isVisible(".plan-bar #find"));
    assert(await page.evaluate(() => document.querySelector(".plan-guide").getBoundingClientRect().left >
        document.querySelector(".search-card").getBoundingClientRect().right));
    assert.equal(await page.getAttribute(".credits a >> nth=0", "href"), "https://www.geoapify.com/");
    assert.equal(await page.getAttribute(".credits a >> nth=1", "href"), "https://www.openstreetmap.org/copyright");
    assert((await text(page, ".credits")).includes("RailCore, an unofficial source"));

    // Empty boxes are caught beside each box, without a request.
    await page.click("#find");
    for (const id of ["from", "to", "date"]) {
        assert.equal(await page.getAttribute("#" + id, "aria-invalid"), "true", id);
        assert.equal(await page.getAttribute("#" + id, "aria-describedby"), id + "-error");
    }
    assert.equal(await focused(page), "from");
    assert.equal(seen.length, 0);

    // Steppers stop at their limits, and each child gets an age box.
    await page.click('[aria-label="One adult fewer"]');
    assert.equal(await page.inputValue("#adults"), "1");
    await page.click('[aria-label="One child more"]');
    assert.match(await page.innerText("#trip-line"), /2 travelers/);
    assert.equal(await page.getAttribute("#more-options", "open"), null);

    // Wrong entries in More options open it.
    await fill(page, "Sample City", "Testpur");
    await page.fill("#child_age_0", "1");
    await page.click("#more-options summary");
    await page.fill("#max_price", "abc");
    await page.fill("#max_hours", "200");
    await page.click("#more-options summary");
    await page.click("#find");
    for (const id of ["child_age_0", "max_price", "max_hours"]) await page.locator(`#${id}-error`).waitFor();
    assert.notEqual(await page.getAttribute("#more-options", "open"), null);
    assert.equal(seen.length, 0);
    await everyLayout(page, "field-errors");

    // The server's field errors sit at their boxes, and its type messages are never shown.
    await page.fill("#child_age_0", "7");
    await page.fill("#max_price", "₹50,000");
    await page.fill("#max_hours", "90");
    assert((await text(page, "#more-line")).includes("Up to ₹50,000 · Up to 90 hours"));
    const raw = "Input should be greater than or equal to 1";
    next.stream = res => json(res, 422, {detail: [
        {loc: ["body", "form", "date"], msg: "The travel date has already passed. Choose today or a later date."},
        {loc: ["body", "form", "adults"], msg: raw, type: "greater_than_equal", input: 0},
        {loc: ["body", "form", "child_ages", 0], msg: raw, type: "greater_than_equal", input: 0},
        {loc: ["body", "form", "max_hours"], msg: raw, type: "less_than_equal", input: 0},
        {loc: ["body", "form", "end"], msg: "Choose a different destination."}]});
    await page.click("#find");
    await page.locator("#date-error").waitFor();
    assert.equal(await text(page, "#date-error"), "The travel date has already passed. Choose today or a later date.");
    assert.equal(await text(page, "#adults-error"), "Enter the number of adults, from 1 to 9.");
    assert.equal(await text(page, "#child_age_0-error"), "Enter an age from 2 to 17.");
    assert.equal(await text(page, "#max_hours-error"), "Enter a number of hours from 1 to 96.");
    assert.equal(await text(page, "#to-error"), "Choose a different destination.");
    assert(!(await text(page, "body")).includes("Input should"));
    const sent = streams().at(-1);
    assert.deepEqual(sent.body.form.start, prepared.start);
    assert.deepEqual(sent.body.form.child_ages, [7]);
    assert.equal(sent.body.form.max_price, 50000);
    assert(sent.headers.authorization.startsWith("Bearer "));

    // A stream that breaks keeps the reason on screen, and Try again sends the same journey.
    next.stream = (res, body) => {
        begin(res, body.run_id);
        line(res, body.run_id, prepared.steps[0]);
        setTimeout(() => res.destroy(), 300);
    };
    await page.click("#find");
    await page.getByText("The connection dropped.", {exact: false}).waitFor();
    await heading(page, "We couldn't finish your search");
    assert.equal(await text(page, "#stages li.stopped .stage-note"), "Stopped");
    assert.equal(await page.locator("#stages li.active").count(), 0);
    next.stream = (res, body) => {
        begin(res, body.run_id);
        line(res, body.run_id, {type: "error", code: 429, detail: "Too many searches.", retry_after: "30"});
        res.end();
    };
    await page.getByRole("button", {name: "Try again"}).click();
    await page.getByText("Too many searches. Try again in 30 seconds.").waitFor();
    assert.deepEqual(streams().at(-1).body.form, streams().at(-2).body.form);
    await everyLayout(page, "failed-run");
    await page.getByRole("button", {name: "Edit form"}).click();
    assert.equal(await page.inputValue("#from"), "Sample City");
    assert.equal(await page.inputValue("#child_age_0"), "7");

    // Place searches that fail, or find nothing.
    next.places = () => [503, {detail: "Places could not be searched just now. Please try again later."}];
    await page.click("#find");
    await page.locator("#check-problem").getByText("Places could not be searched just now.", {exact: false}).waitFor();
    next.places = () => [200, []];
    await page.click("#find");
    await page.locator("#from-error").waitFor();
    assert((await text(page, "#to-error")).startsWith("We couldn't find this place in India."));
    assert(await page.isHidden("#check-problem"));

    // Both sides can be ambiguous.
    const before = streams().length;
    next.places = () => [200, prepared.namesakes];
    next.stream = answer(prepared.result);
    await page.click("#find");
    await heading(page, "Which one do you mean?");
    const groups = page.locator("#choose-body [role=group]");
    assert.equal(await groups.count(), 2);
    await everyLayout(page, "choose");
    await groups.nth(0).getByRole("button").nth(0).click();
    assert.equal(await groups.nth(0).getByRole("button").nth(0).getAttribute("aria-pressed"), "true");
    assert.equal(streams().length, before);
    await groups.nth(1).getByRole("button").nth(2).click();
    await heading(page, "Your routes");
    assert.deepEqual(streams().at(-1).body.form.end, prepared.namesakes[2]);
    next.places = null;

    // Hostile text from the server is text, and a script link is no link.
    const hostile = structuredClone(prepared.result);
    const route = hostile.options.find(item => item.kind === "train");
    hostile.options = [route];
    route.labels = ["Waiting list", "Only 2 seats left", HOSTILE];
    route.legs[0].start_name = HOSTILE;
    route.legs[1].details = [HOSTILE];
    route.legs[1].link = "javascript:window.hacked=1";
    route.low = route.high = 2925;
    hostile.missing = [HOSTILE];
    hostile.left_out = [HOSTILE];
    hostile.notes = [HOSTILE];
    hostile.unpriced = [{...structuredClone(route), low: null, high: null, labels: []}];
    hostile.unpriced[0].legs[1].link = "https://www.irctc.co.in/nget/train-search";
    hostile.unpriced[0].legs[1].low = hostile.unpriced[0].legs[1].high = null;
    next.stream = answer(hostile);
    await page.getByRole("button", {name: "Edit form"}).click();
    await fill(page, "Sample City", "Testpur");
    await page.click("#find");
    await heading(page, "Your routes");
    await openAllSteps(page);
    assert.equal(await page.locator("#results-body img").count(), 0);
    assert.equal(await page.evaluate(() => window.hacked), undefined);
    assert((await text(page, "#results-body")).includes(HOSTILE));
    assert.equal(await cards(page).first().locator(".price").innerText(), "about ₹2,925");
    assert((await cards(page).first().innerText()).includes("The train seat is not confirmed"));
    assert.equal(await cards(page).first().getByRole("link", {name: "Check on IRCTC"}).count(), 0);
    assert.equal(await cards(page).nth(1).locator(".price").innerText(), "Price not known");
    const irctc = cards(page).nth(1).getByRole("link", {name: "Check on IRCTC"});
    assert.equal(await irctc.getAttribute("rel"), "noopener noreferrer");
    assert.equal(await irctc.getAttribute("target"), "_blank");
    for (const tone of [["Waiting list", "warn"], ["Only 2 seats left", "warn"]]) {
        assert.equal(await cards(page).first().locator(".chips li", {hasText: tone[0]}).getAttribute("class"), tone[1]);
    }
    const map = new URL(await cards(page).first().getByRole("link", {name: "See the road on Google Maps"}).first()
        .getAttribute("href"));
    assert.equal(map.hostname, "www.google.com");
    assert.equal(map.searchParams.get("origin"), HOSTILE);
    assert(/railway station|Junction|Station/i.test(map.searchParams.get("destination")));
    assert(!map.href.includes(String(prepared.start.lat)));
    await everyLayout(page, "waiting-and-unpriced");

    // An answer that is not the expected one.
    next.stream = answer({status: "what"});
    await page.getByRole("button", {name: "Edit form"}).click();
    await page.click("#find");
    await page.getByText("We couldn't read the answer.", {exact: false}).waitFor();

    // With an account, the page sends the account headers and says how to sign in again.
    await page.goto(origin + "/travel?account");
    next.places = () => [401, {detail: "Sign in"}];
    await fill(page, "Sample City", "Testpur");
    await page.click("#find");
    await page.getByText("You're signed out.", {exact: false}).waitFor();
    assert.equal(seen.at(-1).headers["x-voyager"], "1");
    assert.equal(seen.at(-1).headers["x-voyager-account"], "account-1");
    assert.equal(seen.at(-1).headers.authorization, undefined);
    assert(await page.getByRole("link", {name: "Sign in (opens a new tab)"}).isVisible());
    next.places = null;
    await nothingKept(page, "Sample City", "Testpur");
    assert.deepEqual(errors, []);
}

// ---- The progress card: frames sent one by one -----------------------------------------------

const ODD = "<b>East</b> & Sons";
const LONG = "Biju Patnaik International Airport";
const event = (node, kind, status, data = {}, more = {}) =>
    ({type: "step", node, kind, status, data, parent: null, title: "Not used by the page", ...more});
const asked = (node, kind, start, end, date = DATE) => event(node, kind, "running", {start, end, day: date});

/** A stream the test feeds. `send` writes frames into the open answer. */
function handFed() {
    let res, runId, opened;
    const ready = new Promise(resolve => opened = resolve);
    next.stream = (response, body) => {
        [res, runId] = [response, body.run_id];
        begin(res, runId);
        opened();
    };
    return {ready, send: (...frames) => frames.forEach(frame => line(res, runId, frame)),
        end: () => res.end(), drop: () => res.destroy()};
}

const stageStates = page => page.locator("#stages > li").evaluateAll(rows => rows.map(row => row.className));
const notes = page => page.locator("#stages .stage-note").allInnerTexts();
const checkLines = page => page.locator("#checks li").evaluateAll(rows => rows.map(row =>
    [row.querySelector(".check-route").textContent, row.querySelector(".check-result").textContent]));
const until = (page, check, value) => page.waitForFunction(check, value);
const stageIs = (page, key, mark) =>
    until(page, ([key, mark]) => document.querySelector(`[data-stage="${key}"]`).className === mark, [key, mark]);
const resultIs = (page, index, words) => until(page, ([index, words]) =>
    document.querySelectorAll("#checks .check-result")[index]?.textContent.startsWith(words), [index, words]);

/** The card at every width and theme: layout, height and, when asked for, a picture. */
async function lookAtCard(page, name, heights) {
    for (const theme of ["light", "dark"]) {
        await page.evaluate(value => document.documentElement.dataset.theme = value, theme);
        for (const width of [320, 390, 1280]) {
            await page.setViewportSize({width, height: 900});
            await page.waitForTimeout(200);  // colour transitions
            await checkLayout(page, `${name} ${theme} ${width}`);
            const height = (await page.locator("#trip-card").boundingBox()).height;
            heights[width] ??= height;
            assert.equal(height, heights[width], `the card moved at ${name} ${theme} ${width}`);
            assert.deepEqual(await page.evaluate(() => {
                const edge = document.querySelector("#trip-card").getBoundingClientRect().right;
                return [...document.querySelectorAll("#trip-card *:not(.trip-runner, .trip-runner *)")]
                    .filter(node => node.getClientRects().length && node.getBoundingClientRect().right > edge + 0.5
                        && !node.closest(".check-name, .trip-name"))
                    .map(node => node.outerHTML.slice(0, 80));
            }), [], `${name} ${theme} ${width}`);
            if (shots && width !== 390) {
                await page.locator("#progress-view").screenshot(
                    {path: path.join(shots, `progress-${name}-${theme}-${width}.png`)});
            }
        }
    }
    await page.evaluate(() => document.documentElement.dataset.theme = "light");
    await page.setViewportSize({width: 1280, height: 900});
}

async function progressCard(browser, origin) {
    const errors = [], heights = {};
    const page = await watch(browser, errors);
    const from = {label: "Sahadevkhunta, Balasore, Odisha", lat: 21.49, lon: 86.93, country: "in"};
    const to = {label: `Calangute ${ODD}, North Goa`, lat: 15.54, lon: 73.75, country: "in"};
    next.places = body => [200, [body.text === "start" ? from : to]];
    await page.goto(origin + "/travel");
    await page.evaluate(() => {  // every sentence the status says
        window.said = [];
        const status = document.getElementById("stage-said");
        new MutationObserver(() => status.textContent && window.said.push(status.textContent))
            .observe(status, {childList: true});
    });
    let stream = handFed();
    await fill(page, "start", "goal");
    await page.fill("#adults", "2");
    await page.click("#find");
    await stream.ready;
    await heading(page, "Finding your routes");
    assert.equal(await focused(page), "progress-heading");
    assert.deepEqual(await stageStates(page), ["waiting", "waiting", "waiting", "waiting"]);
    assert.equal(await text(page, "#trip-from"), "Sahadevkhunta");
    assert.equal(await text(page, "#trip-to"), `Calangute ${ODD}`);
    assert((await text(page, "#trip-when")).endsWith("2 people"));
    assert.deepEqual(await page.locator("#progress-view [aria-live], #progress-view [role=status]")
        .evaluateAll(nodes => nodes.map(node => node.id)), ["stage-said"]);
    assert.equal(await page.locator(".trip-track").getAttribute("aria-hidden"), "true");

    stream.send(event("queue", "queue", "running", {ahead: 1}));
    await page.getByText("Waiting for a free place.", {exact: true}).first().waitFor();
    assert.deepEqual(await stageStates(page), ["waiting", "waiting", "waiting", "waiting"]);
    stream.send(event("queue", "queue", "done"), event("r", "road", "running"));
    await stageIs(page, "road", "active");
    assert.equal(await text(page, "#progress-hint"), "This can take up to a minute.");
    assert.equal((await notes(page))[0], "Measuring the road");
    await lookAtCard(page, "start", heights);

    stream.send(event("r", "road", "done", {rough: false}), event("p1", "paths", "running"));
    await stageIs(page, "paths", "active");
    assert.equal((await notes(page))[0], "Road measured");
    stream.send(event("p1", "paths", "done"),
        asked("a", "train", "Balasore", "Bhubaneswar"), asked("b", "flight", LONG, "Goa Dabolim Airport"),
        event("x", "provider", "running", {start: "no", end: "no"}), event("y", "mystery", "failed"),
        event("z", "compare", "done", {}, {parent: "a"}));
    await resultIs(page, 1, "checking");
    assert.deepEqual(await checkLines(page),
        [["Balasore to Bhubaneswar", "checking"], [`${LONG} to Goa Dabolim Airport`, "checking"]]);
    // Routes and searches take turns, so neither is ticked yet, and the unknown frames changed nothing.
    assert.deepEqual(await stageStates(page), ["done", "active", "active", "waiting"]);
    assert.equal(await page.getAttribute("#trip-vehicle", "data-mode"), "flight");

    stream.send(event("b", "flight", "done", {found: 0}));
    await resultIs(page, 1, "None found");
    assert.equal(await page.getAttribute("#trip-vehicle", "data-mode"), "train");
    stream.send(event("a", "train", "done", {found: 30}), event("p2", "paths", "running"), event("p2", "paths", "done"),
        asked("c", "flight", "Goa Dabolim Airport", "Kempegowda International Airport"),
        asked("d", "train", `Cuttack ${ODD}`, "Visakhapatnam Junction", day(31)),
        asked("e", "train", "Vijayawada Junction", "Vasco Da Gama"));
    await resultIs(page, 3, "checking");
    assert.equal(await page.locator("#checks li").count(), 4, "only the newest four");
    await lookAtCard(page, "middle", heights);

    stream.send(event("c", "flight", "failed", {reason: "the free limit for flight searches is reached"}),
        event("d", "train", "done", {found: 3}), event("e", "train", "skipped"));
    await resultIs(page, 3, "Not checked");
    const lines = await checkLines(page);
    assert.deepEqual(lines.map(line => line[0]), [`${LONG} to Goa Dabolim Airport`,
        "Goa Dabolim Airport to Kempegowda International Airport", `Cuttack ${ODD} to Visakhapatnam Junction`,
        "Vijayawada Junction to Vasco Da Gama"]);
    assert.deepEqual(lines.map(line => line[1].split(" · ")[0]),
        ["None found", "The free limit for flight searches is reached", "3 found", "Not checked"]);
    assert(/^3 found · \d{1,2} \w{3}/.test(lines[2][1]) && !lines[0][1].includes("·"), "the day only when it differs");
    assert.equal(await page.locator("#progress-view b").count(), 0);

    stream.send(event("j", "compare", "running"));
    await stageIs(page, "compare", "active");
    assert.deepEqual(await stageStates(page), ["done", "done", "done", "active"]);
    assert.equal((await notes(page))[2], "4 searches made");
    await lookAtCard(page, "near-end", heights);
    assert.deepEqual(await page.evaluate(() => window.said), ["Waiting for a free place.",
        "Roads: Measuring the road", "Possible routes: Looking for good routes",
        "Live trains and flights: Seeing what runs that day", "Comparing prices: Joining up the routes"]);
    assert.equal(await page.evaluate(() => document.getAnimations().length), 0, "nothing moves");
    // One failed search does not fail the run.
    stream.send(event("j", "compare", "done"),
        {type: "result", response: {...prepared.result, missing: ["Flights could not be checked."]}});
    stream.end();
    await heading(page, "Your routes");

    // A failure: what was running stops, a failed search keeps its reason.
    stream = handFed();
    await page.getByRole("button", {name: "Edit form"}).click();
    await page.click("#find");
    await stream.ready;
    await heading(page, "Finding your routes");
    assert.equal(await page.locator("#checks li").count(), 0, "a new search starts clean");
    stream.send(event("r", "road", "running"), event("r", "road", "done", {rough: true}), event("p", "paths", "running"),
        asked("a", "train", "Balasore", "Bhubaneswar"), asked("b", "flight", LONG, "Goa Dabolim Airport"),
        event("a", "train", "failed", {reason: "the train service did not answer"}));
    await resultIs(page, 0, "The train service");
    assert.equal((await notes(page))[0], "Road roughly estimated");
    stream.drop();
    await heading(page, "We couldn't finish your search");
    assert.deepEqual(await stageStates(page), ["done", "stopped", "stopped", "waiting"]);
    assert.deepEqual((await checkLines(page)).map(line => line[1]), ["The train service did not answer", "Stopped"]);
    assert.equal(await text(page, "#progress-hint"), "Search stopped.");
    await lookAtCard(page, "failed", heights);

    // Try again clears the card. Refused before any step, nothing is marked as stopped.
    stream = handFed();
    await page.getByRole("button", {name: "Try again"}).click();
    await stream.ready;
    await heading(page, "Finding your routes");
    assert.deepEqual(await stageStates(page), ["waiting", "waiting", "waiting", "waiting"]);
    assert.equal(await page.locator("#checks li").count(), 0);
    assert.equal(await page.locator("#stages .stage-mark").count(), 4);
    assert.equal(await page.locator("#run-problem .notice").count(), 0);
    stream.send({type: "error", code: 429, detail: "Too many searches.", retry_after: "30"});
    stream.end();
    await page.getByText("Too many searches. Try again in 30 seconds.").waitFor();
    assert.deepEqual(await stageStates(page), ["waiting", "waiting", "waiting", "waiting"]);

    // A run with no live search.
    stream = handFed();
    await page.getByRole("button", {name: "Try again"}).click();
    await stream.ready;
    stream.send(event("r", "road", "running"), event("r", "road", "done"), event("p", "paths", "running"),
        event("j", "compare", "running"));
    await stageIs(page, "compare", "active");
    assert.equal((await notes(page))[2], "Nothing to check");
    stream.drop();
    await heading(page, "We couldn't finish your search");
    next.places = null;
    assert.deepEqual(errors, []);
    await page.context().close();

    // With motion allowed: the vehicle glides, and takes its new shape between two trips.
    const context = await browser.newContext({reducedMotion: "no-preference"});
    const moving = await context.newPage();
    next.places = body => [200, [body.text === "start" ? from : to]];
    await moving.goto(origin + "/travel");
    stream = handFed();
    await fill(moving, "start", "goal");
    await moving.click("#find");
    await stream.ready;
    stream.send(asked("a", "train", "Balasore", "Bhubaneswar"));
    await resultIs(moving, 0, "checking");
    assert(await moving.evaluate(() => document.querySelector(".trip-runner").getAnimations().length) === 1);
    assert.equal(await moving.getAttribute("#trip-vehicle", "data-mode"), "cab", "not in the middle of a trip");
    await moving.locator('#trip-vehicle[data-mode="train"]').waitFor({timeout: 8000});
    stream.drop();
    await moving.getByRole("button", {name: "Try again"}).waitFor();
    assert.equal(await moving.evaluate(() => document.querySelector(".trip-runner").getAnimations()[0].playState),
        "paused");
    next.places = null;
    await context.close();
}

// ---- Part 2: the real app with invented places ---------------------------------------------

function startSite() {
    const site = spawn(python, ["-B", "-W", "ignore", "-m", "evaluation.plan_site", "--script", "--port", "0"],
        {cwd: root, env, windowsHide: true});
    let output = "";
    site.stderr.on("data", data => process.stderr.write(data));
    const ready = new Promise((resolve, reject) => {
        site.stdout.on("data", data => {
            output += data;
            const match = output.match(/http:\/\/127\.0\.0\.1:(\d+)\/travel/);
            if (match) resolve(Number(match[1]));
        });
        site.once("error", reject);
        site.once("exit", () => reject(new Error("The simulated site stopped")));
    });
    return {site, ready};
}

async function search(page, from, to) {
    if (await page.isHidden("#form-view")) await page.getByRole("button", {name: "Edit form"}).click();
    await fill(page, from, to);
    await page.click("#find");
}

async function realServer(browser) {
    const {site, ready} = startSite();
    try {
        const origin = "http://127.0.0.1:" + await ready, errors = [];
        const page = await watch(browser, errors);
        page.setDefaultTimeout(30000);
        await page.goto(origin);
        await page.locator(".plan-ways").getByRole("link", {name: "Route planner"}).click();
        await heading(page, "Route planner");
        await page.getByText("This is a practice page.", {exact: false}).waitFor();
        await everyLayout(page, "form");

        // A full run: cheapest first, as received.
        await page.click('[aria-label="One adult more"]');
        await search(page, "Sample City", "Testpur");
        await heading(page, "Your routes");
        const count = await cards(page).count();
        assert(count >= 3 && count <= 5, "cards " + count);
        const body = await text(page, "#results-body");
        assert(body.includes("From Sample City, Central District, Practice State to Testpur"), body);
        assert(body.includes("2 people"));
        for (const word of ["Cheapest", "Fastest", "Train", "Flight", "total time"]) assert(body.includes(word), word);
        assert(/about ₹[\d,]+( to ₹[\d,]+)?/.test(body));
        const prices = (await page.locator("#results-body article .price").allInnerTexts())
            .map(price => Number(price.split("₹").at(-1).replaceAll(",", "")));
        assert.deepEqual(prices, [...prices].sort((a, b) => a - b));
        assert.equal(await page.locator("#stages > li.done").count(), 4);
        assert(await page.locator("#checks li.done").count() >= 1);
        await everyLayout(page, "results");
        await openAllSteps(page);
        const steps = await text(page, "#results-body");
        for (const word of ["Hide steps", "Wait ", " km", "See the road on Google Maps"]) assert(steps.includes(word), word);
        await everyLayout(page, "open-steps");
        await nothingKept(page, "Sample City", "Testpur");

        // Edit form keeps what was typed.
        await page.getByRole("button", {name: "Edit form"}).click();
        assert.equal(await page.inputValue("#from"), "Sample City");
        assert.equal(await page.inputValue("#adults"), "2");

        // Namesakes.
        await search(page, "Sample City", "Rampura");
        await heading(page, "Which one do you mean?");
        assert.equal(await page.locator("#choose-body [role=group]").count(), 1);
        assert.equal(await page.locator("#choose-body button").count(), 3);
        await page.getByRole("button", {name: /East District/}).click();
        await page.locator("#results-view:not([hidden])").waitFor();
        assert((await text(page, "#results-body")).includes("to Rampura, East District"));

        // A hill town without its own station.
        await search(page, "Sample City", "Hillview");
        await heading(page, "Your routes");
        await openAllSteps(page);
        assert((await text(page, "#results-body")).includes("Foothill"));
        await everyLayout(page, "hill-town");

        // The train service fails.
        await search(page, "Sample City", "Brokenpur");
        await page.locator("#results-view:not([hidden])").waitFor();
        assert((await text(page, "#results-body .missing")).includes("Trains could not be checked"));
        if (await cards(page).count()) {
            assert((await page.locator(".missing").boundingBox()).y < (await cards(page).first().boundingBox()).y);
        }
        await everyLayout(page, "train-failed");

        // Nothing found.
        await page.getByRole("button", {name: "Edit form"}).click();
        await page.click("#more-options summary");
        await page.fill("#max_price", "1");
        await search(page, "Sample City", "Testpur");
        await heading(page, "No route found");
        assert.equal(await cards(page).count(), 0);
        const nothing = await text(page, "#results-body");
        assert(nothing.includes("over your maximum price") && nothing.includes("raise your maximum price"), nothing);
        await everyLayout(page, "nothing");

        // The server's own field errors.
        await page.getByRole("button", {name: "Edit form"}).click();
        await page.fill("#max_price", "");
        await page.fill("#date", day(-3));
        await page.click("#find");
        await page.locator("#date-error").waitFor();
        assert((await text(page, "#date-error")).includes("already passed"));
        await page.fill("#date", day(30));
        await page.fill("#adults", "9");
        await page.click('[aria-label="One child more"]');
        await page.fill("#child_age_0", "6");
        await page.click("#find");
        await page.locator("#child_count-error").waitFor();
        assert((await text(page, "#child_count-error")).includes("up to 9 people"));
        await page.click('[aria-label="One adult fewer"]');
        assert.equal(await page.locator("#child_count-error").count(), 0);

        // The order of the parts of a date box follows the computer's language, so ask the browser first.
        await page.goto(origin + "/travel");
        await page.focus("#date");
        await page.keyboard.type("01022030");
        const monthFirst = await page.inputValue("#date") === "2030-01-02";

        // Keyboard only, from a fresh page.
        await page.goto(origin + "/travel");
        const tabTo = async selector => {
            for (let i = 0; i < 60; i++) {
                if (await page.evaluate(value => document.activeElement.matches(value), selector)) return;
                await page.keyboard.press("Tab");
            }
            assert.fail("Tab never reached " + selector);
        };
        await tabTo("#from");
        await page.keyboard.type("Sample City");
        await tabTo("#to");
        await page.keyboard.type("Rampura");
        await tabTo("#date");
        const [year, month, date] = day(30).split("-");
        await page.keyboard.type(monthFirst ? month + date + year : date + month + year);
        assert.equal(await page.inputValue("#date"), day(30));
        await tabTo("#find");
        await page.keyboard.press("Enter");
        await heading(page, "Which one do you mean?");
        assert.equal(await focused(page), "choose-heading");
        await tabTo("#choose-body button");
        await page.keyboard.press("Enter");
        await page.locator("#results-view:not([hidden])").waitFor();
        assert.equal(await focused(page), "results-heading");
        await tabTo("#results-body summary");
        await page.keyboard.press("Enter");
        await page.locator("#results-body details[open]").waitFor();
        await nothingKept(page, "Sample City", "Rampura");
        assert.deepEqual(errors, []);
    } finally {
        site.kill();
    }
}

async function run() {
    if (shots) fs.mkdirSync(shots, {recursive: true});
    await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
    const browser = await chromium.launch({channel: process.env.BROWSER_CHANNEL || "chrome"});
    try {
        await changingRoutes(browser, "http://127.0.0.1:" + server.address().port);
        console.log("Routes with changes passed.");
        prepared = prepare();
        await preparedAnswers(browser, "http://127.0.0.1:" + server.address().port);
        await progressCard(browser, "http://127.0.0.1:" + server.address().port);
        console.log("Progress card passed.");
        await realServer(browser);
        console.log("Travel page passed: field errors, choosing places, progress, failures, every answer kind, " +
            "safe text, nothing kept, keyboard, account headers, three widths in both themes and the real app.");
    } finally {
        await browser.close();
        server.closeAllConnections();
        server.close();
    }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
