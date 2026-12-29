// The Hotels and Itinerary pages against the real app on invented places. FINDER_SHOTS=<folder> also saves screenshots.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const path = require("node:path");

const root = path.resolve(__dirname, "..");
const python = process.env.PYTHON || path.join(root, "venv", "Scripts", "python.exe");
const env = {...process.env, PYTHON_DOTENV_DISABLED: "1", PYTHONUTF8: "1", LANGSMITH_TRACING: "false",
    GROQ_API_KEY: "", SERP_API_KEY: "", OPENAI_API_KEY: "", ORS_API_KEY: "", TAVILY_API_KEY: "",
    GEOAPIFY_API_KEY: "", RAILCORE_API_KEY: ""};
const shots = process.env.FINDER_SHOTS;
const day = offset => new Date(Date.now() + offset * 86400000).toISOString().slice(0, 10);
const WIDTHS = [320, 390, 1280];

function site() {
    const server = spawn(python, ["-B", "-W", "ignore", "-m", "evaluation.plan_site", "--script", "--port", "0"],
        {cwd: root, env, windowsHide: true});
    const origin = new Promise((resolve, reject) => {
        let said = "";
        const read = part => {
            said += part;
            const found = /(http:\/\/127\.0\.0\.1:\d+)\/hotels/.exec(said);
            if (found) resolve(found[1]);
        };
        server.stdout.on("data", read);
        server.stderr.on("data", read);
        server.on("exit", () => reject(new Error("The site stopped.\n" + said)));
    });
    return {server, origin};
}

/** No sideways scroll at any width, in both themes, and no control too small to tap. */
async function layout(page, name) {
    for (const theme of ["light", "dark"]) {
        await page.evaluate(value => document.documentElement.dataset.theme = value, theme);
        for (const width of WIDTHS) {
            await page.setViewportSize({width, height: 900});
            assert.deepEqual(await page.evaluate(() => ({
                sideways: document.documentElement.scrollWidth > innerWidth,
                small: [...document.querySelectorAll(".plan-main :is(button, input:not([type=checkbox]), select, a)")]
                    .filter(el => el.getClientRects().length && el.getBoundingClientRect().height < 39.5)
                    .map(el => el.outerHTML.slice(0, 80))
            })), {sideways: false, small: []}, `${name} ${theme} ${width}`);
        }
    }
    await page.evaluate(() => document.documentElement.dataset.theme = "light");
}

async function shot(page, name, width) {
    await page.setViewportSize({width, height: 900});
    await page.waitForTimeout(500);
    if (shots) await page.screenshot({path: path.join(shots, name + ".png"), fullPage: true});
}

