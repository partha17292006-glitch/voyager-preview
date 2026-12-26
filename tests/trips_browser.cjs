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

        // An empty start, a mistake, then a trip of five days.
        await page.getByText("Start your first trip").waitFor();
        await layout(page, "empty");
        await press("Create a trip");
        await press("Create trip", dialog);
        assert.match(await dialog.getByRole("alert").innerText(), /where you are going/);
        await fill("Where are you going?", "Jaipur");
        await press("Add another place", dialog);
        await fill("And then", "Udaipur");
        await fill("First day", day(10));
        await fill("Last day", day(14));
        assert.equal(await dialog.locator(".trip-length").innerText(), "5 days, 4 nights");
        await fill("Adults", "2");
        await fill("Children", "1");
        await dialog.getByLabel("Age of child 1").selectOption("8");
        await layout(page, "create");
        await press("Create trip", dialog);
        await page.locator(".day").nth(4).waitFor();
        assert.equal(await page.locator("h1").innerText(), "Jaipur trip");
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
        await page.evaluate(() => document.querySelector(".trip-columns").scrollIntoView());
        const middle = async title => {
            const box = await page.locator(".entry", {hasText: title}).boundingBox();
            return [box.x + box.width * .6, box.y + box.height / 2];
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
        await press("Add an idea");
        await fill("Name", "Block printing class");
        await press("Save", dialog);
        await page.locator("#ideas .entry-title").waitFor();
        await page.getByLabel("Add to the checklist").fill("Carry student ID");
        await press("Add");
        await page.getByLabel("Carry student ID", {exact: true}).check();
        await page.locator(".checklist :checked").waitFor();
        await page.fill("#trip-notes", "Ask about early check-in");
        await page.waitForFunction(() => document.querySelector(".note-status").textContent === "Saved");
        await layout(page, "trip");

        // The same trip open twice: the older tab keeps its words and saves after getting the newest version.
        const other = await context.newPage();
        await other.goto(url);
        await other.locator(".day").first().waitFor();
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
        assert.equal(await page.inputValue("#trip-notes"), "Ask about early check-in");

        // No connection: the words stay, and the same save works afterwards.
        await context.setOffline(true);
        await page.locator(`#day-${day(13)} .add-button`).click();
        await fill("Name", "Sunset point");
        await press("Save", dialog);
        await dialog.getByText("could not be reached").waitFor();
        await context.setOffline(false);
        await press("Save", dialog);
        await settled(day(13), ["Sunset point"]);

        // Shorter dates are explained first.
        await press("Change dates");
        await fill("Last day", day(11));
        await press("See what changes", dialog);
        await dialog.getByText("Go to Ideas").waitFor();
        await layout(page, "dates");
        await press("Change dates", dialog);
        await dialog.waitFor({state: "detached"});
        assert.equal(await page.locator(".day").count(), 2);
        assert.equal(await page.locator("#ideas .entry").count(), 4);

        await page.goto(origin + "/trips");
        await page.locator(".saved-trip").waitFor();
        await layout(page, "list");
        await page.goto(url);
        await press("Copy");
        await page.getByRole("heading", {name: "Jaipur trip (copy)"}).waitFor();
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
