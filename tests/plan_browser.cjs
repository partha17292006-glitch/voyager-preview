// The Plan My Trip page: first against prepared answers, then against the real app on simulated searches.
// PLAN_SHOTS=<folder> also saves screenshots there.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const { spawn, execFileSync, spawnSync } = require("node:child_process");
const http = require("node:http");
const path = require("node:path");
const fs = require("node:fs");

const root = path.resolve(__dirname, "..");
const python = process.env.PYTHON || path.join(root, "venv", "Scripts", "python.exe");
const env = {...process.env, PYTHON_DOTENV_DISABLED: "1", PYTHONUTF8: "1", LANGSMITH_TRACING: "false",
    GROQ_API_KEY: "", SERP_API_KEY: "", OPENAI_API_KEY: "", ORS_API_KEY: "", TAVILY_API_KEY: ""};
const shots = process.env.PLAN_SHOTS;
const HOSTILE = '<img src=x onerror="window.hacked=1">';
const HOSTILE_WHY = '<img src=x onerror="window.hacked=1"> & <b>not bold</b>';
const CSP = "default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; " +
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'";

// Every prepared answer comes from the real models and workflow, so it cannot drift from the server.
const PREPARE = String.raw`
import json, os, sys
from datetime import date, timedelta
from uuid import uuid4
os.environ["VOYAGER_PROVIDER"] = "openai"
from evaluation.plan_fixtures import PlanProvider, Script, simulated
from trip_agent.form import check_form, limit_minor, rupees
from trip_agent.graph import run_plan
from trip_agent.models import Money, PlanForm, PlanRequest, WishResult
from trip_agent.search import Cache
sys.path.insert(0, "tests")
from test_trip_pdf import sample_card

TODAY = date(2026, 12, 24)
BASE = dict(origin="Delhi", destination="Jaipur", leave=date(2027, 1, 10), back=date(2027, 1, 14), adults=2)

def form(**changes):
    return PlanForm(**BASE | changes)

def run(trip, script=None, fail=None, emit=None):
    with simulated(PlanProvider(fail)):
        request = PlanRequest(run_id=uuid4(), form=trip)
        return run_plan(script or Script(), Cache(), request, TODAY, emit)

cheapest = min(card.trip.high_minor for card in run(form()).plans)
steps = []
trip = form(total=Money(amount=cheapest // 100 + 1, percent=20), hotel=Money(amount=3500, percent=50), flights=Money(amount=30000),
            interests="old forts, shopping, quiet")
def record(into):
    return lambda event: into.append({k: v for k, v in event.items() if k != "at"})

plans = run(trip, emit=record(steps))
failed_steps = []
first, second = plans.plans[:2]
first.wishes = [WishResult(text="Old forts", status="met", quote="Amber Fort"),
                WishResult(text="Shopping", status="not_met"), WishResult(text="Quiet", status="cannot_confirm")]
second.title = second.summary = ${JSON.stringify(HOSTILE)}
second.trip.hotel.source_url = "javascript:window.hacked=1"
second.trip.hotel.title = ${JSON.stringify(HOSTILE)}

with simulated():
    bad = check_form(form(origin="London", destination="Dubai", destination_airport="DXB", leave=date(2026, 1, 1),
                          total=Money(amount=500000), child_ages=[1]), TODAY)
    abroad = check_form(form(destination="Dubai", destination_airport="DXB", total=Money(amount=500000)), TODAY)
    good = check_form(form(adults=5, total=Money(amount=15000 * 10, percent=5), flights=Money(amount=200000)), TODAY)

limits = [(amount, basis, percent, adults, children, rupees(limit_minor(
              Money(amount=amount, basis=basis, percent=percent), adults + children)))
          for amount, basis, percent, adults, children in (
              (15000, "group", 5, 2, 0), (15000, "person", 7, 2, 1), (101, "group", 7, 1, 0),
              (3333, "person", 33, 4, 2), (100000000, "person", 100, 9, 0), (12500, "group", 0, 1, 0))]

# Until the workflow writes days, the plans get hand-made ones.
plans.plans = [card if card.days else sample_card(card) for card in plans.plans]
# Days of every shape, whatever the workflow writes: five days and a long trip.
daily = plans.model_copy(update={"plans": [sample_card(plans.plans[0], hostile=True), *plans.plans[1:]]})
long = plans.model_copy(update={"plans": [sample_card(plans.plans[0], 10)]})
for card in daily.plans[:1] + long.plans:
    card.days[0].made_by = "ai"

answers = dict(
    plans=plans, nothing=run(form(total=Money(amount=12000))), searchFailed=run(form(), fail="flight"),
    aiFailed=run(form(), Script(*["not json"] * 8), emit=record(failed_steps)), checkForm=run(form(leave=date(2026, 1, 1))),
    bad=bad, abroad=abroad, good=good, daily=daily, long=long)
assert [answers[k].status for k in ("plans", "nothing", "searchFailed", "aiFailed", "checkForm")] == [
    "plans", "nothing_fits", "search_failed", "ai_failed", "check_form"]
assert any(card.uses_extra for card in plans.plans)
sys.stdout.write(json.dumps({k: v.model_dump(mode="json") for k, v in answers.items()} | {"steps": steps, "failedSteps": failed_steps, "limits": limits}))
`;

const prepared = JSON.parse(execFileSync(python, ["-B", "-W", "ignore", "-"],
    {cwd: root, env, input: PREPARE, maxBuffer: 2e7, windowsHide: true}).toString("utf8"));

// ---- A stand-in server that can stream slowly, cut a connection and refuse requests ----------

const next = {check: null, stream: null, saved: null};
const seen = [];
const types = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".woff2": "font/woff2",
               ".webp": "image/webp", ".png": "image/png"};