async function itinerary(page, origin, heading) {
    await page.goto(origin + "/");
    await page.setViewportSize({width: 1280, height: 900});
    const tops = await page.locator(".plan-way").evaluateAll(cards => cards.map(card => card.offsetTop));
    assert(tops.length === 4 && new Set(tops).size === 1, "four in one row " + tops);
    await page.locator(".plan-ways a", {hasText: "Itinerary"}).click();
    await heading("Itinerary");
    await checkPlanner(page);
    await page.click("#find");
    for (const id of ["place", "first_day", "last_day"]) {
        assert.equal(await page.getAttribute("#" + id, "aria-invalid"), "true", id);
    }
    await page.click("#more-options summary");
    await layout(page, "itinerary form");
    await page.evaluate(() => document.fonts.ready);
    for (const width of [320, 390, 759, 760, 1280]) {
        await page.setViewportSize({width, height: 900});
        const clipped = await page.locator("#pace").evaluate(select => {
            const style = getComputedStyle(select);
            const ctx = document.createElement("canvas").getContext("2d");
            ctx.font = style.font;
            const room = select.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
            return [...select.options].filter(o => ctx.measureText(o.label).width > room).map(o => o.label);
        });
        assert.deepEqual(clipped, [], "Pace options must fit at " + width);
    }
    await page.fill("#place", "Testpur");
    await page.fill("#first_day", day(30));
    await page.fill("#last_day", day(30));
    assert(!(await page.innerText("#trip-line")).includes(" – "), "Show a single day only once");
    assert.equal(await page.locator("#more-line").textContent(), "Any interests");
    await page.fill("#last_day", day(32));
    await page.selectOption("#pace", "packed");
    assert.match(await page.innerText("#trip-line"), /Testpur.* – .*Packed: 4 visits a day/);
    await page.fill("#interest_1", "old temples");
    await page.click("#find");
    await heading("Your days");
    const visit = page.locator(".day-visits li").first();
    await visit.locator(".place-photo.loaded").waitFor();
    assert.equal(await visit.locator(".place-links a").count(), 3);
    await visit.locator(".place-photo").click();
    assert.equal(await page.locator(".place-gallery h2").innerText(),
        (await visit.locator("h4").innerText()).split(" · ")[1]);
    await page.keyboard.press("Escape");
    assert.equal(await page.locator("#results-body h3", {hasText: /^Day /}).count(), 3);
    const text = await page.innerText("#results-body");
    for (const words of ["Hours unknown, check first", "(estimated)", "Practice Lost Shrine", "90 minutes"]) {
        assert(text.includes(words), words);
    }
    await layout(page, "itinerary results");
    await shot(page, "itinerary-results-1280", 1280);

    const hostile = '<img src=x onerror="window.hacked=1">';
    await page.route("**/itinerary/stream", route => {
        const runId = route.request().postDataJSON().run_id;
        const stop = {title: hostile, start: "09:00", end: "10:30", hours: hostile, hours_unknown: false,
            travel_minutes: 5, estimated: false, rating: null, url: "javascript:alert(1)",
            media: {website_url:"data:text/html,hacked", photos:[{thumbnail:"https://gstatic.com.evil.test/a"}]}};
        return route.fulfill({contentType: "application/x-ndjson", body: JSON.stringify({type: "result", turn_id: runId,
            response: {status: "plan", days: [{day: 1, on_date: day(30), visits: [stop], return_minutes: 5,
                notes: [hostile]}], left_out: [hostile], no_location: [], notes: [hostile]}}) + "\n"});
    });
    await page.click("#results-body .edit");
    await page.click("#find");
    await heading("Your days");
    assert.equal(await page.locator("#results-body a, #results-body img").count(), 0);
    assert.equal(await page.evaluate(() => window.hacked), undefined);
    await layout(page, "itinerary long words");
}

async function checkPlanner(page) {
    assert(await page.isVisible(".plan-bar #find"));
    assert(await page.isVisible(".plan-guide .guide-steps"));
    assert(await page.evaluate(() => document.querySelector(".plan-guide").getBoundingClientRect().left >
        document.querySelector(".search-card").getBoundingClientRect().right));
    await page.setViewportSize({width:390,height:844});
    assert(await page.isHidden(".guide-steps"));
    assert(await page.isVisible(".plan-guide p"));
    assert(await page.evaluate(() => document.querySelector("#find").getBoundingClientRect().bottom <= innerHeight));
    await page.setViewportSize({width:1280,height:900});
}

