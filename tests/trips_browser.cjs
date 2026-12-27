// My trips in a real browser against the real app. TRIPS_SHOTS=<folder> also saves screenshots.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const { randomBytes } = require("node:crypto");
const { spawn } = require("node:child_process");
const path = require("node:path");

const root = path.resolve(__dirname, "..");
const python = process.env.PYTHON || path.join(root, "venv", "Scripts", "python.exe");
const owner = randomBytes(32).toString("hex"), password = randomBytes(18).toString("hex");
const shots = process.env.TRIPS_SHOTS;
const day = offset => new Date(Date.now() + offset * 86400000).toISOString().slice(0, 10);
const server = spawn(python, ["-B", "-c", [
    "import uvicorn, socket, sys", "sys.path.insert(0,'tests')", "from test_accounts import Echo,create_app",
    "import time", "from trips import places",
    // Invented answers in Geoapify's shape. 'slow' answers late, 'down' fails, and photos are our own.
    "def find(text):", " text=text.lower()", " time.sleep(1.2 if text=='slow' else 0)",
    " if text=='down': raise places.ProviderError('Geoapify',retryable=False)",
    " return [dict(formatted=n+', India',result_type='city',country='India',lat=a,lon=b) for n,a,b in (('Jaipur',26.92,75.8),('Jaisalmer',26.9,70.9),('Udaipur',24.6,73.7),('Slowtown',1,1)) if n.lower().startswith(text)]",
    "places.autocomplete=find", "places.request_json=lambda *a,**k: {}",
    "sock=socket.socket()", "sock.bind(('127.0.0.1',0))", "print(sock.getsockname()[1],flush=True)",
    "app=create_app(model=Echo(),database=':memory:',accounts=True,engine='specialists')",
    "uvicorn.Server(uvicorn.Config(app,log_level='error')).run(sockets=[sock])"].join("\n")],
{cwd: root, windowsHide: true, env: {...process.env, PYTHON_DOTENV_DISABLED: "1", VOYAGER_OWNER_CODE: owner,
    VOYAGER_HTTPS: "", RENDER: "", RENDER_EXTERNAL_URL: "", LANGSMITH_TRACING: "false", GROQ_API_KEY: "",
    SERP_API_KEY: "", OPENAI_API_KEY: "", ORS_API_KEY: "", TAVILY_API_KEY: ""}});
server.stderr.on("data", data => process.stderr.write(data));

async function layout(page, name) {
    for (const theme of ["light", "dark"]) {
        await page.evaluate(value => document.documentElement.dataset.theme = value, theme);
        for (const width of [320, 390, 768, 1280]) {
            await page.setViewportSize({width, height: 900});
            assert.deepEqual(await page.evaluate(() => ({
                sideways: document.documentElement.scrollWidth > innerWidth && [...document.querySelectorAll("body *")].filter(el => el.getBoundingClientRect().right > innerWidth + 1).map(el => el.outerHTML.slice(0, 70)).slice(0, 4),
                small: [...document.querySelectorAll(".plan-main :is(button, input:not([type=checkbox]), select, summary, a)")]
                    .filter(el => el.checkVisibility() && el.getBoundingClientRect().height < 39.5).map(el => el.outerHTML.slice(0, 90))
            })), {sideways: false, small: []}, `${name} ${theme} ${width}`);
            if (shots && width !== 768) {
                await page.evaluate(() => scrollTo(0, 0));
                await page.screenshot({path: path.join(shots, `${name}-${theme}-${width}.png`), fullPage: !await page.$("dialog")});
            }
        }
    }
    await page.evaluate(() => document.documentElement.dataset.theme = "light");
}

