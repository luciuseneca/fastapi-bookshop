const assert = require("node:assert/strict");
const { webcrypto } = require("node:crypto");
const { readFileSync } = require("node:fs");
const { resolve } = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const app = resolve(__dirname, "../../../app");
const apiScript = readFileSync(resolve(app, "static/js/app.js"), "utf8");
const authScript = readFileSync(resolve(app, "templates/customer/auth.html"), "utf8")
    .match(/<script>([\s\S]+?)<\/script>/)[1];

function storage() {
    const values = new Map();
    return {
        getItem: (key) => values.get(key) ?? null,
        setItem: (key, value) => values.set(key, value),
        removeItem: (key) => values.delete(key),
    };
}

function element() {
    return {
        value: "",
        hidden: false,
        classList: { toggle() {} },
        addEventListener(event, callback) { this[event] = () => callback({ preventDefault() {} }); },
        focus() {},
    };
}

function browser({ fetch, localStorage = storage(), sessionStorage = storage(), authForm = false, next }) {
    const elements = new Map();
    const getElementById = (id) => {
        if (!elements.has(id)) elements.set(id, element());
        return elements.get(id);
    };
    const tabs = ["login", "register"].map(mode => ({ ...element(), dataset: { mode } }));
    getElementById("otp-form").hidden = true;
    const location = {
        origin: "https://shop.example.test",
        search: next === undefined ? "" : `?${new URLSearchParams({ next })}`,
    };
    const context = vm.createContext({
        document: {
            documentElement: { dataset: {} },
            cookie: "csrf_token=test-csrf",
            addEventListener() {},
            getElementById,
            querySelectorAll: () => tabs,
        },
        atob,
        fetch,
        localStorage,
        sessionStorage,
        navigator: {},
        location,
        URL,
        URLSearchParams,
        crypto: webcrypto,
        setInterval: () => 1,
        clearInterval() {},
    });
    vm.runInContext(apiScript, context);
    context.toast = () => {};
    if (authForm) vm.runInContext(authScript, context);
    return { context, getElementById, localStorage, sessionStorage, location, tabs };
}

function jwt(marker) {
    const payload = { role: "authorized_user", exp: Math.floor(Date.now() / 1000) + 60 };
    return `${marker}.${Buffer.from(JSON.stringify(payload)).toString("base64url")}.test`;
}

const response = (status, error_code) => Response.json({ detail: "Test error", error_code }, { status });
const acceptedOtp = () => Response.json({ session_id: "test-session", expires_in: 120, retry_after: 120 });

test("ошибка учётных данных и прочие 401 не запускают refresh", async () => {
    const calls = [];
    const { context, localStorage } = browser({
        fetch: async (path, options) => {
            calls.push([path, options.headers.Authorization]);
            return response(401, path === "/api/users/login" ? "invalid_credentials" : undefined);
        },
    });
    const access = jwt("current");
    localStorage.setItem("access_token", access);

    await assert.rejects(context.apiFetch("/users/login", { method: "POST", auth: "none" }), {
        code: "invalid_credentials",
    });
    await assert.rejects(context.apiFetch("/users/me/interests", { auth: "required" }), { status: 401 });
    assert.deepEqual(calls, [["/api/users/login", undefined], ["/api/users/me/interests", `Bearer ${access}`]]);
});

test("ошибка access-токена обновляет его и повторяет защищённый запрос один раз", async () => {
    const oldAccess = jwt("old");
    const newAccess = jwt("new");
    const calls = [];
    const { context, localStorage } = browser({
        fetch: async (path, options) => {
            calls.push([path, options.headers.Authorization]);
            if (path === "/api/users/token/refresh") {
                assert.equal(options.headers["X-CSRF-Token"], "test-csrf");
                return Response.json({ access_token: newAccess });
            }
            return response(403, "jwt_expired");
        },
    });
    localStorage.setItem("access_token", oldAccess);

    await assert.rejects(context.apiFetch("/users/me/interests", { auth: "required" }), { code: "jwt_expired" });
    assert.deepEqual(calls, [
        ["/api/users/me/interests", `Bearer ${oldAccess}`],
        ["/api/users/token/refresh", undefined],
        ["/api/users/me/interests", `Bearer ${newAccess}`],
    ]);
    assert.equal(localStorage.getItem("access_token"), newAccess);
});

