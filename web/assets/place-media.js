"use strict";
// Shared by chat, standalone finders and saved trip views. Never parse provider HTML.
window.PlaceView = (() => {
    const node = (tag, css, text) => {
        const result = document.createElement(tag);
        result.className = css;
        if (text) result.textContent = text;
        return result;
    };

    function safe(value, photo = false) {
        if (typeof value !== "string" || value.length > 2048 || !/^https:\/\//i.test(value)
            || /[\s\\\u0000-\u001f]/.test(value)) return null;
        try {
            const url = new URL(value);
            if (url.username || url.password || url.port || !url.hostname) return null;
            if (photo && !/(^|\.)(googleusercontent|gstatic|bstatic)\.com$/.test(url.hostname)) return null;
            return url.href;
        } catch { return null; }
    }

    function links(item, label) {
        const media = item.media;
        const source = item.source_url || item.url || media?.source_url;
        const sources = [[media?.website_url, "Website"],
            [source, source === media?.maps_url ? label + " on map" : label], [media?.maps_url, "Map"]];
        if (item.kind === "activity" && Array.isArray(item.guide_urls)) {
            for (const value of item.guide_urls) {
                const href = safe(value);
                if (href) sources.push([href, "Guide · " + new URL(href).hostname.replace(/^www\./, "")]);
            }
        }
        if (item.kind === "activity" && item.photo?.credit)
            sources.push([item.photo.credit, "Photo credit"]);
        const seen = new Set(), group = node("div", "place-links");
        for (const [value, title] of sources) {
            const href = safe(value);
            if (!href || seen.has(href)) continue;
            seen.add(href);
            const a = node("a", "source-link", title);
            a.href = href;
            a.target = "_blank";
            a.rel = "noopener noreferrer";
            a.setAttribute("aria-label", title + " · " + item.title + " (opens in a new tab)");
            group.append(a);
        }
        return group;
    }

    function button(css, name, text, click) {
        const b = node("button", css, text);
        b.type = "button";
        b.setAttribute("aria-label", name);
        b.onclick = click;
        return b;
    }

    function image(alt, lazy) {
        const img = node("img", "place-image");
        img.alt = alt;
        img.referrerPolicy = "no-referrer";
        img.decoding = "async";
        if (lazy) img.loading = "lazy";
        return img;
    }

    function gallery(item, label, photos, index) {
        const dialog = node("dialog", "place-gallery");
        dialog.setAttribute("aria-label", "Photos of " + item.title);
        const head = node("div", "place-gallery-head");
        const heading = node("div", "place-gallery-title");
        heading.append(node("h2", "", item.title), node("span", "place-credit",
            item.kind === "hotel" ? "Photos via Google Hotels" : item.photo ? "Wikimedia Commons" : "Photos via Google"));
        head.append(heading, button("", "Close photos", "×", () => dialog.close()));
        const frame = node("div", "place-frame");
        const count = node("span", "place-counter");
        count.setAttribute("aria-live", "polite");
        const controls = node("div", "place-controls");
        const move = step => {
            index = (index + step + photos.length) % photos.length;
            const photo = photos[index];
            count.textContent = (index + 1) + " / " + photos.length;
            const img = image(item.title + " · " + count.textContent, false);
            frame.replaceChildren(img);
            img.onerror = () => {
                if (img.parentNode !== frame) return;
                if (img.src !== photo.thumb) img.src = photo.thumb;
                else frame.replaceChildren(node("span", "", "Photo unavailable"));
            };
            img.src = photo.full || photo.thumb;
        };
        if (photos.length > 1) {
            controls.append(button("", "Previous photo", "‹", () => move(-1)), count,
                button("", "Next photo", "›", () => move(1)));
            dialog.onkeydown = event => {
                if (event.key === "ArrowLeft") move(-1);
                if (event.key === "ArrowRight") move(1);
            };
        }
        const foot = node("div", "place-gallery-foot");
        foot.append(links(item, label), controls);
        dialog.append(head, frame, foot);
        dialog.onclose = () => dialog.remove();
        dialog.onclick = event => {
            if (event.target !== dialog) return;
            const box = dialog.getBoundingClientRect();
            if (event.clientX < box.left || event.clientX > box.right ||
                event.clientY < box.top || event.clientY > box.bottom) dialog.close();
        };
        document.body.append(dialog);
        move(0);
        dialog.showModal();
    }

    function attach(host, item, label = "View place", actions = host) {
        const photos = Array.isArray(item.media?.photos) ? item.media.photos.slice(0, 5)
            .map(p => ({thumb: safe(p?.thumbnail, true), full: safe(p?.original, true)})).filter(p => p.thumb) : [];
        const wiki = item.kind === "activity" && safe(item.photo?.url);
        if (wiki && /^https:\/\/(thumb|upload)\.wikimedia\.org\/wikipedia\/commons\//.test(wiki)
            && safe(item.photo.credit)?.startsWith("https://commons.wikimedia.org/wiki/File:")) {
            photos.unshift({thumb: wiki, full: null});
        }
        const group = links(item, label);
        if (group.childElementCount) actions.append(group);
        if (!photos.length) return host;
        const img = image("", true);
        const open = button("place-photo", "View photos of " + item.title, "", () => gallery(item, label, photos.slice(), 0));
        open.setAttribute("aria-haspopup", "dialog");
        const badge = node("span", "place-badge");
        open.append(img, badge);
        host.classList.add("with-photo");
        if (item.kind === "hotel") host.classList.add("stay-photo");
        host.prepend(open);
        const show = () => {
            badge.textContent = photos.length > 1 ? photos.length + " photos" : "⤢";
            img.src = photos[0].thumb;
        };
        img.onload = () => open.classList.add("loaded");
        img.onerror = () => {
            photos.shift();
            if (photos.length) show();
            else {
                open.remove();
                host.classList.remove("with-photo", "stay-photo");
            }
        };
        show();
        return host;
    }
    return {attach, safe};
})();
