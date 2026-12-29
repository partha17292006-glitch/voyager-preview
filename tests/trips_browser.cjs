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
        await context.route("**/api/trips/explore", route => route.fulfill({json: [
            {title: "City Palace", kind: "place", reference: {photo: {url: "/assets/places/udaipur.webp", credit: "/assets/places/credits.html"}}}
        ]}));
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
        await page.waitForFunction(() => typeof document.getElementById("my-trips")?.onclick === "function");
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
        // Check both sides of the breakpoint where the compass reappears.
        await page.evaluate(() => document.fonts.ready);
        for (const width of [320, 355, 390, 480, 481, 520, 1280]) {
            await page.setViewportSize({width, height: 900});
            const aligned = await page.locator(".plan-top").evaluate(header => {
                const centers = [...header.children].filter(el => el.checkVisibility()).map(el => {
                    const rect = el.getBoundingClientRect();
                    return rect.y + rect.height / 2;
                });
                return Math.max(...centers) - Math.min(...centers) < 2;
            });
            assert(aligned, "Trip header buttons should stay together at " + width);
        }
        for (const width of [320, 390, 768, 1280]) {
            await page.setViewportSize({width, height: 760});
            await page.evaluate(() => scrollTo(0, 0));
            const add = await page.getByLabel("Add to day 1").boundingBox();
            const shelf = await page.locator(".idea-shelf").boundingBox();
            assert(add.y >= 0 && add.y + add.height <= 760, "first day action fits " + width);
            assert(width > 820 ? shelf.x > add.x + add.width : shelf.y > add.y, "day leads ideas " + width);
        }
        const firstDay = page.locator(".one-day summary");
        await firstDay.press("Enter");
        assert.equal(await page.getByLabel("Add to day 1").isVisible(), false);
        await firstDay.press("Enter");
        await page.getByLabel("Add to day 1").click();
        await layout(page, "picker");
        await press("Custom", dialog);
        await layout(page, "add-plan");
        await page.setViewportSize({width: 320, height: 700});
        const dayWidth = async () => (await dialog.getByLabel("Day", {exact: true}).boundingBox()).width;
        assert(await dayWidth() >= 230, "use the available width for the date");
        await dialog.getByLabel("What is it?").selectOption("stay");
        assert(await dayWidth() >= 230, "stack check-in and check-out on a small screen");
        await page.setViewportSize({width: 1280, height: 900});
        await press("Close");
        for (let count = 2; count <= 5; count++) {
            await press("Add day");
            await page.locator(".one-day").nth(count - 1).waitFor();
        }
        await page.locator(".starter").getByLabel("Hide this").click();
        const url = page.url();

        // Things in a day are placed by their time, and hostile words stay words.
        const addTo = async (on, values, kind) => {
            await page.locator(`#day-${on} .add-button`).click();
            await page.getByRole("button", {name:"Custom", exact:true}).click();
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
        await page.getByRole("button", {name:"Custom", exact:true}).click();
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
        await page.locator("#tab-notes").click();
        await press("Undo");
        await page.locator("#tab-itinerary").click();
        await settled(day(11), ["Lunch at the old market", "Amber Fort"]);
        await page.getByLabel("Add an idea").click();
        await page.getByRole("button", {name:"Custom", exact:true}).click();
        await fill("Name", "Block printing class");
        await press("Save", dialog);
        await page.locator(".card-idea").waitFor();
        await layout(page, "trip");
        assert.equal(await page.locator("#tab-ideas .total").innerText(), "1");
        await page.locator("#tab-ideas").click();
        assert.equal(await page.locator("#toast.shown").count(), 0, "old success notices clear on tab change");
        await layout(page, "ideas");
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
        await other.getByRole("button", {name:"Custom", exact:true}).click();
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
        await page.getByRole("button", {name:"Custom", exact:true}).click();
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
        await page.locator(".idea-shelf > summary").click();
        await press("Add day");
        await page.locator(".one-day").nth(3).waitFor();
        assert.equal(await page.locator(".card-idea").isVisible(), false, "a closed part stays closed");

        await page.goto(origin + "/trips");
        await page.locator(".saved-trip").waitFor();
        await layout(page, "list");
        await page.goto(url);
        // A recommendation is saved only on confirmation, without replacing the draft or calling a model.
        await page.locator("#plan-with-chat").click();
        const panel = page.locator("#trip-panel"), picker = panel.locator(".picker");
        await panel.locator(".day-date").first().waitFor();
        const divider = page.getByRole("separator", {name:"Resize trip panel"});
        const panelWidth = async () => Math.round((await panel.boundingBox()).width);
        const originalWidth = await panelWidth();
        const edge = await divider.boundingBox();
        await page.mouse.move(edge.x + edge.width / 2, edge.height / 2);
        await page.mouse.down();
        await page.mouse.move(edge.x + edge.width / 2 - 70, edge.height / 2, {steps:5});
        await page.mouse.up();
        assert.equal(await panelWidth(), originalWidth + 70);
        await page.reload();
        await panel.locator(".day-date").first().waitFor();
        assert.equal(await panelWidth(), originalWidth + 70);
        await divider.press("ArrowRight");
        assert.equal(await panelWidth(), originalWidth + 54);
        await divider.dblclick();
        assert.equal(await panelWidth(), originalWidth);
        await press("Find things to do");
        assert.match(await page.inputValue("#prompt"), /Jaipur/);
        await page.fill("#prompt", "Keep this question");
        await page.route("https://lh3.googleusercontent.com/fixture", route => route.fulfill({
            path:path.join(root, "web/assets/places/jaipur.webp"), contentType:"image/webp"
        }));
        await page.evaluate(date => {
            activeTrip().messages.push({role:"assistant", content:"Try these.", sections:[
                {section:"activity", options:[{kind:"activity", title:"Hawa Mahal", source_url:"https://example.com/hawa",
                    media:{photos:[{thumbnail:"https://lh3.googleusercontent.com/fixture"}]}}]},
                {section:"flight", historical:true, options:[{id:"f1", kind:"flight", title:"Test Air", numbers:["TA1"],
                    departure:date+"T09:00", arrival:date+"T10:15", stops:0, price:3000,currency:"INR"}]},
                {section:"hotel", options:[{kind:"hotel", title:"Sample stay", currency:"INR", price:6000}]}
            ]});
            render("keep");
        }, day(20));
        await page.locator(".save-to-trip").first().click();
        await picker.getByLabel("Add to day or Ideas").selectOption(day(21));
        await press("Place", picker);
        assert.equal(await picker.locator(".pick-card").count(), 1);
        await page.route("**/api/trips/*/items/*", r => r.fulfill({status:503,json:{detail:"Could not save"}}), {times:1});
        await press("Add Hawa Mahal", picker);
        await picker.getByText("Could not save").waitFor();
        await press("Add Hawa Mahal", picker);
        const added = panel.locator("#day-" + day(21)).getByText("Hawa Mahal", {exact:true});
        await added.waitFor();
        assert.equal(await panel.locator(".entry").filter({hasText:"Hawa Mahal"}).locator("img").getAttribute("src"),
            "https://lh3.googleusercontent.com/fixture");
        await page.locator(".save-to-trip").nth(1).click();
        assert.equal(await picker.getByLabel("Add to day or Ideas").inputValue(), day(20));
        await press("Add Test Air · TA1", picker);
        const flight = panel.locator("#day-" + day(20) + " .entry").filter({hasText:"Test Air"});
        await flight.waitFor();
        assert.equal(await flight.locator(".entry-time").innerText(), "09:00 – 10:15");
        await page.locator(".save-to-trip").first().click();
        assert.ok(await picker.getByRole("button", {name:"Added Hawa Mahal"}).isDisabled());
        await page.keyboard.press("Escape");
        await page.setViewportSize({width:390,height:844});
        await panel.getByLabel("Add to day 2").click();
        await press("Add City Palace", picker);
        await panel.locator(".entry").filter({hasText:"City Palace"}).locator(".stop-photo").waitFor();
        await press("Back to chat", panel);
        assert.equal(await page.inputValue("#prompt"), "Keep this question");
        await page.locator(".save-to-trip").last().click();
        await press("Add Sample stay", picker);
        await panel.locator(".card-idea").filter({hasText:"Sample stay"}).waitFor();
        await panel.getByRole("tab",{name:"Itinerary"}).click();
        await panel.getByLabel("Add to day 3").click();
        await press("Ideas", picker);
        await press("Move Sample stay", picker);
        await panel.locator("#day-" + day(22)).getByText("Sample stay").waitFor();
        // A route has no option id, yet keeps its times on its own date. Another day drops them.
        await press("Back to chat", panel);
        await page.evaluate(([first, second, third]) => {
            const route = (kind, from, to) => ({kind, start:from, end:to,
                legs:[{mode:kind, start_name:"Delhi", end_name:"Jaipur", start:from, end:to}]});
            // This server's engine draws no route cards, so mount the button such a card holds.
            const holder = document.createElement("div");
            holder.className = "assistant-route";
            holder.append(tripPanel.button(route("train", first + "T22:00:00", second + "T06:30:00")),
                tripPanel.button(route("bus", second + "T23:00:00", third + "T05:00:00")));
            document.getElementById("composer").before(holder);
        }, [day(20), day(21), day(22)]);
        await page.locator(".assistant-route .save-to-trip").first().click();
        await press("Add train journey", picker);
        const train = panel.locator("#day-" + day(20) + " .entry").filter({hasText:"train journey"});
        await train.waitFor();
        assert.equal(await train.locator(".entry-time").innerText(), "22:00");
        await panel.locator("#day-" + day(21)).getByText("Arrive: train journey at 06:30").waitFor();
        await press("Back to chat", panel);
        await page.locator(".assistant-route .save-to-trip").last().click();
        await picker.getByLabel("Add to day or Ideas").selectOption(day(22));
        await press("Add bus journey", picker);
        const bus = panel.locator("#day-" + day(22) + " .entry").filter({hasText:"bus journey"});
        await bus.waitFor();
        assert.equal(await bus.locator(".entry-time").count(), 0);
        assert.equal(await panel.getByText("Arrive: bus journey").count(), 0);
        await page.reload();
        await added.waitFor();
        assert.equal(await panel.getByText("Hawa Mahal", {exact:true}).count(), 1);
        await panel.locator(".standalone").click();
        await page.waitForURL(url);
        await page.locator("#day-" + day(21)).waitFor();
        assert.ok((await titles(day(21))).includes("City Palace"));
        assert.ok((await titles(day(22))).includes("Sample stay"));
        await page.setViewportSize({width:1280,height:900});
        // Blank chat on a different thread can choose a trip and recover from destination search failure.
        await page.goto(origin + "/");
        await page.click("#new-trip");
        await page.fill("#prompt", "My draft from the small chat");
        await page.click(".chat-head #open-planner");
        await panel.locator(".choose-row").first().click();
        await page.locator(".topbar #open-planner").waitFor();
        assert.equal(await page.inputValue("#prompt"), "My draft from the small chat");
        await page.route("**/api/trips/explore", route => route.fulfill({status:503, json:{detail:"Place search offline"}}), {times:1});
        await panel.getByLabel("Add to day 1").click();
        await picker.getByText("Place search offline").waitFor();
        await press("Custom", picker);
        await panel.getByLabel("Name", {exact:true}).waitFor();
        await page.keyboard.press("Escape");
        await page.goto(url);
        await page.locator(".one-day").first().waitFor();
        await page.getByLabel("Options for this trip").click();
        await press("Copy trip");
        await page.getByRole("heading", {name: "Jaipur trip (copy)"}).waitFor();
        await page.getByLabel("Options for this trip").click();
        await press("Delete trip");
        await press("Delete trip", dialog);
        await page.locator(".saved-trip").waitFor();
        assert.equal(await page.locator(".saved-trip").count(), 1);
        assert.equal(await page.locator(".saved-trip .open-trip").innerText(), "Open trip");
        assert.equal(await page.locator(".saved-trip .trip-facts .trip-fact").count(), 2);
        assert.equal(await page.locator(".atlas-nav [aria-current]").innerText(), "My trips");
        assert.equal(await page.locator(".atlas-nav a[href='/#discover']").innerText(), "Discover");
        await page.goto(origin + "/trips/00000000-0000-4000-8000-000000000000");
        await page.getByText("This trip was not found.").waitFor();
        assert.deepEqual(errors, []);
        console.log("My trips browser checks passed");
    } catch (error) { if (shots) for (const context of browser.contexts()) for (const [at, page] of context.pages().entries()) await page.screenshot({path: path.join(shots, `failed-${at}.png`)}); throw error;
    } finally { await browser.close(); }
}
run().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => server.kill());
