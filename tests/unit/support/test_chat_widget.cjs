const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { resolve } = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = readFileSync(resolve(__dirname, "../../../app/static/js/chat-widget.js"), "utf8");
const tick = () => new Promise(resolve => setImmediate(resolve));

function element(properties = {}) {
    const listeners = {};
    return {
        children: [],
        value: "",
        classList: { toggle() {} },
        querySelectorAll() { return []; },
        ...properties,
        appendChild(child) { this.children.push(child); },
        prepend(...children) { this.children.unshift(...children); },
        replaceChildren(...children) { this.children = children; },
        addEventListener(event, handler) { listeners[event] = handler; },
        fire(event, data) { return listeners[event]?.(data); },
        focus() {},
    };
}

async function openSupport(apiFetch) {
    const elements = new Map();
    const timers = new Map();
    const sockets = [];
    const window = element();
    const tab = element({ dataset: { tab: "support" } });
    const select = (selector) => {
        if (!elements.has(selector)) elements.set(selector, element());
        return elements.get(selector);
    };
    const role = name => select(`[data-role="${name}"]`);
    const root = element({
        querySelector: select,
        querySelectorAll: selector => selector === "[data-tab]" ? [tab] : [],
    });
    class Socket {
        static OPEN = 1;
        readyState = 0;
        sent = [];
        constructor(url) {
            this.url = new URL(url);
            sockets.push(this);
        }
        open() { this.readyState = Socket.OPEN; }
        send(text) { this.sent.push(text); }
        receive(type, data) { this.onmessage({ data: JSON.stringify({ type, data }) }); }
        close(code = 1006, reason = "") {
            this.readyState = 3;
            this.onclose({ code, reason });
        }
    }

    let timerId = 0;
    let rootCreated = false;
    const document = element({
        body: element(),
        createElement() {
            if (rootCreated) return element();
            rootCreated = true;
            return root;
        },
        createTextNode: textContent => ({ textContent }),
    });
    vm.runInNewContext(script, {
        apiFetch,
        document,
        location: { pathname: "/", protocol: "https:", host: "bookshop.test" },
        window, URLSearchParams, WebSocket: Socket,
        API: "/api", getToken: () => "token", refreshAccessToken: async () => "token",
        esc: String,
        setTimeout(callback, delay) {
            timers.set(++timerId, { callback, delay });
            return timerId;
        },
        clearTimeout: id => timers.delete(id),
    });
    select(".cw-fab").fire("click");
    await tab.fire("click");
    await tick();
    return {
        role, sockets, timers, window,
        async retry(expectedDelay) {
            const [[id, { callback, delay }]] = timers;
            assert.equal(delay, expectedDelay);
            timers.delete(id);
            callback();
            await tick();
        },
    };
}

function history(socket, status = "assigned") {
    socket.open();
    socket.receive("history", { chat_id: 7, status, status_version: 2, messages: [] });
}

test("reconnects to the same chat with backoff and keeps the unsent draft", async () => {
    const widget = await openSupport();
    const input = widget.role("support-input");
    const send = widget.role("support-send");
    history(widget.sockets[0]);
    input.value = "Черновик";
    widget.sockets[0].close();
    assert.match(widget.role("status").textContent, /Восстанавливаем/);
    assert.equal(send.disabled, true);
    input.fire("keydown", { key: "Enter" });
    await widget.retry(1000);
    assert.equal(widget.sockets[1].url.searchParams.get("resume_chat_id"), "7");
    widget.sockets[1].close();
    await widget.retry(2000);
    widget.sockets[2].open();
    assert.equal(send.disabled, true);
    history(widget.sockets[2], "queued");
    assert.equal(input.value, "Черновик");
    assert.equal(send.disabled, false);
    assert.deepEqual(widget.sockets[2].sent, []);
    send.fire("click");
    assert.deepEqual(widget.sockets[2].sent, ["Черновик"]);
    assert.equal(input.value, "");

    widget.sockets[2].close();
    widget.window.fire("online");
    await tick();
    assert.equal(widget.sockets.length, 4);
    widget.sockets[3].close(1000, "chat closed");
    assert.equal(widget.role("status").textContent, "Чат завершён");
    assert.equal(widget.timers.size, 0);
    send.fire("click");
    await tick();
    assert.equal(widget.sockets[4].url.searchParams.has("resume_chat_id"), false);
});

test("loads archived chats on demand and returns to the live chat with its draft", async () => {
    const requests = [];
    const widget = await openSupport(async (path) => {
        requests.push(path);
        if (path === "/support/history") {
            return { chats: [{ id: 2, closed_at: "2026-12-01T10:00:00Z" }], next_before_id: null };
        }
        return { messages: [{ id: 3, sender: "user", content: "Прошлое обращение" }], next_before_id: null };
    });
    history(widget.sockets[0], "bot");
    widget.role("support-input").value = "Черновик";
    assert.deepEqual(requests, []);
    widget.role("support-history-open").fire("click");
    await tick();
    const body = widget.role("support-history-body");
    body.children[0].fire("click");
    await tick();
    assert.deepEqual(requests, ["/support/history", "/support/chats/2/messages"]);
    assert.equal(body.children[0].children[0].textContent, "Прошлое обращение");
    widget.role("support-history-back").fire("click");
    await tick();
    widget.role("support-history-back").fire("click");
    assert.equal(widget.role("support-live").hidden, false);
    assert.equal(widget.role("support-input").value, "Черновик");
    assert.equal(widget.sockets.length, 1);
});
