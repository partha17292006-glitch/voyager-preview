// Offline browser contract for the assistant UI. The model and mutation endpoints are synthetic.
const {chromium} = require("playwright-core");
const assert = require("node:assert/strict");
const {randomBytes, randomUUID} = require("node:crypto");
const {spawn} = require("node:child_process");
const path = require("node:path");
const root = path.resolve(__dirname, "..");
const python = process.env.PYTHON || path.join(root, "venv", "Scripts", "python.exe");
const owner = randomBytes(32).toString("hex"), password = randomBytes(18).toString("hex");
const server = spawn(python, ["-B", "-c", [
    "import uvicorn, socket, sys", "sys.path.insert(0,'tests')", "from test_accounts import Echo, create_app",
    "sock=socket.socket()", "sock.bind(('127.0.0.1',0))", "sock.listen()", "print(sock.getsockname()[1],flush=True)",
    "app=create_app(model=Echo(),database=':memory:',accounts=True,engine='assistant')",
    "uvicorn.Server(uvicorn.Config(app,log_level='error')).run(sockets=[sock])"
].join("\n")], {cwd:root, windowsHide:true, env:{...process.env, PYTHON_DOTENV_DISABLED:"1", VOYAGER_OWNER_CODE:owner,
    VOYAGER_HTTPS:"", RENDER:"", RENDER_EXTERNAL_URL:"", LANGSMITH_TRACING:"false", GROQ_API_KEY:"", SERP_API_KEY:"", OPENAI_API_KEY:"", ORS_API_KEY:"", TAVILY_API_KEY:""}});
server.stderr.on("data", data => process.stderr.write(data));

