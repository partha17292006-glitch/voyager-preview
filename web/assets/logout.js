"use strict";
// The form pages show Log out only to someone who is signed in.
(() => {
    const account = document.documentElement.dataset.account;
    if (!account) return;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "log-out";
    button.textContent = "Log out";
    button.onclick = async () => {
        button.disabled = true;
        try {
            const response = await fetch("/account/logout", {method: "POST",
                headers: {"Content-Type": "application/json", "X-Voyager": "1", "X-Voyager-Account": account}});
            if (!response.ok && response.status !== 401) throw new Error("not signed out");
            sessionStorage.clear();
            if (window.BroadcastChannel) new BroadcastChannel("voyager-accounts").postMessage("changed");
            location.replace("/");
        } catch {
            button.disabled = false;
            button.textContent = "Try log out again";
        }
    };
    document.querySelector(".plan-top .back-link, .atlas-footer .back-link").after(button);
})();
