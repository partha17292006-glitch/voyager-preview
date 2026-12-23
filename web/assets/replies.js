"use strict";

// Parse Markdown locally. Only construct known DOM elements. Model HTML, images
// and arbitrary attributes never become active page content.
function replyBody(text) {
    const body = create("div", "assistant-copy");
    try {
        appendReplyTokens(body, window.marked.lexer(text, {gfm: true}));
    } catch {
        body.replaceChildren(create("p", "", text));
    }
    return body;
}

function appendReplyTokens(parent, tokens) {
    const tags = {paragraph: "p", strong: "strong", em: "em", del: "del", blockquote: "blockquote",
        list_item: "li", br: "br", hr: "hr", codespan: "code", code: "pre"};
    for (const token of tokens) {
        if (token.type === "space") continue;
        if (token.type === "table") {
            const wrap = create("div", "result-table-wrap reply-table-wrap");
            wrap.tabIndex = 0;
            wrap.setAttribute("role", "region");
            wrap.setAttribute("aria-label", token.header.map(cell => cell.text).join(", "));
            const table = create("table", "result-table reply-table");
            for (const [section, rows] of [["thead", [token.header]], ["tbody", token.rows]]) {
                const group = create(section);
                for (const row of rows) {
                    const tr = create("tr");
                    for (const value of row) {
                        const cell = create(section === "thead" ? "th" : "td");
                        if (section === "thead") cell.scope = "col";
                        appendReplyTokens(cell, value.tokens);
                        tr.append(cell);
                    }
                    group.append(tr);
                }
                table.append(group);
            }
            wrap.append(table);
            parent.append(wrap);
            continue;
        }
        let tag = tags[token.type];
        if (token.type === "list") tag = token.ordered ? "ol" : "ul";
        if (token.type === "heading") tag = "h" + Math.min(4, Math.max(2, token.depth));
        const url = token.type === "link" && safeSource(token.href);
        if (url) tag = "a";
        if (!tag) {
            if (token.tokens) appendReplyTokens(parent, token.tokens);
            else parent.append(document.createTextNode(token.text ?? token.raw ?? ""));
            continue;
        }
        const element = create(tag);
        if (url) {
            element.href = url;
            element.target = "_blank";
            element.rel = "noopener noreferrer";
        }
        if (tag === "ol") element.start = token.start;
        if (token.items || token.tokens) appendReplyTokens(element, token.items || token.tokens);
        else if (token.text) element.textContent = token.text;
        parent.append(element);
    }
}

function flightDay(result) {
    if (result.section !== "flight" || !result.options?.length || result.status !== "ok") return null;
    const dates = new Set(result.options.map(o => o.departure?.slice(0, 10)));
    return dates.size === 1 ? [...dates][0] : null;
}

function flightDisclosure(result, section) {
    const details = create("details", "flight-disclosure");
    const summary = create("summary");
    const options = result.options;
    const priced = options.filter(o => Number.isFinite(o.price));
    const lowest = priced.reduce((best, o) => !best || o.price < best.price ? o : best, null);
    summary.append(create("strong", "", shortDate(flightDay(result))),
        create("span", "flight-count", options.length + (options.length === 1 ? " flight" : " flights")));
    if (lowest && priced.every(o => o.currency === lowest.currency)) {
        summary.append(create("span", "flight-minimum", "From " + optionPrice(lowest)));
    }
    details.append(summary, section);
    return details;
}