async function run() {
    const port = await new Promise((resolve,reject) => { server.stdout.once("data", data => resolve(+data)); server.once("exit", () => reject(Error("Server stopped"))); });
    const browser = await chromium.launch({channel:process.env.BROWSER_CHANNEL || "chrome"});
    try {
        const context = await browser.newContext({reducedMotion:"reduce"}), page = await context.newPage(), errors = [];
        page.on("pageerror", e => errors.push(e.message)); page.setDefaultTimeout(8000);
        const id=randomUUID(), stop=randomUUID(), day="2027-04-02", origin=`http://127.0.0.1:${port}`;
        const state={id, revision:1, trip:{title:"Delhi trip", destinations:[{name:"Delhi"}], adults:2, child_ages:[], start:day,end:day,notes:"private note",checklist:[{text:"private checklist",done:false}]},
            items:[{id:stop,kind:"place",title:"Museum",day,start:"09:00",end:"10:00",where:"Delhi",note:"private item note",status:"planned",position:0,reference:null}]};
        let sent, result, applied=false, history=false;
        const photo={url:"https://upload.wikimedia.org/wikipedia/commons/a/ab/Fort.jpg",
            credit:"https://commons.wikimedia.org/wiki/File:Fort.jpg"};
        await context.route(photo.url, route => route.fulfill({contentType:"image/svg+xml",
            body:'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>'}));
        await context.route(`**/api/trips/${id}**`, async route => {
            const url=new URL(route.request().url());
            if (url.pathname.endsWith("/assistant/apply") || url.pathname.endsWith("/assistant/undo")) {
                const body=route.request().postDataJSON(), undo=url.pathname.endsWith("/undo");
                assert.equal(body.thread_id,sent.thread_id); assert.equal(body.turn_id,sent.turn_id);
                assert.equal(body.revision,state.revision); applied=!undo; state.revision++;
                state.items[0].day=undo ? day : null;
                return route.fulfill({json:{revision:state.revision,undone:undo}});
            }
            return route.fulfill({json:state});
        });
        await context.route("**/chat/stream", async route => {
            sent=route.request().postDataJSON();
            assert.deepEqual(sent.attachment,{trip_id:id,revision:1,day});
            assert(!JSON.stringify(sent).includes("private"));
            const sections=[{section:"activity",status:"ok",days:[],options:[
                {id:"sight1",kind:"activity",title:"Stone Fort",photo,guide_urls:["https://www.guide.example/fort","javascript:alert(1)"]},
                {id:"sight2",kind:"activity",title:"City Park"}
            ]}];
            result={reply:"Here is a lighter day.",sections,retryable_sections:[],completion:{engine:"assistant",status:"partial"},
                assistant:{links:{"[1] tourism.example":"https://tourism.example/guide","Bad source":"javascript:alert(1)"},
                    notes:["Check opening hours."],routes:[{kind:"walk",minutes:12,legs:[{mode:"walk",start_name:"Museum",end_name:"Garden",minutes:12}],labels:[]}],
                    proposal:{trip_id:id,revision:1,turn_id:sent.turn_id,expires:Math.floor(Date.now()/1000)+600,changes:[{key:stop,title:"Museum",day:null,start:null,end:null}]}}};
            const events=[
                {node:"round",kind:"model",title:"Supervisor"},
                {node:"first",parent:"round",kind:"model_attempt",title:"First request"},
                {node:"retry",parent:"round",kind:"step",title:"Correction"},
                {node:"second",parent:"retry",kind:"model_attempt",title:"Second request"},
            ].map(step=>({type:"step",status:"failed",data:{},...step}));
            events.push({type:"result",response:result});
            const body=events.map((e,i)=>JSON.stringify({...e,turn_id:sent.turn_id,seq:i+1,elapsed_ms:i+1})).join("\n")+"\n";
            return route.fulfill({contentType:"application/x-ndjson",body});
        });
        await context.route("**/account/workspace", async route => {
            if (!history) return route.continue();
            return route.fulfill({json:{username:"traveler",owner:true,library:{versions:[]},revision:0,before:null,trips:[{id:sent.thread_id,title:"Make this lighter"}]}});
        });
        await context.route("**/account/trips/*", route => route.fulfill({json:{before:null,turns:[
            {label:"Make this lighter My choice is r3.2.",data:result},
            {label:"My choice is the second one.",data:result}]}}));
        await page.goto(origin+"/trips");
        await page.click('[data-mode="signup"]'); await page.fill('[name="email"]',"assistant@example.com");
        await page.fill('[name="username"]',"traveler"); await page.fill('[name="password"]',password); await page.click("#submit");
        await page.waitForSelector("#code-row"); await page.fill('[name="code"]',owner); await page.click("#submit");
        await page.click("#recovery a");
        await page.goto(origin+"/#trip="+id);
        const dock=page.locator("#trip-panel");
        await dock.locator(".ask-day").click();
        await dock.getByText("Notes and checklists stay private.",{exact:false}).waitFor();
        await dock.getByText(/child ages.*booking status.*coordinates/).waitFor();
        assert.equal(await page.locator(".assistant-context").isVisible(),false);
        await dock.getByRole("button",{name:"Share with chat",exact:true}).click();
        await page.locator(".assistant-context").getByText(/Delhi.*Day 1/).waitFor();
        await page.getByRole("button",{name:"Remove shared context"}).click();
        assert.equal(await page.locator(".assistant-context").isVisible(),false);
        await dock.locator(".ask-day").click();
        await dock.getByRole("button",{name:"Share with chat",exact:true}).click();
        await page.locator("#prompt").fill("Make this lighter"); await page.locator("#composer").evaluate(form=>form.requestSubmit());
        await page.getByText("Here is a lighter day.").waitFor(); await page.getByText("Check opening hours.").waitFor();
        const guide=page.locator(".option-card").filter({hasText:"Stone Fort"}).getByRole("link",{name:/Guide/});
        assert.equal(await guide.getAttribute("href"),"https://www.guide.example/fort");
        const fort=page.locator(".option-card").filter({hasText:"Stone Fort"});
        assert.equal(await fort.getByRole("link",{name:/Photo credit/}).getAttribute("href"),photo.credit);
        await fort.locator(".save-to-trip").waitFor();
        await fort.locator("img.place-image").scrollIntoViewIfNeeded();
        await fort.locator("img.place-image").evaluate(img=>img.decode());
        assert.equal(await fort.locator("img.place-image").getAttribute("src"),photo.url);
        const citation=page.getByRole("link",{name:/tourism\.example/});
        assert.equal(await citation.getAttribute("href"),"https://tourism.example/guide");
        assert.equal(await page.getByRole("link",{name:/Bad source/}).count(),0);
        assert.equal(await page.locator(".option-card").filter({hasText:"City Park"}).getByRole("link",{name:/Guide/}).count(),0);
        await page.locator(".assistant-route").getByText(/walk.*12 min/i).first().waitFor();
        await page.locator(".assistant-proposal").getByText("Move Museum to Ideas").waitFor();
        assert.equal(applied,false); await page.locator(".assistant-apply").click();
        await page.locator(".assistant-proposal-status").getByText("Change applied.").waitFor(); assert.equal(applied,true);
        await page.locator(".assistant-context").getByText(/Delhi.*Day 1/).waitFor();  // still shared, for the next question
        await page.locator(".assistant-apply").getByText("Undo").click();
        await page.locator(".assistant-proposal-status").getByText("Change undone.").waitFor(); assert.equal(applied,false);
        await page.getByRole("button",{name:"View workflow",exact:true}).first().click();
        assert.equal(await page.locator("#flow-status").innerText(), "Partial results");
        assert.deepEqual(await page.locator("#flow-stats strong").allTextContents(), ["1","2","0","0","2"]);
        await page.click("#flow-close");
        await context.route("**/chat/stream", async route => {
            const {turn_id,attachment}=route.request().postDataJSON();
            assert.deepEqual(attachment,{trip_id:id,revision:3,day});  // Apply and Undo each made a new version
            const event={type:"result",turn_id,seq:1,elapsed_ms:5,response:{
                reply:"No reply after retry.",sections:[],retryable_sections:[],completion:{engine:"assistant",status:"failed"}}};
            return route.fulfill({contentType:"application/x-ndjson",body:JSON.stringify(event)+"\n"});
        });
        await page.locator("#prompt").fill("Any flights in four days?");
        await page.locator("#composer").evaluate(form=>form.requestSubmit());
        await page.getByText("No reply after retry.").waitFor();
        await page.getByRole("button",{name:"View workflow",exact:true}).last().click();
        assert.equal(await page.locator("#flow-status").innerText(),"Failed");
        await page.click("#flow-close");
        history=true; await page.goto(origin+"/");
        await page.getByRole("button",{name:"Make this lighter",exact:true}).click();
        await page.getByText("My choice is the second one.",{exact:true}).waitFor();
        assert.equal(await page.getByText("My choice is r3.2.").count(),0);
        const proposals=page.locator(".assistant-proposal");
        await proposals.first().waitFor();
        const shown=await proposals.count();
        await proposals.first().getByRole("button",{name:"Dismiss"}).click();
        assert.equal(await proposals.count(),shown-1);
        history=false;
        await page.evaluate(() => sessionStorage.setItem("voyager-discuss-"+document.documentElement.dataset.account,"test-handoff-token"));
        await page.goto(origin+"/trips");
        await page.goto(origin+"/#discuss");
        await page.locator(".assistant-context").getByText(/selected search results/).waitFor();
        assert.equal(await page.evaluate(() => sessionStorage.getItem("voyager-discuss-"+document.documentElement.dataset.account)),null);
        assert(!page.url().includes("test-handoff-token"));
        assert.deepEqual(errors,[]); console.log("Assistant browser workflow passed (offline fixtures).");
    } finally { await browser.close(); server.kill(); }
}
run().catch(error => { console.error(error); server.kill(); process.exitCode=1; });
