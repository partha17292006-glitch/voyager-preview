"use strict";
const form = document.querySelector("#access");
const reveal=document.querySelector("#reveal");
function showPassword(on) {
    form.elements.password.type=on ? "text" : "password";
    reveal.textContent=on ? "Hide" : "Show";
    reveal.setAttribute("aria-pressed",String(on));
}
reveal.onclick=()=>showPassword(form.elements.password.type==="password");
let mode = "login";
const modes = {
    login: ["Welcome back", "Sign in to revisit your trips and saved places.", "Sign in"],
    signup: ["Join Voyager", "Enter your invite code and choose a password with at least 12 characters.", "Create account"],
    recover: ["Recover your account", "Enter your saved recovery code and a new password of at least 12 characters. This signs you out on other devices.", "Reset password"]
};
const error = document.querySelector("#access-error");
for (const button of document.querySelectorAll("[data-mode]")) button.onclick = () => {
    mode = button.dataset.mode;
    showPassword(false);
    if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
        form.animate([{opacity:.45,transform:"translateY(5px)"},{opacity:1,transform:"none"}],
            {duration:220,easing:"ease-out"});
    }
    for (const el of document.querySelectorAll("[data-mode]")) el.hidden = el.dataset.mode === mode;
    ["title","intro","submit"].forEach((id,i) => document.getElementById(id).textContent = modes[mode][i]);
    document.querySelector("#password-label").textContent = mode === "login" ? "Password" : "New password";
    document.querySelector("#code-row").hidden = mode === "login";
    document.querySelector("#code-label").textContent = mode === "signup" ? "Invite code" : "Recovery code";
    form.elements.code.required = mode !== "login";
    form.elements.password.minLength = mode === "login" ? 1 : 12;
    form.elements.password.autocomplete = mode === "login" ? "current-password" : "new-password";
    error.textContent = form.elements.password.value = form.elements.code.value = "";
};
form.onsubmit = async event => {
    event.preventDefault();
    error.textContent = "";
    const body = JSON.stringify(Object.fromEntries(new FormData(form)));
    form.querySelectorAll("button").forEach(el => el.disabled = true);
    try {
        const response = await fetch("/account/access/" + mode, {method:"POST",
            headers:{"Content-Type":"application/json","X-Voyager":"1"}, body});
        const data = await response.json();
        if (!response.ok) { error.textContent = data.detail; return; }
        form.reset();
        if (!data.recovery_code) return location.replace("/");
        form.hidden = true;
        document.querySelector("#secret").textContent = data.recovery_code;
        document.querySelector("#recovery").hidden = false;
    } catch { error.textContent = "Could not reach Voyager. Please try again."; }
    finally { form.querySelectorAll("button").forEach(el => el.disabled = false); }
};
window.addEventListener("pagehide", () => { document.querySelector("#secret").textContent = ""; form.reset(); });
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