test("сеть и 503 сохраняют токен, серверное отклонение refresh завершает сессию", async () => {
    let refreshFailure = "network";
    const { context, localStorage } = browser({
        fetch: async (path) => {
            if (path !== "/api/users/token/refresh") return response(401, "jwt_expired");
            if (refreshFailure === "network") throw new TypeError("Failed to fetch");
            if (refreshFailure === "unavailable") return response(503);
            return response(403, "jwt_invalid");
        },
    });
    const access = jwt("current");
    localStorage.setItem("access_token", access);
    const loadInterests = () => context.apiFetch("/users/me/interests", { auth: "required" });

    await assert.rejects(loadInterests(), { code: "network_error" });
    assert.equal(localStorage.getItem("access_token"), access);
    refreshFailure = "unavailable";
    await assert.rejects(loadInterests(), { status: 503 });
    assert.equal(localStorage.getItem("access_token"), access);
    refreshFailure = "invalid";
    await assert.rejects(loadInterests(), { code: "session_expired" });
    assert.equal(localStorage.getItem("access_token"), null);
});

test("после потери ответа и обновления страницы форма повторяет ключ и восстанавливает session_id", async () => {
    const email = "reader@example.test";
    const password = "TestInputOnly!";
    const auth = { authForm: true, sessionStorage: storage() };
    let previousKey;
    const first = browser({ ...auth, fetch: async (path, options) => {
        assert.equal(path, "/api/users/login");
        previousKey = options.headers["Idempotency-Key"];
        throw new TypeError("Failed to fetch");
    } });
    first.getElementById("email").value = email;
    first.getElementById("password").value = password;
    await first.getElementById("creds-form").submit();
    assert.match(previousKey, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
    assert.ok(!auth.sessionStorage.getItem("bookshop_customer_otp").includes(password));

    let typo = true;
    const retry = browser({ ...auth, fetch: async (_path, options) => {
        assert.equal(options.headers["Idempotency-Key"], previousKey);
        return typo ? response(401, "invalid_credentials") : acceptedOtp();
    } });
    assert.equal(retry.getElementById("email").value, email);
    assert.equal(retry.getElementById("password").value, "");
    retry.getElementById("email").value = email.toUpperCase();
    retry.getElementById("password").value = "TestInputWithTypo!";
    await retry.getElementById("creds-form").submit();
    assert.match(retry.getElementById("creds-error").textContent, /Неверный email или пароль/);
    typo = false;
    retry.getElementById("password").value = password;
    await retry.getElementById("creds-form").submit();

    const restored = browser({ ...auth, fetch: async (path, options) => {
        assert.equal(path, "/api/users/login/verify");
        assert.deepEqual(JSON.parse(options.body), { session_id: "test-session", otp: "123456" });
        return Response.json({ access_token: jwt("verified") });
    } });
    assert.equal(restored.getElementById("otp-form").hidden, false);
    assert.match(restored.getElementById("otp-retry").textContent, /через 120 с/);
    restored.getElementById("otp").value = "123456";
    await restored.getElementById("otp-form").submit();
    assert.equal(restored.location.href, "/");
    assert.equal(auth.sessionStorage.getItem("bookshop_customer_otp"), null);
});

for (const [next, expected] of [
    ["/orders?tab=pending#order", "https://shop.example.test/orders?tab=pending#order"],
    ["https://other.example.test/orders", "/"],
    ["//other.example.test/orders", "/"],
]) {
    test(`после подтверждения OTP выбирает внутренний маршрут для next=${next}`, async () => {
        const { getElementById, location } = browser({
            authForm: true,
            next,
            fetch: async path => path === "/api/users/login"
                ? acceptedOtp() : Response.json({ access_token: jwt("verified") }),
        });
        getElementById("email").value = "reader@example.test";
        getElementById("password").value = "TestInputOnly!";
        await getElementById("creds-form").submit();
        await getElementById("otp-form").submit();

        assert.equal(location.href, expected);
    });
}

test("подтверждённая регистрация без refresh-сессии предлагает войти", async () => {
    const { getElementById, sessionStorage, tabs } = browser({
        authForm: true,
        fetch: async path => path === "/api/users/register"
            ? acceptedOtp() : response(503, "registration_confirmed_sign_in"),
    });
    tabs[1].click();
    getElementById("email").value = "reader@example.test";
    getElementById("username").value = "Reader";
    await getElementById("creds-form").submit();
    await getElementById("otp-form").submit();

    assert.equal(getElementById("otp-form").hidden, true);
    assert.equal(getElementById("username-group").hidden, true);
    assert.equal(getElementById("email").value, "reader@example.test");
    assert.match(getElementById("creds-error").textContent, /Аккаунт подтверждён/);
    assert.equal(sessionStorage.getItem("bookshop_customer_otp"), null);
});
