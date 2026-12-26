// Exercise a real local FastAPI app, with no production keys or provider traffic.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const { randomBytes } = require("node:crypto");
const { spawn } = require("node:child_process");
const path = require("node:path");
const root = path.resolve(__dirname,"..");
const python = process.env.PYTHON || path.join(root,"venv","Scripts","python.exe");
const owner = randomBytes(32).toString("hex");
const password = randomBytes(18).toString("hex");
const server = spawn(python,["-B","-c",[
    "import uvicorn, socket, sys",
    "sys.path.insert(0,'tests')",
    "from test_accounts import Echo,create_app",
    "sock=socket.socket()",
    "sock.bind(('127.0.0.1',0))",
    "print(sock.getsockname()[1],flush=True)",
    "app=create_app(model=Echo(),database=':memory:',accounts=True,engine='specialists')",
    "uvicorn.Server(uvicorn.Config(app,log_level='error')).run(sockets=[sock])"
].join("\n")],{cwd:root, windowsHide:true,env:{...process.env,PYTHON_DOTENV_DISABLED:"1",
    VOYAGER_OWNER_CODE:owner,VOYAGER_HTTPS:"",RENDER:"",RENDER_EXTERNAL_URL:"",LANGSMITH_TRACING:"false",
    GROQ_API_KEY:"",SERP_API_KEY:"",OPENAI_API_KEY:"",ORS_API_KEY:"",TAVILY_API_KEY:""}});