async function run(browser, origin) {
    const context = await browser.newContext({viewport: {width: 1280, height: 900}, reducedMotion: "reduce"});
    const page = await context.newPage(), errors = [];
    page.setDefaultTimeout(10000);
    page.on("pageerror", error => errors.push(error.message));
    page.on("console", message => {
        if (message.type() === "error" && !/^Failed to load resource/.test(message.text())) errors.push(message.text());
    });
    const heading = name => page.getByRole("heading", {name, exact: true}).waitFor();
    const images = [];
    await page.route("https://lh3.googleusercontent.com/**", route => {
        const req = route.request();
        images.push(req);
        if (req.url().endsWith("fixture-large") || req.url().endsWith("expired")) return route.abort();
        return route.fulfill({path: path.join(root, "web/assets/places",
            req.url().endsWith("fixture-sight") ? "agra.webp" : "goa.webp")});
    });

    await page.goto(origin + "/");
    assert.deepEqual(await page.locator(".plan-ways a").allInnerTexts(), ["Plan my trip", "Route planner", "Hotels", "Itinerary"]);
    for (const width of WIDTHS) {
        await page.setViewportSize({width, height: 900});
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, "home " + width);
    }
    await shot(page, "home-1280", 1280);
    await shot(page, "home-390", 390);
    await page.setViewportSize({width: 1280, height: 900});
    await page.locator(".plan-ways a", {hasText: "Hotels"}).click();
    await heading("Hotels");
    await checkPlanner(page);
    assert.equal(await page.getAttribute(".back-link", "href"), "/");

    await page.click("#find");
    for (const id of ["place", "check_in", "check_out"]) {
        assert.equal(await page.getAttribute("#" + id, "aria-invalid"), "true", id);
    }
    await page.click("#more-options summary");
    await layout(page, "form");

    await page.fill("#place", "Testpur");
    await page.fill("#check_in", day(30));
    await page.fill("#check_out", day(32));
    assert.match(await page.innerText("#trip-line"), /Testpur.*1 traveler/);
    await page.fill("#budget", "4,200");
    await page.check('input[value="wifi"]');
    assert((await page.innerText("#more-line")).includes("₹4,200"));

    // A failed search keeps the progress card and offers to try again.
    await page.route("**/hotels/stream", route => route.fulfill({status: 503, json: {detail: "Hotels are down."}}), {times: 1});
    await page.click("#find");
    await heading("We couldn't finish your search");
    assert((await page.innerText("#run-problem")).includes("Hotels are down."));
    await layout(page, "problem");
    await page.click("#run-problem .retry");
    await heading("Your hotels");
    const photo = page.locator("#results-body .place-photo").first();
    await page.locator("#results-body .place-photo.loaded").first().waitFor();
    assert.equal(images.some(req => req.url().endsWith("fixture-large")), false);
    await photo.click();
    await page.waitForFunction(() => document.querySelector(".place-frame img")?.naturalWidth > 0);
    assert(images.some(req => req.url().endsWith("fixture-large")));
    assert(images.every(req => !req.headers().referer));
    await page.keyboard.press("ArrowRight");
    assert.equal(await page.innerText(".place-counter"), "2 / 2");
    await page.getByRole("button", {name: "Previous photo"}).click();
    assert.equal(await page.innerText(".place-counter"), "1 / 2");
    await page.keyboard.press("Escape");
    assert(await photo.evaluate(el => el === document.activeElement));
    const map = page.locator("#results-body .place-links a", {hasText:"Map"}).first();
    assert((await map.getAttribute("href")).includes("Practice+Station+Lodge"));
    assert.equal(await map.getAttribute("rel"), "noopener noreferrer");
    const titles = await page.locator("#results-body h3").allInnerTexts();
    assert.deepEqual(titles, ["Practice Station Lodge", "Practice Garden Hotel", "Price not known",
        "Practice Quiet Homestay"]);
    assert((await page.innerText("#results-body")).includes("tax may be extra"));
    await layout(page, "results");
    await shot(page, "hotels-results-1280", 1280);
    await page.setViewportSize({width: 320, height: 680});
    await page.evaluate(() => document.documentElement.dataset.theme = "dark");
    await photo.click();
    await page.waitForFunction(() => document.querySelector(".place-frame img")?.naturalWidth > 0);
    assert(await page.locator(".place-gallery").evaluate(el => el.scrollWidth <= el.clientWidth));
    if (shots) await page.screenshot({path: path.join(shots, "hotel-gallery-320.png")});
    await page.getByRole("button", {name: "Close photos"}).click();

    // Provider text stays text, and only an https link is offered.
    const hostile = '<img src=x onerror="window.hacked=1">';
    await page.route("**/hotels/stream", route => {
        const runId = route.request().postDataJSON().run_id;
        const hotel = {title: hostile, price: null, rating: null, amenities: [hostile], source_url: "javascript:alert(1)",
            media: {photos:[{thumbnail:"https://lh3.googleusercontent.com/expired"}], maps_url:"javascript:alert(1)"}};
        return route.fulfill({contentType: "application/x-ndjson", body: JSON.stringify({type: "result", turn_id: runId,
            response: {status: "options", options: [], unpriced: [hotel], notes: [hostile]}}) + "\n"});
    });
    await page.click("#results-body .edit");
    await page.click("#find");
    await heading("Your hotels");
    assert.equal(await page.locator("#results-body article h3").innerText(), hostile);
    await page.locator("#results-body .place-photo").waitFor({state: "detached"});
    assert(images.some(req => req.url().endsWith("/expired")));
    assert.equal(await page.locator("#results-body a, #results-body img").count(), 0);
    assert.equal(await page.evaluate(() => window.hacked), undefined);
    await layout(page, "long words");
    assert.equal(await page.evaluate(() => localStorage.length + location.search.length), 0);
    await itinerary(page, origin, heading);
    assert.deepEqual(errors, []);
}

(async () => {
    const {server, origin} = site();
    let browser;
    try {
        browser = await chromium.launch({channel: process.env.BROWSER_CHANNEL || "chrome"});
        await run(browser, await origin);
        console.log("Finder pages passed.");
    } finally {
        await browser?.close();
        server.kill();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
