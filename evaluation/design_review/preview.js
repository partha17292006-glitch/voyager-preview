"use strict";
// These changes are confined to review frames. No provider, sign-in or write requests.
(() => {
    const root = document.documentElement;
    const {screen, design} = root.dataset;
    const params = new URLSearchParams(location.search);
    const host = document.getElementById("trip-panel");
    const one = selector => document.querySelector(selector);
    const notify = message => {
        if (parent !== window) parent.postMessage(message, location.origin);
    };
    const theme = mode => {
        root.dataset.theme = mode;
        document.querySelectorAll(".theme-toggle").forEach(button => {
            button.setAttribute("aria-pressed", String(mode === "dark"));
            button.title = mode === "dark" ? "Switch to light mode" : "Switch to dark mode";
        });
    };
    window.addEventListener("message", event => {
        if (event.source === parent && event.origin === location.origin && ["dark","light"].includes(event.data?.theme))
            theme(event.data.theme);
    });
    const add = (tag, cls, words) => {
        const node = document.createElement(tag);
        node.className = cls;
        node.textContent = words;
        return node;
    };
    if (design === "figma") {
        if (one("#sidebar #new-trip")) one("#new-trip").replaceChildren("New AI chat",glyph("plus"));
        if (screen === "home") {
            const copy = one(".hero-content");
            copy.prepend(add("span","kicker","The Voyager travel journal"));
            one(".hero p").textContent = "Plan the whole trip, or just find the best way there.";
            const start = add("a","journal-start","Plan my trip");
            start.href="/plan";
            copy.append(start);
            one("#suggestions-title").textContent="Need ideas?";
            one(".inspiration").prepend(add("span","kicker","The shortlist"));
            one("#all-places").textContent="View all destinations";
            const chat=add("button","plan-chat","Plan with AI");
            chat.prepend(glyph("chat"));
            chat.onclick=()=>one("#new-trip").click();
            one(".topbar-inner").append(chat);
        }
        if (screen === "login") {
            const photo = add("img","inset-photo","");
            photo.src="/assets/amalfi-coast.webp";
            photo.alt="Amalfi Coast, Italy";
            one(".coast .brand").after(photo);
            one(".login-caption p").textContent="Amalfi Coast, Italy";
        }
        if (screen === "plan") {
            one(".plan-guide p").textContent="Leave optional fields empty to skip them. Fill one in and every plan must follow it.";
        }
    }

    if (screen === "workspace") {
        // The real trip panel attaches its own stylesheet in a shadow root.
        if (design==="figma" && host.shadowRoot) {
            const dock = document.createElement("link");
            dock.rel="stylesheet";
            dock.href="/review/dock.css";
            host.shadowRoot.append(dock);
        }
    }
    if (screen === "login") {
        document.querySelectorAll("input").forEach(input => {
            input.disabled=true;
            input.autocomplete="off";
        });
    }
    document.addEventListener("DOMContentLoaded", () => {
        if (screen === "home" || screen === "discover") {
            setFullChat(false);
            render();
        }
        if (screen === "discover") {
            showPlaces();
            one("#plan-dialog").addEventListener("close",()=>notify({screen:"home"}));
        }
        theme(params.get("theme")==="dark"?"dark":"light");
    });
    const pages = {"/":"home","/plan":"plan","/trips":"trips","/#discover":"discover"};
    document.addEventListener("submit",event=>{
        event.preventDefault();
        event.stopImmediatePropagation();
        notify({info:"This is a design preview. No information was submitted."});
    }, true);
    document.addEventListener("click",event=>{
        const control=event.composedPath().find(node=>node.matches?.("a,button"));
        if (!control) return;
        const href=control.getAttribute("href");
        const target=pages[href] || (href?.startsWith("/trips/")?"workspace":null) ||
            (control.matches("#browse,#all-places")?"discover":null) ||
            (control.matches("#my-trips")?"trips":null) ||
            (control.matches("#home,[data-go=home]")?"home":null);
        const block=()=>{event.preventDefault();event.stopImmediatePropagation();};
        if (control.matches(".theme-toggle")) {
            block();
            const mode=root.dataset.theme==="light"?"dark":"light";
            theme(mode);
            notify({theme:mode});
        } else if (target) {
            block();
            notify({screen:target});
        } else if (href || control.matches("#logout,[data-go=logout],.log-out,#submit,#new-trip,.save-place,.guide-actions button")) {
            block();
            notify({info:"This action is available in Voyager. The comparison uses sample data."});
        }
    },true);
})();