async function run() {
    const port = await new Promise((resolve, reject) => {
        server.stdout.once("data", value => resolve(+value));
        server.once("exit", () => reject(new Error("Test server stopped")));
    });
    const origin = "http://127.0.0.1:" + port;
    const browser = await chromium.launch({channel: process.env.BROWSER_CHANNEL || "chrome"});
    try {
        const context = await browser.newContext({reducedMotion: "reduce"}), page = await context.newPage(), errors = [];
        page.on("pageerror", error => errors.push(error.message));
        page.setDefaultTimeout(6500);
        const press = (name, where = page) => where.getByRole("button", {name, exact: true}).click();
        const dialog = page.locator("dialog");
        const fill = (label, value) => dialog.getByLabel(label, {exact: true}).fill(value);
        const titles = on => page.locator(`#day-${on} .entry-title`).allInnerTexts();
        const settled = (on, wanted) => page.waitForFunction(([id, words]) => JSON.stringify(
            [...document.querySelectorAll(`#day-${id} .entry-title`)].map(n => n.textContent)) === words, [on, JSON.stringify(wanted)]);

        await page.goto(origin + "/trips");
        await page.click('[data-mode="signup"]');
        await page.fill('[name="email"]', "a@example.com");
        await page.fill('[name="username"]', "traveler");
        await page.fill('[name="password"]', password);
        await page.click("#submit");
        await page.waitForSelector("#code-row");
        await page.fill('[name="code"]', owner);
        await page.click("#submit");
        await page.click("#recovery a");
        await page.click("#my-trips");

        // The form asks for the first day only, and suggests places while typing.
        await page.getByText("Start your first trip").waitFor();
        await layout(page, "empty");
        await press("Create a trip");
        const where = page.getByRole("combobox"), row = name => page.locator(".ask-row", {hasText: name});
        assert.match(await page.locator("dialog h2").innerText(), /keep in mind for this trip, traveler\?/);
        assert(await page.getByRole("button", {name: "Create", exact: true}).isDisabled());
        await page.getByLabel("What to keep in mind").fill("Ask about early check-in");
        assert.equal(await page.locator(".count").innerText(), "24/2000");
        await layout(page, "create-empty");
        await row("Where").click();
        const top = page.locator("dialog").last();
        await press("Save", top);
        assert.match(await top.getByRole("alert").innerText(), /where you are going/);
        await where.fill("slow");
        await page.waitForTimeout(500);  // asked, and still waiting for the slow answer
        await where.fill("jai");
        await page.getByRole("option", {name: "Jaipur, India"}).waitFor();
        await page.waitForTimeout(1200);
        assert.equal(await page.getByRole("option", {name: "Slowtown"}).count(), 0, "an old answer never replaces a new one");
        assert.equal(await page.locator(".suggestion strong").first().innerText(), "Jai");
        await page.locator(".suggestion img").first().waitFor();
        await layout(page, "where");
        await where.press("ArrowDown");
        await where.press("Enter");
        await page.locator(".picked li", {hasText: "Jaipur, India"}).waitFor();
        await where.fill("down");
        await page.getByText("Suggestions are not working just now").waitFor();
        await where.press("Escape");
        assert.equal(await page.locator("dialog").count(), 2, "Escape closes the list first");
        await where.fill("My uncle's village");
        await page.getByRole("option", {name: /Use/}).click();
        await press("Save", top);
        await row("When").click();
        await top.getByLabel("First day").fill(day(10));
        await press("Save", top);
        await row("Who").click();
        await press("More adults", top);
        await press("More children", top);
        await top.getByLabel("Age of child 1").selectOption("8");
        await layout(page, "who");
        await press("Save", top);
        await press("Close");  // closed halfway: the answers are still there
        await press("Create a trip");
        assert.match(await row("Who").innerText(), /2 adults and 1 child/);
        await layout(page, "create-full");
        await press("Create");
        await page.locator(".one-day").waitFor();
        assert.equal(await page.locator("h1").innerText(), "Jaipur trip");
        assert.equal(await page.getByLabel("Remove day 1").count(), 0, "the last day stays");
        await layout(page, "new-trip");
        for (let count = 2; count <= 5; count++) {
            await press("Add day");
            await page.locator(".one-day").nth(count - 1).waitFor();
        }
        await page.locator(".starter").getByLabel("Hide this").click();
        const url = page.url();

        // Things in a day are placed by their time, and hostile words stay words.
        const addTo = async (on, values, kind) => {
            await page.locator(`#day-${on} .add-button`).click();
            if (kind) await dialog.getByLabel("What is it?").selectOption(kind);
            for (const [label, value] of Object.entries(values)) await fill(label, value);
            await press("Save", dialog);
            await dialog.waitFor({state: "detached"});
        };
        const hostile = "<img src=x onerror=window.hacked=1>";
        await addTo(day(10), {"Name": "Lunch at the old market", "Starts": "13:00", "Note (optional)": hostile}, "food");
        await addTo(day(10), {"Name": "Amber Fort", "Starts": "09:00", "Ends": "11:30", "Address or area (optional)": "Amer"});
        await settled(day(10), ["Amber Fort", "Lunch at the old market"]);
        assert.equal(await page.evaluate(() => window.hacked), undefined);
        await page.locator(`#day-${day(10)} .add-button`).click();
        await dialog.getByLabel("What is it?").selectOption("stay");
        await fill("Name", "Haveli guest house");
        await dialog.getByLabel("Check-out day").selectOption(day(12));
        await dialog.getByLabel("I have booked this").check();
        await press("Save", dialog);
        await page.getByText("Check out of Haveli guest house").waitFor();

        // Order by menu, by keyboard and by dragging. A booked thing has no "Move to a day".
        const menu = async (title, action) => {
            await page.getByLabel("Options for " + title).press("Enter");
            await press(action);
        };
        await menu("Lunch at the old market", "Move up");
        await settled(day(10), ["Lunch at the old market", "Amber Fort", "Haveli guest house"]);
        await page.getByLabel("Options for Haveli guest house").click();
        assert.equal(await page.getByRole("button", {name: "Move to a day"}).count(), 0);
        await page.keyboard.press("Escape");
        await menu("Amber Fort", "Move to a day");
        await dialog.getByLabel("Day").selectOption(day(11));
        await press("Move", dialog);
        await settled(day(11), ["Amber Fort"]);
        await page.evaluate(() => document.querySelector(".one-day").scrollIntoView());
        const middle = async title => {
            const box = await page.locator(".entry", {hasText: title}).boundingBox();
            return [box.x + box.width * .7, box.y + box.height / 2];
        };
        await page.mouse.move(...await middle("Lunch at"));
        await page.mouse.down();
        await page.mouse.move(...await middle("Haveli"), {steps: 5});
        await page.mouse.move(...await middle("Amber Fort"), {steps: 5});
        await page.mouse.up();
        await settled(day(11), ["Lunch at the old market", "Amber Fort"]);

        // Delete and undo, then ideas, checklist and notes that save themselves.
        await menu("Lunch at the old market", "Delete");
        await settled(day(11), ["Amber Fort"]);
        await press("Undo");
        await settled(day(11), ["Lunch at the old market", "Amber Fort"]);
        await page.getByLabel("Add an idea").click();
        await fill("Name", "Block printing class");
        await press("Save", dialog);
        await page.locator(".card-idea").waitFor();
        await layout(page, "trip");
        await page.getByRole("tab", {name: "Notes"}).click();
        assert.equal(await page.inputValue("#trip-notes"), "Ask about early check-in");
        await page.getByLabel("Add to the checklist").fill("Carry student ID");
        await press("Add", page.locator(".add-tick"));
        await page.getByLabel("Carry student ID", {exact: true}).check();
        await page.locator(".checklist :checked").waitFor();
        await page.fill("#trip-notes", "Ask about late check-out");
        await page.waitForFunction(() => document.querySelector(".note-status").textContent === "Saved");
        await layout(page, "notes");
        await page.getByRole("tab", {name: "Notes"}).press("ArrowLeft");
        await page.locator(".card-idea").waitFor();
        await page.getByRole("tab", {name: "Itinerary"}).click();

        // The same trip open twice: the older tab keeps its words and saves after getting the newest version.
        const other = await context.newPage();
        await other.goto(url);
        await other.locator(".one-day").first().waitFor();
        await addTo(day(12), {"Name": "Lake walk"});
        await other.locator(`#day-${day(12)} .add-button`).click();
        await other.locator("dialog").getByLabel("Name", {exact: true}).fill("Boat ride");
        await press("Save", other.locator("dialog"));
        await press("Get the newest version", other.locator("dialog"));
        await other.getByText("You have the newest version").waitFor();
        await press("Save", other.locator("dialog"));
        await other.locator(`#day-${day(12)} .entry-title`, {hasText: "Boat ride"}).waitFor();
        await other.close();
        await page.reload();
        await settled(day(12), ["Lake walk", "Boat ride"]);
        // No connection: the words stay, and the same save works afterwards.
        await context.setOffline(true);
        await page.locator(`#day-${day(13)} .add-button`).click();
        await fill("Name", "Sunset point");
        await press("Save", dialog);
        await dialog.getByText("could not be reached").waitFor();
        await context.setOffline(false);
        await press("Save", dialog);
        await settled(day(13), ["Sunset point"]);

        // A day goes and comes back. With something booked, the page asks first.
        await page.getByLabel("Remove day 5").click();
        await page.getByText("Day 5 removed.").waitFor();
        await page.getByLabel("Remove day 4").click();
        await page.getByText("Day 4 removed. 1 plan moved to Ideas.").waitFor();
        assert.equal(await page.locator(".card-idea").count(), 2);
        await press("Undo");
        await settled(day(13), ["Sunset point"]);
        await page.getByLabel("Remove day 1").click();
        await dialog.getByText("You have booked: Haveli guest house").waitFor();
        await press("Remove day", dialog);
        await settled(day(10), ["Haveli guest house", "Lunch at the old market", "Amber Fort"]);
        assert.equal(await page.locator(".one-day").count(), 3);

        // Changing the first day shows what moves before it moves.
        await page.getByLabel(/^When/).click();
        await fill("First day", day(20));
        await press("Save", dialog);
        await dialog.getByText("Booked, so they keep their own date").waitFor();
        await layout(page, "dates");
        await press("Change dates", dialog);
        await dialog.waitFor({state: "detached"});
        await settled(day(20), ["Lunch at the old market", "Amber Fort"]);
        await page.getByText("Outside your trip dates").waitFor();
        await page.locator(".fold > summary").first().click();
        await press("Add day");
        await page.locator(".one-day").nth(3).waitFor();
        assert.equal(await page.locator(".card-idea").isVisible(), false, "a closed part stays closed");

        await page.goto(origin + "/trips");
        await page.locator(".saved-trip").waitFor();
        await layout(page, "list");
        await page.goto(url);
        await page.getByLabel("Options for this trip").click();
        await press("Copy trip");
        await page.getByRole("heading", {name: "Jaipur trip (copy)"}).waitFor();
        await page.getByLabel("Options for this trip").click();
        await press("Delete trip");
        await press("Delete trip", dialog);
        await page.locator(".saved-trip").waitFor();
        assert.equal(await page.locator(".saved-trip").count(), 1);
        await page.goto(origin + "/trips/00000000-0000-4000-8000-000000000000");
        await page.getByText("This trip was not found.").waitFor();
        assert.deepEqual(errors, []);
        console.log("My trips browser checks passed");
    } catch (error) { if (shots) for (const context of browser.contexts()) for (const [at, page] of context.pages().entries()) await page.screenshot({path: path.join(shots, `failed-${at}.png`)}); throw error;
    } finally { await browser.close(); }
}
run().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => server.kill());
