const assert = require("node:assert/strict");
const { webcrypto } = require("node:crypto");
const { readFileSync } = require("node:fs");
const { resolve } = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const cartScript = readFileSync(resolve(__dirname, "../../../app/templates/order/cart.html"), "utf8")
    .match(/<script>([\s\S]+?)<\/script>/)[1];
const statusScript = readFileSync(resolve(__dirname, "../../../app/static/js/order-payment.js"), "utf8");
const STRIPE_URL = "https://checkout.stripe.test/session";
const tick = () => new Promise(resolve => setImmediate(resolve));

function item(bookId, quantity) {
    return {
        book: {
            id: bookId, title: `Книга ${bookId}`, quantity: 5, is_available: true,
            unit_price: "10.00", currency: "USD",
        },
        quantity,
        total_price: (10 * quantity).toFixed(2),
        total_minor_units: 1000 * quantity,
    };
}

function storage() {
    const values = new Map();
    return {
        getItem: key => values.get(key) ?? null,
        setItem: (key, value) => values.set(key, value),
        removeItem: key => values.delete(key),
    };
}

function element(properties = {}) {
    const listeners = {};
    return {
        hidden: true,
        disabled: false,
        ...properties,
        addEventListener: (event, handler) => { listeners[event] = handler; },
        fire: (event, data) => listeners[event]?.(data),
        removeAttribute(name) { delete this[name]; },
    };
}

async function openCart({ items, sessionStorage, order, customerId = 12 }) {
    let checkout;
    const submissions = [];
    const root = {
        querySelectorAll: () => [],
        set innerHTML(html) {
            this.html = html;
            checkout = null;
        },
    };
    const location = { reloads: 0, reload() { this.reloads++; } };
    const window = element();
    await vm.runInNewContext(cartScript, {
        requireAuth: async () => "test-token",
        tokenPayload: () => ({ sub: customerId }),
        document: {
            getElementById(id) {
                if (id === "cart-content") return root;
                if (id === "checkout-btn" && root.html.includes('id="checkout-btn"')) {
                    return { addEventListener: (_event, handler) => { checkout = handler; } };
                }
                return null;
            },
        },
        apiFetch: async (path, options) => {
            if (path === "/books/cart/by/user") return { items, currency: "USD" };
            assert.equal(path, "/orders");
            submissions.push({
                key: options.headers["Idempotency-Key"],
                items: JSON.parse(JSON.stringify(options.json.items)),
            });
            return order();
        },
        sessionStorage,
        location,
        window,
        crypto: webcrypto,
        toast() {},
        fmtPrice: String,
        esc: String,
        emptyState: (_icon, message) => message,
    });
    return {
        root,
        location,
        submissions,
        restore: () => window.fire("pageshow", { persisted: true }),
        pay: () => checkout(),
    };
}

async function openStatus({ orderId, sessionStorage, responses, customerId = 12 }) {
    const elements = {
        "order-checkout-status": element({ dataset: { orderId: String(orderId) } }),
        "checkout-status-message": element(),
        "checkout-resume": element(),
        "checkout-refresh": element(),
        "checkout-retry": element(),
    };
    const window = element();
    const location = {};
    const requests = [];
    vm.runInNewContext(statusScript, {
        document: { getElementById: id => elements[id] },
        window,
        location,
        sessionStorage,
        requireAuth: async () => "test-token",
        tokenPayload: () => ({ sub: customerId }),
        apiFetch: async (path, { method, auth }) => {
            requests.push({ path, method, auth });
            return { order_id: orderId, ...responses.shift() };
        },
    });
    await tick();
    return {
        location,
        requests,
        message: elements["checkout-status-message"],
        resume: elements["checkout-resume"],
        retry: elements["checkout-retry"],
        refresh: elements["checkout-refresh"],
        async restore() {
            window.fire("pageshow", { persisted: true });
            await tick();
        },
    };
}

