const assert = require("node:assert/strict");
const { webcrypto } = require("node:crypto");
const { readFileSync } = require("node:fs");
const { resolve } = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = readFileSync(resolve(__dirname, "../../../app/templates/order/cart.html"), "utf8")
    .match(/<script>([\s\S]+?)<\/script>/)[1];

function item(bookId, quantity) {
    return {
        book: {
            id: bookId, title: `Книга ${bookId}`, quantity: 5, is_available: true,
            unit_price: "10.00", currency: "USD",
        },
        quantity,
        total_price: (10 * quantity).toFixed(2),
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
    const location = {};
    await vm.runInNewContext(script, {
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
        pay: () => checkout(),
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

    const empty = await openCart({ items: [], sessionStorage, order() {
        return { order_id: 3, checkout_url: null, order_status: "paid", payment_status: "success" };
    } });
    await empty.pay();
    assert.deepEqual(empty.submissions, [{ key: previousKey, items: initialItems }]);
    assert.doesNotMatch(empty.root.html, /Продолжить оформление/);

    const updated = await openCart({ items: [item(1, 2)], sessionStorage, order() {
        return { order_id: 4, checkout_url: "https://checkout.stripe.test/session", order_status: "pending", payment_status: "pending" };
    } });
    assert.match(updated.root.html, /Оформить заказ/);
    await updated.pay();
    assert.notEqual(updated.submissions[0].key, previousKey);
    assert.deepEqual(updated.submissions[0].items, initialItems);
    assert.equal(updated.location.href, "https://checkout.stripe.test/session");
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
