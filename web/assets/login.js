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
    login: ["Welcome back", "Log in to see your trips and saved places.", "Log in"],
    signup: ["Create your account", "It’s free. Choose a new password with at least 12 characters, not your Google password.", "Create account"],
    recover: ["Reset your password", "Enter the recovery code you saved when you signed up, and a new password of at least 12 characters.", "Reset password"],
    join: ["Choose a username", "You’re signed in with Google. Pick a name for your Voyager account.", "Finish"]
};
const error = document.querySelector("#access-error");
const byId = id => document.getElementById(id);
let google = false;

function row(id, name, on) {
    byId(id).hidden = !on;
    form.elements[name].required = on;
}
function show(next) {
    mode = next;
    const naming = mode === "signup" || mode === "join";
    showPassword(false);
    for (const el of document.querySelectorAll("[data-mode]")) el.hidden = el.dataset.mode === mode;
    ["title","intro","submit"].forEach((id,i) => byId(id).textContent = modes[mode][i]);
    byId("google-row").hidden = !google || !["login","signup"].includes(mode);
    byId("name-label").textContent = naming ? "Username" : "Email or username";
    byId("password-label").textContent = mode === "login" ? "Password" : "New password";
    byId("code-label").textContent = mode === "signup" ? "Owner code" : "Recovery code";
    row("email-row", "email", mode === "signup");
    row("password-row", "password", mode !== "join");
    row("code-row", "code", mode === "recover");
    const name = form.elements.username, password = form.elements.password;
    if (naming) { name.pattern = "[a-zA-Z0-9_.\\-]+"; name.maxLength = 40; }
    else { name.removeAttribute("pattern"); name.maxLength = 254; }
    name.title = naming ? "3–40 letters, numbers, dots, underscores or dashes" : "";
    password.minLength = mode === "login" ? 1 : 12;
    password.autocomplete = mode === "login" ? "current-password" : "new-password";
    error.textContent = password.value = form.elements.code.value = "";
}
for (const button of document.querySelectorAll("[data-mode]")) button.onclick = () => {
    show(button.dataset.mode);
    if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
        form.animate([{opacity:.45,transform:"translateY(5px)"},{opacity:1,transform:"none"}],
            {duration:220,easing:"ease-out"});
    }
};
form.onsubmit = async event => {
    event.preventDefault();
    error.textContent = "";
    const values = Object.fromEntries(new FormData(form));
    const body = JSON.stringify(mode === "join" ? {username: values.username} : values);
    form.querySelectorAll("button").forEach(el => el.disabled = true);
    try {
        const response = await fetch(mode === "join" ? "/account/google/join" : "/account/access/" + mode, {method:"POST",
            headers:{"Content-Type":"application/json","X-Voyager":"1"}, body});
        const data = await response.json();
        if (!response.ok) {
            error.textContent = data.detail;
            if (mode === "signup" && response.status === 403) row("code-row", "code", true);  // a new site's first account
            return;
        }
        form.reset();
        if (!data.recovery_code) return location.replace("/");
        form.hidden = true;
        document.querySelector("#secret").textContent = data.recovery_code;
        document.querySelector("#recovery").hidden = false;
    } catch { error.textContent = "Could not reach Voyager. Please try again."; }
    finally { form.querySelectorAll("button").forEach(el => el.disabled = false); }
};
const outcome = new URLSearchParams(location.search).get("google");
if (outcome) history.replaceState(null, "", "/");
show(outcome === "new" ? "join" : "login");
if (outcome === "failed") error.textContent = "Google sign-in did not finish. Please try again.";
if (outcome === "off") error.textContent = "This account is turned off. Please contact the site owner.";
fetch("/account/options").then(response => response.json()).then(options => {
    google = options.google === true;
    byId("google-row").hidden = !google || !["login","signup"].includes(mode);
}).catch(() => {});
window.addEventListener("pagehide", () => { document.querySelector("#secret").textContent = ""; form.reset(); });
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