function json(res, status, body, headers = {}) {
    res.writeHead(status, {"Content-Type": "application/json", ...headers});
    res.end(JSON.stringify(body));
}

const server = http.createServer((req, res) => {
    let text = "";
    req.on("data", part => text += part);
    req.on("end", () => {
        const url = new URL(req.url, "http://localhost");
        const body = text ? JSON.parse(text) : undefined;
        if (req.method === "POST" || url.pathname.startsWith("/plan/")) {
            seen.push({path: url.pathname, body, headers: req.headers});
        }
        if (url.pathname === "/plan") {
            let page = fs.readFileSync(path.join(root, "web/plan.html"), "utf8");
            if (url.searchParams.has("account")) {
                page = page.replace('<html lang="en">', '<html lang="en" data-account="account-1">');
            }
            res.writeHead(200, {"Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": CSP});
            return res.end(page);
        }
        if (url.pathname === "/plan/check") return json(res, ...(next.check || [200, prepared.good]));
        if (url.pathname === "/plan/stream") return next.stream(res, body);
        if (url.pathname === "/plan/saved") {
            return json(res, 200, next.saved
                ? [{run: "saved-run", created: 1798100000000, title: "Delhi to Jaipur, 10 to 14 Jan 2027"}] : []);
        }
        if (url.pathname === "/plan/saved/saved-run") return json(res, 200, next.saved);
        if (url.pathname === "/plan/pdf") {
            res.writeHead(200, {"Content-Type": "application/pdf"});
            return res.end("%PDF-1.4 test");
        }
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

/** Send the real progress events and then the given answer. */
const answer = (response, steps = prepared.steps) => (res, body) => {
    begin(res, body.run_id);
    for (const step of steps) line(res, body.run_id, step);
    line(res, body.run_id, {type: "result", response: {...response, run_id: body.run_id}});
    res.end();
};

const failWith = (code, detail, retry) => (res, body) => {
    begin(res, body.run_id);
    line(res, body.run_id, {type: "error", code, detail, retry_after: retry});
    res.end();
};

const streams = () => seen.filter(request => request.path === "/plan/stream");

// ---- Checks used on both servers ------------------------------------------------------------

/** No sideways scrolling, controls large enough to touch and text readable against its background. */
async function checkLayout(page, where) {
    const found = await page.evaluate(() => {
        const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== "hidden"
            && !el.closest(".visually-hidden") && (!el.closest("details:not([open])") || el.closest("summary"));
        const small = [...document.querySelectorAll("main button, header button, header a, main input, main select, " +
            "main textarea, main summary, main a")].filter(visible).filter(el => {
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
            && [...el.childNodes].some(node => node.nodeType === 3 && node.textContent.trim())).map(el => {
            const [a, b] = [light(rgba(getComputedStyle(el).color)), light(background(el))];
            return {text: el.textContent.trim().slice(0, 40), ratio: (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)};
        }).filter(item => item.ratio < 4.5);
        return {wide: document.documentElement.scrollWidth - innerWidth, small, faint};
    });
    assert.deepEqual(found, {wide: found.wide <= 0 ? found.wide : 0, small: [], faint: []}, where);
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
    const context = await browser.newContext({viewport: {width: 1280, height: 900}, reducedMotion: "reduce",
        acceptDownloads: true});
    const page = await context.newPage();
    page.setDefaultTimeout(6000);
    page.on("pageerror", error => errors.push(error.message));
    page.on("console", message => {
        if (/Content Security Policy/i.test(message.text())) errors.push(message.text());
    });
    return page;
}

const heading = (page, text) => page.getByRole("heading", {name: text, exact: true}).waitFor();
const text = (page, selector) => page.locator(selector).innerText();
const focused = page => page.evaluate(() => document.activeElement.id);
const day = offset => new Date(Date.now() + offset * 86400000).toISOString().slice(0, 10);

async function fillTrip(page, leave, back) {
    await page.fill("#origin", "Delhi");
    await page.fill("#destination", "Jaipur");
    await page.fill("#leave", leave);
    await page.fill("#back", back);
    await page.fill("#adults", "2");
}

/** Open a closed part of the form, if it is not open already. */
async function openPart(page, id) {
    if (await page.getAttribute("#" + id, "open") === null) await page.click(`#${id} > summary`);
}

async function toConfirm(page) {
    await page.click("#check");
    await heading(page, "Check before we search");
}

// ---- Part 1: prepared answers ---------------------------------------------------------------

async function preparedAnswers(browser, origin) {
    const errors = [];
    const page = await watch(browser, errors);
    await page.goto(origin + "/plan");
    assert.equal(await page.getAttribute(".back-link", "href"), "/");
    assert(await page.isVisible(".plan-guide .guide-steps"));
    assert(await page.evaluate(() => document.querySelector(".plan-guide").getBoundingClientRect().left >
        document.querySelector(".search-card").getBoundingClientRect().right));
    assert(!/run_id|_minor|fingerprint|nothing_fits/.test(await text(page, "body")));
    await page.getByText("Every plan will follow the preferences you set. Leave anything else blank.").waitFor();

    // Empty compulsory boxes are caught here, beside each box, without a request.
    await page.fill("#adults", "");
    await page.click("#check");
    for (const id of ["origin", "destination", "leave", "back", "adults"]) {
        assert.equal(await page.getAttribute("#" + id, "aria-invalid"), "true", id);
        assert((await page.getAttribute("#" + id, "aria-describedby")).includes(id + "-error"));
        assert(await page.isVisible(`#${id}-error`));
    }
    assert.equal(await focused(page), "origin");
    assert.equal(seen.filter(request => request.path === "/plan/check").length, 0);
    await page.fill("#origin", "Delhi");
    assert.equal(await page.locator("#origin-error").count(), 0);

    // The limit shown while typing is the one the server will use.
    for (const [amount, basis, percent, adults, children, expected] of prepared.limits) {
        await page.fill("#adults", String(adults));
        await page.selectOption("#child_count", String(children));
        await page.fill("#total_amount", String(amount));
        await page.selectOption("#total_basis", basis);
        const listed = [0, 5, 10, 15, 20].includes(percent);
        await page.selectOption("#total_flex", listed ? String(percent) : "own");
        if (!listed) await page.fill("#total_percent", String(percent));
        assert.equal(await text(page, "#total_limit"), "Never above " + expected);
    }
    assert.equal(await page.locator("#child-ages input").count(), 0);
    await page.fill("#total_amount", "");
    assert.equal(await text(page, "#total_limit"), "");

    // The bottom bar and the closed parts say what has been filled in, and never read an option as a limit.
    await page.selectOption("#total_flex", "10");
    assert((await text(page, "#trip-line")).includes("Total: No limit set"));
    await page.selectOption("#total_flex", "0");
    await page.selectOption("#total_basis", "group");

    // Errors from the server go beside their boxes and nothing typed is lost.
    await fillTrip(page, "2027-01-10", "2027-01-14");
    await page.selectOption("#child_count", "1");
    await page.fill("#child_age_0", "1");
    await page.fill("#total_amount", "500000");
    for (const id of ["part-flights", "part-stay", "part-wishes", "budget-parts"]) {
        assert.equal(await page.getAttribute("#" + id, "open"), null, id);
    }
    await openPart(page, "part-wishes");
    await page.fill("#notes", "Somewhere quiet");
    await openPart(page, "part-stay");
    await page.check('[value="pool"]');
    next.check = [200, prepared.bad];
    await page.click("#check");
    await page.waitForSelector("#origin-error");
    for (const [key, id] of Object.entries({origin: "origin", leave: "leave", child_ages: "child_count"})) {
        assert.equal(await text(page, `#${id}-error`), prepared.bad.errors[key]);
    }
    assert.equal(await focused(page), "origin");
    assert(await page.isVisible("#origin_airport"));
    assert.equal(await page.inputValue("#notes"), "Somewhere quiet");
    assert.deepEqual(seen.at(-1).body.child_ages, [1]);
    await everyLayout(page, "errors");
    // Correcting the box a message is about removes it, even when it sits on another box.
    await page.fill("#child_age_0", "2");
    assert.equal(await page.locator("#child_count-error").count(), 0);
    await page.fill("#origin_airport", "DEL");
    assert.equal(await page.locator("#origin-error").count(), 0);
    await page.fill("#origin_airport", "");
    next.check = [200, prepared.abroad];
    await page.click("#check");
    await page.waitForSelector("#daily_spend-error");
    assert.equal(await focused(page), "daily_spend");
    assert.equal(await page.getAttribute("#budget-parts", "open"), "");
    assert((await page.getAttribute("#daily_spend", "aria-describedby")).includes("spend-help"));
    next.check = [422, {detail: [{loc: ["body", "total", "amount"], msg: "too big"}]}];
    await page.click("#check");
    await page.waitForSelector("#total_amount-error");
    await page.selectOption("#child_count", "0");

    // A reload keeps the form.
    await page.reload();
    assert.equal(await page.inputValue("#notes"), "Somewhere quiet");
    assert(await page.isChecked('[value="pool"]'));
    assert.equal(await page.getAttribute("#part-stay", "open"), "");
    assert.equal(await page.getAttribute("#part-wishes", "open"), "");
    assert.equal(await page.getAttribute("#part-flights", "open"), null);
    assert.equal(await text(page, "#trip-line"),
        "Delhi to Jaipur · 10 to 14 Jan · 2 adults · Total never above ₹500,000");
    assert.equal(await text(page, "#stay-line"), "Pool");
    assert.equal(await text(page, "#wishes-line"), "Your own note");
    assert.equal(await text(page, "#flights-line"), "Any flight");
    await page.uncheck('[value="pool"]');
    assert.equal(await text(page, "#stay-line"), "Any place");
    await everyLayout(page, "form");

    // Only filled boxes are sent. Confirmation shows airports, warnings and limits, and searches nothing.
    next.check = null;
    await page.click("#airports > summary");
    await page.fill("#origin_airport", "del");
    await toConfirm(page);
    assert.deepEqual(seen.filter(r => r.path === "/plan/check").at(-1).body, {
        origin: "Delhi", destination: "Jaipur", leave: "2027-01-10", back: "2027-01-14", adults: 2,
        origin_airport: "DEL", total: {amount: 500000, basis: "group", percent: 0}, notes: "Somewhere quiet",
        nonstop: false, facilities: [], pace: "balanced"});
    const confirmation = await text(page, "#confirm-view");
    for (const part of [prepared.good.route.origin_name, "(JAI)", "Never above ₹157,500", "5 to 7",
                        ...prepared.good.warnings]) assert(confirmation.includes(part), part);
    assert.equal(streams().length, 0);
    assert(!await page.isVisible(".plan-guide"));
    await everyLayout(page, "confirm");
    await page.locator("#confirm-view .edit").click();
    assert.equal(await page.inputValue("#notes"), "Somewhere quiet");
    await toConfirm(page);

    // A dropped connection keeps the form, and trying again reuses the same request.
    next.stream = (res, body) => {
        begin(res, body.run_id);
        line(res, body.run_id, prepared.steps[0]);
        setTimeout(() => res.destroy(), 100);
    };
    await page.click("#start");
    await page.getByText("The connection dropped.", {exact: false}).waitFor();
    assert.equal(await page.locator("#steps li.stopped").count(), 1);
    assert.deepEqual(seen.at(-1).headers.authorization.split(" ")[0], "Bearer");

    let release;
    next.stream = (res, body) => {
        begin(res, body.run_id);
        line(res, body.run_id, prepared.steps[0]);
        line(res, body.run_id, {type: "step", node: "inner", parent: "outer", title: "Model request",
            status: "running"});
        release = () => answer(prepared.plans)({writeHead() {}, write: part => res.write(part),
            end: () => res.end()}, body);
    };
    await page.locator("#run-problem .retry").dblclick();
    await page.waitForSelector("#steps li.running");
    assert.equal(await page.locator("#run-problem .retry").count(), 0);
    assert.equal(await page.getAttribute("#steps", "aria-live"), "polite");
    assert.equal(await page.locator("#steps li").count(), 1);
    await page.waitForFunction(() => /0:0[1-9]/.test(document.getElementById("elapsed").textContent));
    await everyLayout(page, "progress");
    release();
    await heading(page, "Your plans");
    assert.equal(streams().length, 2);
    assert.equal(streams()[1].body.run_id, streams()[0].body.run_id);
    assert.deepEqual(streams()[1].body.form, streams()[0].body.form);

    // The plans: best first, costs, limits, wishes, flights, hotel, days, safe text and links.
    const cards = page.locator("#results-body article");
    assert.equal(await cards.count(), prepared.plans.plans.length);
    assert.equal(await cards.first().locator(".base-badge").innerText(), "Best plan");
    assert.equal(await page.locator("#results-body .base-badge").count(), 1);
    assert((await text(page, "#results-body")).includes(prepared.plans.reason));
    const [best, second] = prepared.plans.plans;
    const first = await cards.first().innerText();
    for (const part of ["Old forts", "Met", "Not met", "Can't confirm", "Amber Fort", "Your budget", "Never above",
                        "Going: " + best.out_airline, "Coming back: " + best.back_airline, "Nonstop", best.trip.hotel.title,
                        "Day by day", best.days[0].title, "Two one-way fares", ...best.better, ...best.worse]) {
        assert(first.includes(part), part);
    }
    for (const number of best.trip.flight.numbers) assert(first.includes(number), number);
    const over = prepared.plans.plans.find(card => card.uses_extra);
    assert((await text(page, "#results-body")).includes("Extra used: ₹"));
    assert((await text(page, "#results-body")).includes(over.extra));
    assert((await cards.nth(1).innerText()).includes(HOSTILE));
    assert.equal(await page.locator("#results-body img").count(), 0);
    assert.equal(await page.evaluate(() => window.hacked), undefined);
    assert.equal(await page.locator('a[href^="javascript"]').count(), 0);
    assert.equal(await cards.nth(1).getByText("View hotel").count(), 0);
    const hotel = cards.first().getByText("View hotel");
    assert.equal(await hotel.getAttribute("target"), "_blank");
    assert((await hotel.getAttribute("rel")).includes("noopener"));
    assert(!/run_id|_minor|not_met|cannot_confirm/.test(await text(page, "body")));
    for (const stop of best.days.flatMap(day => day.stops)) assert(first.includes(stop.name), stop.name);
    assert.equal(await cards.first().locator("details.days-fold").count(), 0);
    assert.equal(await cards.nth(1).locator("details.days-fold:not([open])").count(), 1);
    await cards.nth(1).locator("details.days-fold > summary").click();
    assert((await cards.nth(1).innerText()).includes(second.days[0].title));
    await cards.nth(1).locator("details.full > summary").click();
    assert((await cards.nth(1).innerText()).includes(second.trip.hotel.title));
    await everyLayout(page, "results");

    const download = page.waitForEvent("download");
    await cards.first().getByRole("button", {name: "Download PDF"}).click();
    assert.equal((await download).suggestedFilename(), "Voyager-Plan-A.pdf");
    assert.equal(seen.at(-1).path, "/plan/pdf");
    const expectedPdf = structuredClone(best);
    delete expectedPdf.trip.hotel.media;
    delete expectedPdf.trip.place_media;
    for (const day of expectedPdf.days) for (const visit of day.stops) delete visit.media;
    assert.deepEqual(seen.at(-1).body, expectedPdf);

    // Once a trip is finished, starting again is a new request, with the same form or an edited one.
    next.stream = answer(prepared.plans);
    const lastId = () => streams().at(-1).body.run_id;
    async function again(change) {
        await page.getByRole("button", {name: "Edit form"}).last().click();
        if (change) await change();
        await toConfirm(page);
        await page.click("#start");
        await heading(page, "Your plans");
        return lastId();
    }
    const original = lastId();
    assert.notEqual(await again(), original);
    assert.notEqual(await again(() => page.fill("#notes", "Near the old town")), original);
    await page.getByRole("button", {name: "Edit form"}).last().click();

    // Each way a run can fail says what happened and keeps the form.
    const failures = [
        [(res) => json(res, 401, {detail: "Please sign in again."}), "You're signed out.", false],
        [(res) => json(res, 403, {detail: "Account changed."}), "Voyager needs to be reloaded.", false],
        [failWith(409, "This request ID was already used."), "already used for a different form", true],
        [failWith(429, "Voyager is busy.", "90"), "Voyager is busy. Try again in 2 minutes.", true],
        [(res) => json(res, 429, {detail: "Usage limit reached."}, {"Retry-After": "30"}),
            "Usage limit reached. Try again in 30 seconds.", true],
        [failWith(503, "Trip planning is not available just now."), "not available just now", true],
        [(res) => json(res, 500, {}), "Something went wrong", true],
        [(res, body) => { begin(res, body.run_id); res.end("{oops\n"); }, "We couldn't read the answer.", true],
        [(res, body) => { begin(res, body.run_id); res.end(); }, "The connection dropped.", true],
        [answer({status: "plans"}), "We couldn't read the answer.", true],
        [answer({...prepared.plans, plans: [{label: "A"}]}), "We couldn't read the answer.", true]
    ];
    for (const [stream, message, retry] of failures) {
        next.stream = stream;
        await toConfirm(page);
        await page.click("#start");
        await page.waitForSelector("#run-problem .problem");
        assert((await text(page, "#run-problem")).includes(message), message);
        assert.equal(await page.locator("#run-problem .retry").count(), retry ? 1 : 0, message);
        await page.locator("#run-problem .edit").click();
        assert.equal(await page.inputValue("#notes"), "Near the old town");
    }
    next.stream = failWith(409, "used");
    await toConfirm(page);
    await page.click("#start");
    await page.waitForSelector("#run-problem .retry");
    const refused = lastId();
    next.stream = answer(prepared.plans);
    await page.click("#run-problem .retry");
    await heading(page, "Your plans");
    assert.notEqual(lastId(), refused);
    await page.getByRole("button", {name: "Edit form"}).last().click();

    for (const [status, body, message] of [[503, {detail: "Account setup is pending."}, "Account setup is pending."],
                                           [401, {}, "You're signed out."]]) {
        next.check = [status, body];
        await page.click("#check");
        await page.waitForSelector("#check-problem:not([hidden])");
        assert((await text(page, "#check-problem")).includes(message));
    }
    next.check = null;

    // Answers without plans. A failed search or AI stays on the steps and says why.
    for (const name of ["nothing", "searchFailed", "aiFailed", "checkForm"]) {
        const response = prepared[name];
        const stops = name === "searchFailed" || name === "aiFailed";
        next.stream = answer(response, name === "aiFailed" ? prepared.failedSteps : prepared.steps);
        await toConfirm(page);
        await page.click("#start");
        if (stops) {
            await page.waitForSelector("#run-problem .retry");
            assert(await page.isVisible("#progress-view"), name);
            assert(!await page.isVisible("#results-view"), name);
            await heading(page, "We couldn't finish your plans");
            const reason = name === "aiFailed" ? "The AI could not suggest plans just now." : response.message;
            const said = await text(page, "#run-problem");
            for (const part of [reason, ...response.notes.filter(note => note.startsWith("Why it stopped:"))]) {
                assert(said.includes(part), part);
            }
            assert.equal(await page.locator("#steps li.running").count(), 0);
            if (name === "aiFailed") assert.equal(await page.locator("#steps li.failed").count(), 1);
            await everyLayout(page, name + "-stopped");
            await page.click(".found-button");
        }
        await page.waitForSelector("#results-view:not([hidden])");
        assert(await page.locator("#results-body details.steps-taken li").count() > 0, name);
        const body = await text(page, "#results-body");
        assert(body.includes(response.message), name);
        for (const sentence of response.change) assert(body.includes(sentence), sentence);
        assert.equal(await page.locator("#results-body .retry").count(), name === "nothing" ? 0 : 1, name);
        const lists = await page.locator("#results-body details.card").count();
        assert.equal(lists > 0, name === "searchFailed" || name === "aiFailed", name);
        if (lists) await page.locator("#results-body details.card > summary").first().click();
        await everyLayout(page, name);
        if (name !== "nothing") {
            const before = streams().length, id = lastId();
            await page.click("#results-body .retry");
            if (stops) await page.waitForSelector("#run-problem .retry");
            else await page.waitForSelector("#results-view:not([hidden])");
            assert.equal(streams().length, before + 1);
            assert.equal(lastId(), id);
            if (stops) await page.click(".found-button");
        }
        await page.locator("#results-body .edit").click();
        if (name === "checkForm") assert(await page.isVisible("#leave-error"));
    }

    // Saved plans open again.
    next.saved = structuredClone(prepared.plans);
    const saved = next.saved.plans[0];
    saved.trip.hotel.media.photos = [{thumbnail: "https://lh3.googleusercontent.com/test-hotel"}];
    const stop = saved.days.flatMap(d => d.stops).find(s => s.kind === "visit");
    stop.media = {photos: [{thumbnail: "https://lh3.googleusercontent.com/test-stop"}],
        maps_url: "https://example.org/stop"};
    await page.route("https://lh3.googleusercontent.com/**", route =>
        route.fulfill({path: path.join(root, "web/assets/places/agra.webp")}));
    await page.reload();
    await page.locator(".saved-plan").click();
    await heading(page, "Delhi to Jaipur, 10 to 14 Jan 2027");
    assert.equal(await cards.count(), prepared.plans.plans.length);
    assert.equal(await cards.first().locator(".stop-body .place-photo").count(), 1);
    assert.equal(await cards.first().locator(".stay-photo .place-photo").count(), 1);
    await cards.first().locator(".stop-body .place-photo").click();
    assert.equal(await page.innerText(".place-gallery h2"), stop.name);
    await page.keyboard.press("Escape");
    next.saved = null;

    // Stop waiting after 200 seconds, then offer the same request again.
    const slow = await watch(browser, errors);
    await slow.clock.install();
    await slow.goto(origin + "/plan");
    next.stream = (res, body) => begin(res, body.run_id);
    await fillTrip(slow, "2027-01-10", "2027-01-14");
    await toConfirm(slow);
    await slow.click("#start");
    await slow.clock.runFor(199000);
    assert.equal(await slow.locator("#run-problem .retry").count(), 0);
    await slow.clock.runFor(2000);
    await slow.getByText("we stopped waiting", {exact: false}).waitFor();
    const waited = lastId();
    next.stream = answer(prepared.plans);
    await slow.click("#run-problem .retry");
    await heading(slow, "Your plans");
    assert.equal(lastId(), waited);

    // With accounts the page sends the same headers as the chat, and works by keyboard.
    const member = await watch(browser, errors);
    await member.goto(origin + "/plan?account=1");
    await fillTrip(member, "2027-01-10", "2027-01-14");
    await member.focus("#adults");
    await member.keyboard.press("Enter");
    await heading(member, "Check before we search");
    assert.equal(await focused(member), "confirm-heading");
    await member.keyboard.press("Tab");
    assert.equal(await focused(member), "start");
    await member.keyboard.press("Enter");
    await heading(member, "Your plans");
    for (const request of [streams().at(-1), seen.filter(r => r.path === "/plan/check").at(-1)]) {
        assert.equal(request.headers["x-voyager"], "1");
        assert.equal(request.headers["x-voyager-account"], "account-1");
        assert.equal(request.headers.authorization, undefined);
    }
    assert.deepEqual(errors, []);
}

/** Full days: every part of a stop, long trips, plans saved earlier, and no sideways scroll anywhere. */
async function fullDays(browser, origin) {
    const errors = [];
    const page = await watch(browser, errors);
    const open = async (saved, pictured) => {
        next.saved = saved;
        await page.goto(origin + "/plan");
        await page.locator(".saved-plan").click();
        await page.waitForSelector("#results-body article");
        if (pictured) await everyLayout(page, pictured);
    };
    const best = () => page.locator("#results-body article").first();

    await open(prepared.daily);
    const days = best().locator("details.trip-day");
    assert.equal(await days.count(), 5);
    assert.equal(await best().locator("details.trip-day[open]").count(), 5);
    const all = await best().locator(".days").innerText();
    for (const part of ["Arrival day", "Full day", "Rest day", "Departure day", "Morning", "Lunch", "Afternoon",
                        "Evening", "Dinner", "for your group, without flights and hotel", "of travel by car",
                        "15 min by car from your hotel", "About 12 min by car from the last stop", "From Google:",
                        "Why for you:", "Hours that day:", "Ticket: free", "Ticket: ₹100 each, as listed",
                        "Ticket price not listed, we count ₹200 to ₹500 each", "Price as listed: ₹400–600",
                        "Lunch near your hotel, your choice", "14 min by car back to your hotel",
                        "A rest day: no sights are planned.", "Śrī Govind Dev Jī Mandir", HOSTILE_WHY,
                        "Leave for the airport by 17:20.", "Code wrote some of these days"]) {
        assert(all.toLowerCase().includes(part.toLowerCase()), part);
    }
    assert(!/undefined|NaN|\bnull\b|\u2014/.test(all));
    assert.equal(await page.locator("#results-body img").count(), 0);
    assert.equal(await page.evaluate(() => window.hacked), undefined);
    assert.equal(await best().locator(".made-note").count(), 1);
    // A day closes and opens again from the keyboard.
    const summary = days.first().locator("summary");
    await summary.focus();
    await page.keyboard.press("Enter");
    assert.equal(await days.first().getAttribute("open"), null);
    await page.keyboard.press("Space");
    assert.equal(await days.first().getAttribute("open"), "");
    await everyLayout(page, "days");

    // A night past midnight stays on its own day, in order, and is no free time.
    const late = structuredClone(prepared.daily);
    const night = late.plans[0].days[1], sight = night.stops.find(stop => stop.kind === "visit");
    night.stops = [{...sight, part: "morning", start: "10:00", end: "11:00", travel_minutes: 0},
        {...sight, part: "night", start: "22:15", end: "00:45", travel_minutes: 0},
        {...sight, part: "night", start: "01:00", end: "02:00", next_day: true, travel_minutes: 0}];
    await open(late, "days-night");
    const evening = await best().locator("details.trip-day").nth(1).innerText();
    for (const part of ["After dinner", "10:00 to 11:00\n", "22:15 to 00:45 (next day)", "01:00 to 02:00 (next day)",
                        "Free time, 11:00 to 22:15"]) {
        assert(evening.toLowerCase().includes(part.toLowerCase()), part);
    }
    assert.equal(evening.split("Free time").length, 2);

    await open(prepared.long);
    assert.equal(await best().locator("details.trip-day").count(), 10);
    assert.equal(await best().locator("details.trip-day[open]").count(), 10);
    await everyLayout(page, "days-ten");
    const month = structuredClone(prepared.long);
    const eleventh = structuredClone(month.plans[0].days.at(-1));
    month.plans[0].days.push({...eleventh, number: 11});
    await open(month, "days-long");
    assert.equal(await best().locator("details.trip-day[open]").count(), 1);
    for (const title of await best().locator(".day-title").all()) assert(await title.isVisible());
    await best().getByRole("button", {name: "Open all days"}).click();
    await page.waitForFunction(() => document.querySelectorAll("details.trip-day[open]").length === 11);
    await best().getByRole("button", {name: "Close all days"}).click();
    await page.waitForFunction(() => !document.querySelector("details.trip-day[open]"));

    // A plan saved before full days existed keeps the old layout.
    const old = JSON.parse(fs.readFileSync(path.join(root, "tests/data/plan_saved_v1.json"), "utf8"));
    old.plans = old.plans.map(card => ({...card, days: []}));
    await open(old, "saved-v1");
    assert.equal(await page.locator(".trip-day, .days-fold").count(), 0);
    assert((await best().innerText()).includes("Costs, flights, hotel and day plan"));
    assert((await best().locator(".day h5").count()) > 0);
    next.saved = null;
    assert.deepEqual(errors, []);
}

/** Money boxes take commas and ₹ but never fill themselves, and scrolling leaves number boxes alone. */
async function moneyAndWheel(browser, origin) {
    const errors = [];
    const page = await watch(browser, errors);
    await page.goto(origin + "/plan");
    await fillTrip(page, "2027-01-10", "2027-01-14");
    // Each direction is checked on its own, or a step up and a step down would cancel out.
    const scroll = async selector => {
        const before = await page.inputValue(selector);
        for (const delta of [-120, 120]) {
            await page.focus(selector);
            await page.hover(selector);
            await page.mouse.wheel(0, delta);
            await page.waitForTimeout(200);
            assert.equal(await page.inputValue(selector), before, selector + " after wheel " + delta);
        }
    };
    await page.click("#budget-parts > summary");
    await page.selectOption("#total_flex", "own");
    for (const id of ["total_amount", "flights_amount", "hotel_amount", "itinerary_amount", "daily_spend",
                      "total_percent"]) {
        assert.equal(await page.getAttribute("#" + id, "type"), "text", id);
        assert.equal(await page.getAttribute("#" + id, "inputmode"), "numeric", id);
        await page.press("#" + id, "ArrowUp");
        await scroll("#" + id);
        assert.equal(await page.inputValue("#" + id), "", id);
    }
    await scroll("#adults");
    await page.selectOption("#child_count", "1");
    await page.fill("#child_age_0", "5");
    await scroll("#child_age_0");
    await page.selectOption("#child_count", "0");
    await page.selectOption("#total_flex", "0");

    const checks = () => seen.filter(request => request.path === "/plan/check");
    const before = checks().length;
    for (const typed of ["12k", "12.5", "-5", "12,5", "0", "100000001", "₹"]) {
        await page.fill("#total_amount", typed);
        assert.equal(await text(page, "#total_limit"), "", typed);
        await page.click("#check");
        assert.equal(await text(page, "#total_amount-error"), "Enter a whole amount in rupees, up to 10 crore.", typed);
    }
    await page.fill("#total_amount", "");
    await page.fill("#hotel_amount", "12k");
    assert.equal(await text(page, "#budget-line"), "Hotel: check the amount");
    await page.fill("#hotel_amount", "15000");
    assert.equal(await text(page, "#budget-line"), "Hotel never above ₹15,000");
    await page.fill("#hotel_amount", "");
    assert.equal(await text(page, "#budget-line"), "No limit set");
    await page.fill("#daily_spend", "12k");
    await page.click("#check");
    await page.waitForSelector("#daily_spend-error");
    assert.equal(checks().length, before);

    await page.fill("#total_amount", "15,000");
    await page.fill("#flights_amount", "1,50,000");
    await page.fill("#hotel_amount", " ₹15,000 ");
    await page.fill("#itinerary_amount", "150 000");
    await page.fill("#daily_spend", "₹ 2,000");
    assert.equal(await text(page, "#flights_limit"), "Never above ₹150,000");
    await page.reload();
    assert.equal(await page.inputValue("#flights_amount"), "1,50,000");
    assert.equal(await page.inputValue("#daily_spend"), "₹ 2,000");
    assert.equal(await page.getAttribute("#budget-parts", "open"), "");
    await toConfirm(page);
    const sent = checks().at(-1).body;
    assert.deepEqual(["total", "flights", "hotel", "itinerary"].map(name => sent[name].amount),
        [15000, 150000, 15000, 150000]);
    assert.equal(sent.daily_spend, 2000);

    // What was removed has its own quieter heading. Plans saved before have no such list.
    const title = page.getByRole("heading", {name: "What we removed and why", exact: true});
    const {removed, ...old} = prepared.nothing;
    for (const [response, shown] of [[{...old, removed: ["Left out hotels: 9.", HOSTILE]}, 1],
                                     [{...old, removed: []}, 0], [old, 0]]) {
        next.stream = answer(response);
        await page.click("#start");
        await page.waitForSelector("#results-view:not([hidden])");
        assert.equal(await title.count(), shown);
        assert((await text(page, "#results-body")).includes(response.message));
        if (shown) {
            assert.deepEqual(await page.locator("#results-body .removed li").allInnerTexts(), response.removed);
            assert.equal(await page.locator("#results-body img").count(), 0);
            await everyLayout(page, "removed");
        }
        await page.locator("#results-body .edit").click();
        await toConfirm(page);
    }
    assert.deepEqual(errors, []);
}

/** The - and + buttons stop at the ends, show the right age boxes and are kept over a reload. */
async function steppers(browser, origin) {
    const errors = [];
    const page = await watch(browser, errors);
    await page.goto(origin + "/plan");
    // A place picked on the home page wins over an older form, whose other answers stay.
    await page.fill("#origin", "Delhi");
    await page.fill("#destination", "Jaipur");
    await page.evaluate(() => { document.getElementById("airports").open = true; });
    await page.fill("#destination_airport", "JAI");
    await page.goto("about:blank");
    await page.goto(origin + "/plan#to=" + encodeURIComponent("Goa <b>x</b>, India"));
    const filled = () => page.evaluate(() => ["origin", "destination", "destination_airport"]
        .map(id => document.getElementById(id).value).concat(location.hash));
    assert.deepEqual(await filled(), ["Delhi", "Goa <b>x</b>, India", "", ""]);
    await page.fill("#destination", "Goa");
    await page.reload();
    assert.deepEqual(await filled(), ["Delhi", "Goa", "", ""], "a reload keeps later edits");
    await page.evaluate(() => sessionStorage.clear());
    await page.goto("about:blank");
    await page.goto(origin + "/plan");
    const press = async (name, times = 1) => {
        for (let i = 0; i < times; i++) await page.getByRole("button", {name, exact: true}).click();
    };
    await press("One adult fewer");
    assert.equal(await page.inputValue("#adults"), "1");
    await press("One adult more", 10);
    assert.equal(await page.inputValue("#adults"), "9");
    assert.equal(await text(page, "#traveler-count"), "9 adults");
    await press("One adult fewer");
    await press("One child fewer");
    assert.equal(await page.inputValue("#child_count"), "0");
    await press("One child more", 10);
    assert.equal(await page.inputValue("#child_count"), "8");
    assert.equal(await page.locator("#child-ages input").count(), 8);
    await press("One child fewer", 6);
    assert.equal(await page.locator("#child-ages input").count(), 2);
    await page.reload();
    assert.equal(await page.inputValue("#adults"), "8");
    assert.equal(await page.inputValue("#child_count"), "2");
    assert.equal(await page.locator("#child-ages input").count(), 2);
    assert.deepEqual(errors, []);
}

/** On a phone the button is always in view, and a box reached by keyboard is never under the bar. */
async function bottomBar(browser, origin) {
    const errors = [];
    const page = await watch(browser, errors);
    await page.setViewportSize({width: 390, height: 844});
    await page.goto(origin + "/plan");
    assert(await page.evaluate(() => document.getElementById("check").getBoundingClientRect().bottom <= innerHeight));
    for (const id of ["airports", "budget-parts", "part-flights", "part-stay", "part-wishes"]) await openPart(page, id);
    await page.evaluate(() => scrollTo(0, 0));
    await page.focus("#origin");
    const covered = [];
    for (let i = 0; i < 80; i++) {
        const at = await page.evaluate(() => {
            const el = document.activeElement, bar = document.querySelector(".plan-bar");
            if (bar.contains(el) || !document.getElementById("plan-form").contains(el)) return null;
            const target = el.type === "checkbox" ? el.closest("label") : el;
            return {id: el.id || el.value || el.outerHTML.slice(0, 40),
                under: target.getBoundingClientRect().bottom - bar.getBoundingClientRect().top};
        });
        if (!at) break;
        if (at.under > 1) covered.push(at);
        await page.keyboard.press("Tab");
    }
    assert.equal(await focused(page), "check");
    assert.deepEqual(covered, []);
    assert.deepEqual(errors, []);
}

// ---- Part 2: the real app with simulated searches -------------------------------------------

function startSite() {
    const site = spawn(python, ["-B", "-W", "ignore", "-m", "evaluation.plan_site", "--script", "--port", "0"],
        {cwd: root, env, windowsHide: true});
    let output = "";
    site.stderr.on("data", data => process.stderr.write(data));
    const ready = new Promise((resolve, reject) => {
        site.stdout.on("data", data => {
            output += data;
            const found = output.match(/http:\/\/127\.0\.0\.1:(\d+)\/plan/);
            if (found) resolve({port: Number(found[1]), output});
        });
        site.once("error", reject);
        site.once("exit", () => reject(new Error("The simulated site stopped")));
    });
    return {site, ready};
}

async function realServer(browser) {
    const {site, ready} = startSite();
    try {
        const {port, output} = await ready;
        assert(output.includes("SIMULATED"));
        const taken = spawnSync(python, ["-B", "-W", "ignore", "-m", "evaluation.plan_site", "--script", "--port",
            String(port)], {cwd: root, env, windowsHide: true, timeout: 30000});
        assert.equal(taken.status, 1);
        assert(taken.stderr.toString().includes(`Port ${port} is already in use.`));

        const origin = "http://127.0.0.1:" + port, errors = [];
        const page = await watch(browser, errors);
        page.setDefaultTimeout(30000);
        await page.goto(origin);
        await page.locator(".plan-ways").getByRole("link", {name: "Plan my trip"}).click();
        await heading(page, "Plan my trip");
        await page.getByText("This is a practice page.", {exact: false}).waitFor();
        await fillTrip(page, day(30), day(34));
        await page.fill("#total_amount", "40000");
        await toConfirm(page);
        assert((await text(page, "#confirm-view")).includes("(DEL)"));
        await page.click("#start");
        await heading(page, "Your plans");
        assert.equal(await page.locator("#results-body article").first().locator("h3").innerText(), "Plan A");
        assert(await page.locator("#steps li.done").count() >= 6);
        await page.locator(".saved-plan").waitFor();
        await everyLayout(page, "real-results");

        await page.reload();
        await page.locator(".saved-plan").click();
        await page.waitForSelector("#results-body article");
        const download = page.waitForEvent("download");
        await page.locator("#results-body article").first().getByRole("button", {name: "Download PDF"}).click();
        const file = await (await download).path();
        assert.equal(fs.readFileSync(file).subarray(0, 4).toString(), "%PDF");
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
        await preparedAnswers(browser, "http://127.0.0.1:" + server.address().port);
        await fullDays(browser, "http://127.0.0.1:" + server.address().port);
        await moneyAndWheel(browser, "http://127.0.0.1:" + server.address().port);
        await steppers(browser, "http://127.0.0.1:" + server.address().port);
        await bottomBar(browser, "http://127.0.0.1:" + server.address().port);
        await realServer(browser);
        console.log("Plan page passed: errors, limits, confirmation, progress, retries, failures, every answer kind, " +
            "safe text, saved plans, full days, PDF, accounts headers, three widths in both themes and the real app.");
    } finally {
        await browser.close();
        server.closeAllConnections();
        server.close();
    }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