test("повтор после потери ответа использует снимок, а после завершения покупка получает новый ключ", async () => {
    const sessionStorage = storage();
    const initialItems = [{ book_id: 1, quantity: 2 }];
    const first = await openCart({ items: [item(1, 2)], sessionStorage, order() {
        throw new Error("Потерянный ответ");
    } });
    await first.pay();
    const previousKey = first.submissions[0].key;
    assert.match(previousKey, /^[0-9a-f]{32}$/);
    assert.deepEqual(first.submissions, [{ key: previousKey, items: initialItems }]);

    const changed = await openCart({ items: [item(2, 1)], sessionStorage, order() {
        return { order_id: 3, checkout_url: null, order_status: "pending", payment_status: "pending" };
    } });
    assert.match(changed.root.html, /Продолжить оформление/);
    await changed.pay();
    assert.deepEqual(changed.submissions, [{ key: previousKey, items: initialItems }]);
    assert.equal(changed.location.href, "/orders/3");

    const empty = await openCart({ items: [], sessionStorage });
    assert.match(empty.root.html, /href="\/orders\/3">Открыть заказ №3/);
    assert.deepEqual(empty.submissions, []);
    const paid = await openStatus({
        orderId: 3, sessionStorage,
        responses: [{ status: "paid", checkout_url: null, can_retry_checkout: false }],
    });
    assert.match(paid.message.textContent, /Заказ №3\. Заказ оплачен/);
    empty.restore();
    assert.equal(empty.location.reloads, 1);

    const updated = await openCart({ items: [item(1, 2)], sessionStorage, order() {
        return { order_id: 4, checkout_url: STRIPE_URL, order_status: "pending", payment_status: "pending" };
    } });
    assert.match(updated.root.html, /Оформить заказ/);
    await updated.pay();
    assert.notEqual(updated.submissions[0].key, previousKey);
    assert.deepEqual(updated.submissions[0].items, initialItems);
    assert.equal(updated.location.href, STRIPE_URL);
    updated.restore();
    assert.equal(updated.location.reloads, 0);
    assert.match(updated.root.html, /href="\/orders\/4">Открыть заказ №4/);
    assert.equal(updated.submissions.length, 1);
});

test("отложенное оформление повторяется для того же заказа и при возврате обновляет статус", async () => {
    const sessionStorage = storage();
    const key = "bookshop_checkout:12";
    sessionStorage.setItem(key, JSON.stringify({ key: "key", orderId: 3, items: [{ book_id: 1, quantity: 1 }] }));
    const status = await openStatus({
        orderId: 3,
        sessionStorage,
        responses: [
            { status: "pending", checkout_url: null, can_retry_checkout: true },
            { status: "pending", checkout_url: STRIPE_URL, can_retry_checkout: false },
            { status: "pending", checkout_url: STRIPE_URL, can_retry_checkout: false },
            { status: "paid", checkout_url: null, can_retry_checkout: false },
        ],
    });
    assert.match(status.message.textContent, /Ожидаем подтверждения/);
    assert.equal(status.retry.hidden, false);
    assert.equal(status.resume.hidden, true);

    await status.retry.fire("click");
    assert.equal(status.location.href, STRIPE_URL);
    assert.equal(status.retry.hidden, true);
    assert.notEqual(sessionStorage.getItem(key), null);

    await status.restore();
    assert.equal(status.resume.hidden, false);
    assert.equal(status.resume.href, STRIPE_URL);
    assert.equal(status.retry.hidden, true);

    await status.refresh.fire("click");
    assert.match(status.message.textContent, /Заказ оплачен/);
    assert.equal(status.resume.hidden, true);
    assert.equal(status.resume.href, undefined);
    assert.equal(status.refresh.hidden, true);
    assert.equal(sessionStorage.getItem(key), null);
    assert.deepEqual(status.requests, [
        { path: "/orders/3/status", method: "GET", auth: "required" },
        { path: "/orders/3/checkout", method: "POST", auth: "required" },
        { path: "/orders/3/status", method: "GET", auth: "required" },
        { path: "/orders/3/status", method: "GET", auth: "required" },
    ]);
});

test("попытка другого покупателя не возобновляет сохранённый заказ", async () => {
    const sessionStorage = storage();
    const first = await openCart({ items: [item(1, 1)], sessionStorage, order() {
        return { order_id: 3, checkout_url: null, order_status: "pending", payment_status: "pending" };
    } });
    await first.pay();

    const second = await openCart({ items: [item(2, 1)], sessionStorage, customerId: 13, order() {
        return { order_id: 4, checkout_url: null, order_status: "pending", payment_status: "pending" };
    } });
    assert.match(second.root.html, /Оформить заказ/);
    await second.pay();
    assert.notEqual(second.submissions[0].key, first.submissions[0].key);
    assert.deepEqual(second.submissions[0].items, [{ book_id: 2, quantity: 1 }]);
});
