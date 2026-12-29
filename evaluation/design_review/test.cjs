// Run against serve.py with node evaluation/design_review/test.cjs.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
(async()=>{
    const browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL||"chrome"});
    try {
        const page=await browser.newPage({viewport:{width:1600,height:940},deviceScaleFactor:.75,reducedMotion:"reduce"});
        page.setDefaultTimeout(5000);
        const issues=[];
        page.on("pageerror",error=>issues.push(error.message));
        page.on("response",r=>{if(r.status()>=400) issues.push(r.url()+" "+r.status());});
        const snap=async name=>{
            if(process.env.REVIEW_SHOTS) await page.screenshot({path:process.env.REVIEW_SHOTS+"/"+name+".png"});
        };
        await page.goto("http://127.0.0.1:8026/");
        const panes = ["current","figma"].map(id=>page.frameLocator('[data-version="'+id+'"] iframe'));
        for(const size of ["desktop","phone"]){
            await page.click("#"+size);
            for(const [name,selector] of Object.entries({home:".hero",discover:".guide-banner",trips:".saved-trip",plan:"#plan-form",workspace:".cover",login:".google-button"})){
                await page.click('[data-screen="'+name+'"]');
                for(const frame of panes){
                    await frame.locator('html[data-screen="'+name+'"] '+selector).first().waitFor();
                    assert(await frame.locator("html").evaluate(root=>{
                        const box=root.querySelector("dialog[open]")||root;
                        return box.scrollWidth<=box.clientWidth+1;
                    }),"Frame overflow "+name);
                }
                // The selected layout uses the typography from the Figma preview.
                const heading = {home:".hero h1",discover:".guide-banner h2",trips:".trips-head h1",
                    plan:".plan-hero h1",workspace:".cover h1",login:"#access h1"}[name];
                const styles = await Promise.all(panes.map(frame=>frame.locator(heading).evaluate(node=>{
                    const s=getComputedStyle(node);
                    return [s.fontFamily,s.fontWeight,s.fontSize,s.letterSpacing,s.lineHeight];
                })));
                assert.deepEqual(styles[0],styles[1],name+" typography at "+size);
                await page.waitForTimeout(200);
                await snap(name+"-"+size);
                assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
                await page.click("#theme");
                for(const frame of panes) await frame.locator('html[data-theme="dark"]').waitFor();
                await snap(name+"-dark-"+size);
                await page.click("#theme");
            }
        }
        await page.click("#desktop");
        await page.click('[data-screen="home"]');
        for(const frame of panes) await frame.locator(".hero").waitFor();
        await page.click('[data-version="figma"] .choose');
        await page.click('[data-version="figma"] .expand');
        assert.equal(await page.locator("article:visible").count(),1);
        await page.click(".large .expand");
        await panes[1].locator(".journal-start").click();
        for(const frame of panes) await frame.locator("#plan-form").waitFor();
        await page.click('[data-version="current"] .choose');
        await page.click('[data-screen="workspace"]');
        for(const frame of panes) await frame.locator(".cover").waitFor();
        await page.click('[data-screen="home"]');
        for(const frame of panes) await frame.locator(".hero").waitFor();
        await page.reload();
        assert.equal(await page.innerText("#count"),"2 / 6");
        await page.click("#summary");
        assert.match(await page.innerText("#list"),/B · Figma/);
        await page.click("#close");
        await page.setViewportSize({width:375,height:820});
        await page.click("#phone");
        assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
        await snap("small");
        assert.deepEqual(issues,[]);
        console.log("Verified all six pairs at desktop and phone sizes, both themes, navigation, expand and saved picks.");
    } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1});