server.stderr.on("data",data => process.stderr.write(data));
async function run() {
    let browser;
    try {
        const port=await new Promise((resolve,reject)=>{
            server.stdout.once("data",v=>resolve(Number(v.toString().trim())));
            server.once("error",reject);
            server.once("exit",()=>reject(new Error("Test server stopped")));
        });
        const origin="http://127.0.0.1:"+port;
        browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL || "chrome"});
        const page=await browser.newPage();
        const errors=[];
        page.on("pageerror",e=>errors.push(e.message));
        page.setDefaultTimeout(6500);
        await page.goto(origin);
        const checkWidth=async ()=>assert(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
        await checkWidth();
        const signup=async (name,code)=>{
            await page.click('[data-mode="signup"]');
            assert(await page.isHidden("#code-row"),"no guest pass");
            await page.fill('[name="email"]',name+"@example.com");
            await page.fill('[name="username"]',name);
            await page.fill('[name="password"]',password);
            await page.click("#submit");
            if (code) {  // only the very first account of a new site
                await page.waitForSelector("#code-row");
                await page.fill('[name="code"]',code);
                await page.click("#submit");
            }
            await page.waitForSelector("#secret");
            assert((await page.textContent("#secret")).length>24);
            await page.click("#recovery a");
            await page.waitForSelector("#chat-bubble");
        };
        await signup("voyager_owner",owner);
        await page.getByRole("button",{name:"Save Kyoto",exact:true}).click();
        await page.waitForSelector('[aria-label="Unsave Kyoto"]:enabled');
        await page.reload();
        await page.waitForSelector('[aria-label="Unsave Kyoto"]:enabled');
        await page.click("#library-open");
        assert.equal(await page.locator("#plan-body .destination strong").textContent(),"Kyoto");
        await page.click("#plan-close");
        // Trip details is the place to save usual choices.
        await page.click("#chat-bubble");
        await page.click("#chat-expand");
        await page.click("#edit-trip");
        assert.equal(await page.inputValue('#trip-form [name="pace"]'),"balanced");
        await page.selectOption('#trip-form [name="cabin"]',"business");
        await page.click("#save-profile");
        await page.waitForFunction(()=>/saved/i.test(document.getElementById("profile-status").textContent));
        await page.click("#close-trip");
        await page.reload();
        await page.click("#edit-trip");
        assert.equal(await page.inputValue('#trip-form [name="cabin"]'),"business");
        await page.click("#close-trip");
        await page.fill("#prompt","Private owner trip");
        await page.click("#send");
        await page.waitForSelector(".message.assistant");
        await page.reload();
        await page.click(".trip-link");
        await page.waitForSelector(".message.assistant");
        assert((await page.textContent("#messages")).includes("Private owner trip"));
        // Reopened history must show the traveler's words, not text the interface added.
        await page.click("#new-trip");
        await page.fill("#prompt","Delhi to Goa in May");
        await page.click("#send");
        await page.waitForSelector(".message.assistant");
        await page.reload();
        const flights=page.locator(".trip-link").filter({hasText:"Delhi to Goa in May"});
        assert.equal(await flights.innerText(),"Delhi to Goa in May");
        await flights.click();
        await page.waitForSelector(".message.assistant");
        assert.equal(await page.locator(".user-copy").innerText(),"Delhi to Goa in May");
        assert.deepEqual(await page.evaluate(()=>["Use Taj for my trip. My choice is option 2 in view_ab1.","My choice is Goa.","Find flights\nDelhi to Goa"].map(travelerLabel)),
            ["Use Taj for my trip.","My choice is Goa.","Delhi to Goa"]);
        // Delete the open chat from the sidebar: it leaves the list and stays gone after a reload.
        page.once("dialog",dialog=>dialog.accept());
        const goa=page.locator(".trip-row").filter({hasText:"Delhi to Goa in May"});
        await goa.hover();
        await goa.locator(".trip-delete").click();
        await goa.waitFor({state:"detached"});
        assert.equal(await page.locator(".message").count(),0);
        await page.reload();
        await page.locator(".trip-link").filter({hasText:"Private owner trip"}).waitFor();
        assert.equal(await page.locator(".trip-link").filter({hasText:"Delhi to Goa in May"}).count(),0);
        // Cancelling keeps the chat.
        page.once("dialog",dialog=>dialog.dismiss());
        const kept=page.locator(".trip-row").filter({hasText:"Private owner trip"});
        await kept.hover();
        await kept.locator(".trip-delete").click();
        assert.equal(await kept.count(),1);
        await page.click("#account-open");
        await page.getByRole("heading",{name:"Members"}).waitFor();
        assert.equal(await page.getByText("invite").count(),0);
        await page.click("#plan-close");
        await page.click("#logout");
        await page.waitForSelector("#access");
        await page.setViewportSize({width:375,height:780});
        await checkWidth();
        await signup("second_person");
        await page.waitForSelector('[aria-label="Save Kyoto"]:enabled');
        assert(await page.isHidden("#saved-count"));
        await checkWidth();
        await page.click("#menu-button");
        await page.getByText("My account",{exact:true}).waitFor();
        assert(!(await page.textContent("body")).includes("Private owner trip"));
        assert(!(await page.evaluate(()=>JSON.stringify([sessionStorage,localStorage]))).includes("Private owner trip"));
        await checkWidth();
        await page.goto(origin+"/hotels");
        await page.getByRole("button",{name:"Log out"}).click();
        await page.waitForSelector("#access");
        await page.fill('[name="username"]',"second_person@example.com");
        await page.fill('[name="password"]',password);
        await page.click("#submit");
        await page.waitForSelector("#chat-bubble");
        await page.click("#menu-button");
        await page.getByText("My account",{exact:true}).waitFor();
        await page.click("#logout");
        await page.waitForSelector("#access");
        await page.route("**/account/options",route=>route.fulfill({json:{google:true}}));
        await page.goto(origin+"/?google=new");
        assert.equal(await page.textContent("#title"),"Choose a username");
        assert(await page.isHidden("#password-row"));
        await page.goto(origin);
        await page.waitForSelector("#google");
        await checkWidth();
        if (process.env.LOGIN_SHOTS) {
            await page.screenshot({path:process.env.LOGIN_SHOTS+"/login-375.png"});
            await page.setViewportSize({width:1280,height:800});
            await page.click('[data-mode="signup"]');
            await page.waitForTimeout(500);
            await page.screenshot({path:process.env.LOGIN_SHOTS+"/signup-1280.png"});
        }
        assert.deepEqual(errors,[]);
        console.log("Browser passed: owner registration, chat, reload, open sign-up, logout, mobile signup and privacy.");
    } finally { if (browser) await browser.close();server.kill(); }
}
run().catch(e=>{console.error(e);process.exitCode=1;});
