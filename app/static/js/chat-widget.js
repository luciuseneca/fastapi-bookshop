/* ============================================================
   Bookshop — плавающий чат-виджет: ИИ консультант (SSE) + поддержка (WS)
   ============================================================ */
"use strict";

(() => {
    /* на странице входа и в панели менеджера виджет не нужен */
    if (location.pathname.startsWith("/auth") ||
        location.pathname.startsWith("/support/manager")) return;

    /* ---------- разметка ---------- */

    const root = document.createElement("div");
    root.className = "chat-widget";
    root.innerHTML = `
        <div class="cw-panel" hidden>
            <div class="cw-head">
                <span data-role="chat-title">Чат</span>
                <div class="cw-tabs" hidden>
                    <button class="cw-tab" data-role="chat-home" type="button" aria-label="Действия чата" title="Действия чата">←</button>
                    <button class="cw-tab active" data-tab="agent">🤖 Консультант</button>
                    <button class="cw-tab" data-tab="support">💬 Поддержка</button>
                </div>
                <span class="chat-status" data-role="status" role="status"></span>
            </div>

            <div class="cw-pane cw-actions" data-pane="home">
                <button class="btn btn-ghost" data-start="book" type="button">Подобрать книгу</button>
                <button class="btn btn-ghost" data-start="order" type="button">Проверить заказ</button>
                <button class="btn btn-ghost" data-start="operator" type="button">Написать оператору</button>
            </div>

            <div class="cw-pane" data-pane="agent" hidden>
                <div class="cw-body" data-role="agent-body">
                    <div class="msg msg-system">Спросите совета — например: «посоветуй фантастику на вечер»</div>
                </div>
                <div class="cw-flow" data-role="agent-flow" hidden></div>
                <div class="cw-input-row">
                    <input class="form-input" data-role="agent-input" placeholder="Ваш вопрос…" aria-label="Вопрос консультанту" aria-describedby="cw-agent-count" disabled>
                    <button class="btn" data-role="agent-send" title="Отправить" disabled>➤</button>
                </div>
                <div class="cw-count" id="cw-agent-count"></div>
            </div>

            <div class="cw-pane" data-pane="support" hidden>
                <div class="cw-pane" data-role="support-live">
                    <div class="cw-support-nav">
                        <button class="btn btn-ghost" data-role="support-history-open" type="button">История обращений</button>
                    </div>
                    <div class="cw-body" data-role="support-body" aria-label="Текущее обращение">
                        <button class="btn btn-ghost" data-role="support-older" type="button" hidden>Ранние сообщения</button>
                    </div>
                    <div class="cw-flow" data-role="support-flow" hidden></div>
                    <div class="cw-input-row">
                        <input class="form-input" data-role="support-input" placeholder="Напишите сообщение…" maxlength="1000">
                        <button class="btn" data-role="support-send" title="Отправить" disabled>➤</button>
                        <button class="btn btn-ghost" data-role="support-close" title="Завершить чат" disabled>✕</button>
                    </div>
                </div>
                <div class="cw-pane" data-role="support-history" hidden>
                    <div class="cw-support-nav">
                        <button class="btn btn-ghost" data-role="support-history-back" type="button">← В чат</button>
                        <strong data-role="support-history-title">Завершённые обращения</strong>
                    </div>
                    <div class="cw-body" data-role="support-history-body"></div>
                    <div class="cw-support-nav">
                        <span class="form-hint" data-role="support-history-notice" role="status"></span>
                        <button class="btn btn-ghost" data-role="support-history-more" type="button" hidden>Ещё обращения</button>
                    </div>
                </div>
            </div>
        </div>

        <button class="cw-fab" title="Чат: консультант и поддержка">
            <span data-role="fab-icon">💬</span>
            <span class="cw-fab-dot" data-role="fab-dot" hidden></span>
        </button>
    `;
    document.body.appendChild(root);

    const $ = (sel) => root.querySelector(sel);
    const panel = $(".cw-panel");
    const fab = $(".cw-fab");
    const fabIcon = $('[data-role="fab-icon"]');
    const fabDot = $('[data-role="fab-dot"]');
    const statusEl = $('[data-role="status"]');
    const agentCount = $('[id="cw-agent-count"]');

    const panes = {
        agent: {
            el: $('[data-pane="agent"]'),
            body: $('[data-role="agent-body"]'),
            input: $('[data-role="agent-input"]'),
            send: $('[data-role="agent-send"]'),
            flow: $('[data-role="agent-flow"]'),
            messageLimit: null,
            sending: false,
            bookSelectionId: null,
            bookActions: null,
            status: { text: "", cls: "" },
            loginShown: false,
        },
        support: {
            el: $('[data-pane="support"]'),
            body: $('[data-role="support-body"]'),
            input: $('[data-role="support-input"]'),
            send: $('[data-role="support-send"]'),
            close: $('[data-role="support-close"]'),
            older: $('[data-role="support-older"]'),
            flow: $('[data-role="support-flow"]'),
            status: { text: "офлайн", cls: "off" },
            loginShown: false,
            ws: null,
            connecting: false,
            ready: false,
            closing: false,
            reconnect: false,
            retryTimer: null,
            retryAttempt: 0,
            chatId: null,
            chatState: null,
            statusVersion: -1,
            seenMessages: new Set(),
            beforeId: null,
            historyView: null,
        },
    };

    let isOpen = false;
    let activeTab = "home";
    let authed = null; // null — ещё не проверяли
    let agentConfigRequest = null;

    /* ---------- общие хелперы ---------- */

    const scrollPane = (pane) => { pane.body.scrollTop = pane.body.scrollHeight; };

    function addMsg(pane, cls, text = "") {
        const el = document.createElement("div");
        el.className = `msg ${cls}`;
        el.textContent = text;
        pane.body.appendChild(el);
        scrollPane(pane);
        return el;
    }

    function setStatus(tab, text, cls = "") {
        panes[tab].status = { text, cls };
        if (tab === activeTab) {
            statusEl.textContent = text;
            statusEl.className = `chat-status ${cls}`;
        }
    }

    /* мягкая проверка авторизации: без редиректа на /auth */
    async function ensureAuth() {
        if (authed === null) {
            authed = Boolean(getToken() || await refreshAccessToken());
        }
        return authed;
    }

    function showLoginPrompt(pane) {
        if (pane.loginShown) return;
        pane.loginShown = true;
        const next = encodeURIComponent(location.pathname + location.search);
        const el = document.createElement("div");
        el.className = "msg msg-system";
        el.innerHTML = `Чтобы написать в чат, <a href="/auth?next=${next}">войдите в аккаунт</a>`;
        pane.body.appendChild(el);
        pane.input.disabled = true;
        pane.send.disabled = true;
    }

    /* ---------- консультант (SSE-стрим) ---------- */

    function syncAgentInput() {
        const pane = panes.agent;
        if (pane.messageLimit === null) return;
        const chars = Array.from(pane.input.value);
        if (chars.length > pane.messageLimit) {
            pane.input.value = chars.slice(0, pane.messageLimit).join("");
        }
        agentCount.textContent = `${Math.min(chars.length, pane.messageLimit)} / ${pane.messageLimit} символов`;
        pane.send.disabled = pane.sending || !pane.input.value.trim();
        $('[data-start="order"]').disabled = pane.sending;
        if (pane.bookActions) {
            for (const button of pane.bookActions.children) button.disabled = pane.sending;
        }
    }

    async function ensureAgentLimit() {
        const pane = panes.agent;
        if (pane.messageLimit !== null) return;
        if (!agentConfigRequest) {
            agentConfigRequest = apiFetch("/agent/chat/config", { auth: "none" })
                .finally(() => { agentConfigRequest = null; });
        }
        const { message_max_chars: limit } = await agentConfigRequest;
        if (!Number.isSafeInteger(limit) || limit <= 0) {
            throw new Error("Не удалось узнать лимит сообщения. Откройте консультанта ещё раз.");
        }
        pane.messageLimit = limit;
        pane.input.disabled = false;
        syncAgentInput();
    }

    /* разбор text/event-stream из fetch-стрима */
    async function streamChat(request, onEvent, _retry = true) {
        const token = getToken();
        const res = await fetchApiResponse("/agent/chat", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "Authorization": `Bearer ${token}`,
            },
            credentials: "include",
            body: JSON.stringify(request),
        });

        if (!res.ok) {
            const error = await readApiError(res);
            if (_retry && isAccessTokenError(error)) {
                if (await refreshAccessToken(token)) return streamChat(request, onEvent, false);
                throw new ApiError(401, "Сессия истекла. Войдите снова.", "session_expired");
            }
            throw error;
        }

        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";

        /* SSE-спека: после "event:"/"data:" убирается ровно один пробел */
        const clean = (s) => s.startsWith(" ") ? s.slice(1) : s;

        for (;;) {
            const { done, value } = await reader.read();
            if (done) break;
            // sse_starlette разделяет строки через \r\n — нормализуем
            buffer = (buffer + decoder.decode(value, { stream: true })).replace(/\r\n/g, "\n");

            let idx;
            while ((idx = buffer.indexOf("\n\n")) !== -1) {
                const raw = buffer.slice(0, idx);
                buffer = buffer.slice(idx + 2);

                let event = "message";
                const dataLines = [];
                for (const line of raw.split("\n")) {
                    if (line.startsWith("event:")) event = clean(line.slice(6));
                    else if (line.startsWith("data:")) dataLines.push(clean(line.slice(5)));
                }
                onEvent(event, dataLines.join("\n"));
            }
        }
    }

    function showBookCards(pane, answer, books, selectionId) {
        const group = document.createElement("div");
        group.className = "cw-book-results";
        const list = document.createElement("ol");
        list.className = "cw-book-list";
        list.setAttribute("aria-label", "Подборка книг");
        for (const book of books) {
            const card = document.createElement("li");
            card.className = "cw-book-card";
            const link = document.createElement("a");
            link.href = `/books/${encodeURIComponent(book.slug)}`;
            link.textContent = book.title;
            const details = document.createElement("div");
            details.className = "cw-book-details";
            const price = fmtPrice(book.unit_price, book.currency);
            details.textContent = book.author ? `${book.author} · ${price}` : price;
            const reason = document.createElement("p");
            reason.textContent = book.reason;
            card.append(link, details, reason);
            list.appendChild(card);
        }
        group.appendChild(list);
        answer.after(group);

        pane.bookActions?.remove();
        pane.bookActions = null;
        pane.bookSelectionId = selectionId ?? null;
        if (!pane.bookSelectionId) return;

        const actions = document.createElement("div");
        actions.className = "cw-book-actions";
        const labels = [
            ...(books.length >= 2 ? ["Сравнить эти две"] : []),
            "Похожее, но дешевле",
            "Другой автор",
        ];
        for (const label of labels) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "btn btn-ghost";
            button.textContent = label;
            button.disabled = pane.sending;
            if (label === "Сравнить эти две") button.title = "Сравнить первую и вторую книги";
            if (label === "Похожее, но дешевле") button.title = "Дешевле первой книги в подборке";
            button.addEventListener("click", () => void agentSend({ action: label }));
            actions.appendChild(button);
        }
        group.appendChild(actions);
        pane.bookActions = actions;
    }

    async function agentSend({ orderId = null, action = null } = {}) {
        const pane = panes.agent;
        const text = orderId === null ? (action ?? pane.input.value.trim()) : `Проверьте заказ №${orderId}`;
        if (pane.sending || pane.messageLimit === null || !text || Array.from(text).length > pane.messageLimit) return;

        addMsg(pane, "msg-user", text);
        if (orderId === null && action === null) pane.input.value = "";
        pane.sending = true;
        syncAgentInput();
        setStatus("agent", "думает…", "on");

        const answer = addMsg(pane, "msg-other", "…");
        let acc = "";
        const asJson = (s) => { try { return JSON.parse(s); } catch { return null; } };

        try {
            const request = orderId === null ? { message: text } : { message: text, order_id: orderId };
            if (orderId === null && pane.bookSelectionId) request.book_selection_id = pane.bookSelectionId;
            await streamChat(request, (event, data) => {
                if (event === "token") {
                    acc += data;
                    answer.textContent = acc;
                    scrollPane(pane);
                } else if (event === "tool") {
                    const name = asJson(data)?.name;
                    setStatus("agent", name ? `🔧 ${name}` : "🔧 использует инструмент…", "on");
                } else if (event === "done") {
                    const result = asJson(data);
                    if (result?.answer) answer.textContent = result.answer;
                    if (result?.books?.length) showBookCards(pane, answer, result.books, result.book_selection_id);
                    if (Number.isSafeInteger(result?.order_id) && result.order_summary) {
                        const button = document.createElement("button");
                        button.type = "button";
                        button.className = "btn btn-ghost cw-handoff-action";
                        button.textContent = "Передать вопрос в поддержку";
                        button.addEventListener("click", () => showHandoffPreview(pane, {
                            orderId: result.order_id,
                            description: `${result.order_summary}\n${orderId === null ? text : "Помогите, пожалуйста, с этим заказом."}`,
                        }, button));
                        answer.after(button);
                    }
                } else if (event === "error") {
                    answer.textContent = asJson(data)?.message ?? `Ошибка: ${data}`;
                }
            });
        } catch (e) {
            answer.textContent = `Ошибка: ${e.message}`;
        } finally {
            pane.sending = false;
            syncAgentInput();
            setStatus("agent", "");
            scrollPane(pane);
        }
    }

    /* ---------- выбор заказа и подтверждение обращения ---------- */

    function openFlow(pane, content, trigger) {
        pane.flow.replaceChildren(content);
        pane.flow.hidden = false;
        scrollPane(pane);
        const close = ({ restoreFocus = true } = {}) => {
            if (!pane.flow.contains(content)) return;
            pane.flow.hidden = true;
            pane.flow.replaceChildren();
            if (restoreFocus) (trigger?.isConnected ? trigger : pane.input).focus();
        };
        content.querySelector('[data-role="cancel"]').addEventListener("click", () => close());
        return close;
    }

    function showOrderPicker(pane, onSelect, trigger) {
        const picker = document.createElement("div");
        picker.innerHTML = `
            <div class="cw-flow-head"><strong>Выберите заказ</strong>
                <button class="btn btn-ghost" type="button" data-role="cancel">Отмена</button>
            </div>
            <div class="cw-order-list"></div>
            <div class="form-hint" role="status"></div>
            <button class="btn btn-ghost" type="button" data-role="more" hidden>Ещё заказы</button>
        `;
        const close = openFlow(pane, picker, trigger);
        const list = picker.querySelector(".cw-order-list");
        const notice = picker.querySelector('[role="status"]');
        const more = picker.querySelector('[data-role="more"]');
        let beforeId = null;

        async function loadOrders() {
            more.disabled = true;
            notice.textContent = "Загружаем заказы…";
            try {
                const query = beforeId === null ? "" : `?before_id=${encodeURIComponent(beforeId)}`;
                const result = await apiFetch(`/support/orders${query}`, { auth: "required" });
                for (const order of result.orders) {
                    const button = document.createElement("button");
                    const date = new Date(order.created_at).toLocaleDateString("ru-RU");
                    button.type = "button";
                    button.className = "btn btn-ghost";
                    button.textContent = `Заказ №${order.id} от ${date}`;
                    button.addEventListener("click", () => {
                        close({ restoreFocus: false });
                        onSelect(order.id);
                    });
                    list.appendChild(button);
                }
                beforeId = result.next_before_id;
                notice.textContent = list.children.length ? "" : "У вас пока нет заказов.";
                more.hidden = beforeId === null;
                more.textContent = "Ещё заказы";
                if (document.activeElement === more && more.hidden) {
                    (list.firstElementChild ?? picker.querySelector('[data-role="cancel"]')).focus();
                }
            } catch (error) {
                notice.textContent = error.message;
                more.hidden = false;
                more.textContent = "Повторить";
            } finally {
                more.disabled = false;
            }
        }

        more.addEventListener("click", loadOrders);
        picker.querySelector('[data-role="cancel"]').focus();
        void loadOrders();
    }

    function showHandoffPreview(pane, { orderId, description = "", topic, cancelLabel }, trigger) {
        const form = document.createElement("form");
        form.innerHTML = `
            <div class="cw-flow-head"><strong data-role="handoff-title"></strong>
                <button class="btn btn-ghost" type="button" data-role="cancel">Отмена</button>
            </div>
            <label class="form-label">Описание для оператора
                <textarea class="form-textarea" rows="3" maxlength="1000" required placeholder="Что нужно уточнить?"></textarea>
            </label>
            <div class="form-hint" role="status"></div>
            <button class="btn" type="submit">Отправить в поддержку</button>
        `;
        const close = openFlow(pane, form, trigger);
        const input = form.querySelector("textarea");
        const submit = form.querySelector('[type="submit"]');
        const cancel = form.querySelector('[data-role="cancel"]');
        const notice = form.querySelector('[role="status"]');
        const requestId = globalThis.crypto?.randomUUID?.();
        form.querySelector('[data-role="handoff-title"]').textContent = orderId ? `Заказ №${orderId}` : "Сообщение оператору";
        if (cancelLabel) cancel.textContent = cancelLabel;
        input.value = description;
        input.focus();

        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            const text = input.value.trim();
            if (submit.disabled) return;
            if (!text) {
                notice.textContent = "Добавьте описание обращения.";
                input.focus();
                return;
            }
            submit.disabled = true;
            cancel.disabled = true;
            input.readOnly = true;
            notice.textContent = "Отправляем обращение…";
            try {
                const result = await apiFetch("/support/handoff", {
                    auth: "required",
                    method: "POST",
                    json: { order_id: orderId, description: text, request_id: requestId, topic },
                });
                close({ restoreFocus: false });
                applySupportStatus({
                    status: result.chat_status,
                    status_version: result.status_version,
                    chat_id: result.chat_id,
                });
                await openChatTab("support", { reloadSupport: true });
            } catch (error) {
                notice.textContent = error.message;
            } finally {
                input.readOnly = false;
                cancel.disabled = false;
                submit.disabled = false;
            }
        });
    }

    /* ---------- поддержка (WebSocket) ---------- */

    function applySupportStatus({ status, status_version, chat_id = panes.support.chatId }) {
        const pane = panes.support;
        const states = {
            bot: ["Справка", "on"],
            queued: ["В очереди", "on"],
            assigned: ["Менеджер подключился", "on"],
            closed: ["Чат завершён", "off"],
        };
        if (!Object.hasOwn(states, status)) return;
        if (chat_id !== pane.chatId) pane.statusVersion = -1;
        if (status_version < pane.statusVersion) return;
        pane.chatId = chat_id;
        pane.statusVersion = status_version;
        pane.chatState = status;
        if (status === "closed") pane.reconnect = false;
        setStatus("support", ...states[status]);
        pane.body.querySelectorAll(".cw-order-help").forEach((button) => {
            button.hidden = status !== "bot";
        });
        syncSupportControls();
    }

    function renderSupportMessage({ sender, content }) {
        const mine = sender === "user";
        const el = document.createElement("div");
        el.className = `msg ${mine ? "msg-user" : "msg-other"}`;
        if (!mine) {
            const label = { bot: "🤖 Бот", manager: "👤 Оператор" }[sender] ?? sender;
            el.innerHTML = `<div class="msg-sender">${esc(label)}</div>`;
        }
        el.appendChild(document.createTextNode(content));
        return el;
    }

    function addSupportMsg({ id, sender, content, action }, target = panes.support.body) {
        const pane = panes.support;
        if (pane.seenMessages.has(id)) return;
        pane.seenMessages.add(id);
        target.appendChild(renderSupportMessage({ sender, content }));
        if (sender === "bot" && action?.type === "choose_order") {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "btn btn-ghost cw-handoff-action cw-order-help";
            button.textContent = "Выбрать заказ";
            button.hidden = pane.chatState !== "bot";
            button.addEventListener("click", () => showOrderPicker(pane, (orderId) => {
                showHandoffPreview(pane, { orderId, description: action.description, topic: action.topic }, button);
            }, button));
            target.appendChild(button);
        }
        if (target === pane.body) scrollPane(pane);
    }

    function syncSupportControls() {
        const pane = panes.support;
        const connected = pane.ready && !pane.closing && pane.chatState !== "closed";
        const canStart = pane.chatState === "closed" && !pane.reconnect;
        pane.send.disabled = pane.input.disabled || (!connected && !canStart);
        pane.send.textContent = canStart ? "Начать" : "➤";
        pane.send.title = canStart ? "Начать новое обращение" : "Отправить";
        pane.close.disabled = !connected;
        pane.older.hidden = pane.beforeId === null;
    }

    function scheduleSupportReconnect() {
        const pane = panes.support;
        if (!pane.reconnect || pane.retryTimer !== null) return;
        setStatus("support", "Восстанавливаем связь…", "off");
        const delay = Math.min(1000 * 2 ** pane.retryAttempt, 30000);
        pane.retryAttempt = Math.min(pane.retryAttempt + 1, 5);
        pane.retryTimer = setTimeout(() => {
            pane.retryTimer = null;
            void supportConnect();
        }, delay);
    }

    async function supportConnect(reload = false) {
        const pane = panes.support;
        if (pane.connecting || (!reload && pane.ws?.readyState <= WebSocket.OPEN)) return;
        clearTimeout(pane.retryTimer);
        pane.retryTimer = null;
        const previous = pane.ws;
        pane.ws = null;
        previous?.close();
        pane.ready = false;
        pane.closing = false;
        pane.connecting = true;
        pane.reconnect = true;
        syncSupportControls();
        if (pane.retryAttempt === 0) setStatus("support", "Подключаемся…", "off");

        try {
            const token = await refreshAccessToken();
            if (!token) {
                authed = false;
                pane.reconnect = false;
                setStatus("support", "Войдите в аккаунт", "off");
                showLoginPrompt(pane);
                return;
            }
            const proto = location.protocol === "https:" ? "wss" : "ws";
            const params = new URLSearchParams({ token });
            if (!reload && pane.chatState !== "closed" && pane.chatId !== null) {
                params.set("resume_chat_id", pane.chatId);
            }
            const ws = new WebSocket(`${proto}://${location.host}${API}/support/ws?${params}`);
            pane.ws = ws;
            bindSupportSocket(ws);
        } catch (error) {
            if ([401, 403].includes(error.status)) {
                pane.reconnect = false;
                setStatus("support", "Требуется вход", "off");
                showLoginPrompt(pane);
            } else {
                scheduleSupportReconnect();
            }
        } finally {
            pane.connecting = false;
            syncSupportControls();
        }
    }

    function bindSupportSocket(ws) {
        const pane = panes.support;
        const connectTimeout = setTimeout(() => ws.close(), 15000);

        ws.onmessage = (e) => {
            if (pane.ws !== ws) return;
            let payload;
            try { payload = JSON.parse(e.data); } catch { return; }

            switch (payload.type) {
                case "history": {
                    clearTimeout(connectTimeout);
                    pane.retryAttempt = 0;
                    pane.ready = true;
                    pane.beforeId = payload.data.next_before_id ?? null;
                    pane.body.replaceChildren(pane.older);
                    pane.seenMessages.clear();
                    applySupportStatus(payload.data);
                    for (const message of payload.data.messages) addSupportMsg(message);
                    if (!payload.data.messages.length) {
                        addMsg(pane, "msg-system", "Задайте вопрос о доставке, оплате или возврате.");
                    }
                    break;
                }
                case "message":
                    addSupportMsg(payload.data ?? {});
                    if (payload.data?.sender !== "user" && (!isOpen || activeTab !== "support")) fabDot.hidden = false;
                    break;
                case "status":
                    applySupportStatus(payload.data ?? {});
                    if (!isOpen || activeTab !== "support") fabDot.hidden = false;
                    break;
                case "system":
                    addMsg(pane, "msg-system", String(payload.data ?? ""));
                    break;
                case "error":
                    toast(String(payload.data ?? "Ошибка чата"), "error");
                    break;
            }
        };

        ws.onclose = (event) => {
            clearTimeout(connectTimeout);
            if (pane.ws !== ws) return;
            pane.ws = null;
            pane.ready = false;
            pane.closing = false;
            if (event.code === 1000 && event.reason === "chat closed") {
                applySupportStatus({ status: "closed", status_version: pane.statusVersion });
            } else if (event.code === 1008 && event.reason === "connected from another device") {
                pane.reconnect = false;
                setStatus("support", "Чат открыт в другом окне", "off");
            } else {
                scheduleSupportReconnect();
            }
            syncSupportControls();
        };
    }

    function supportSend() {
        const pane = panes.support;
        if (pane.chatState === "closed" && !pane.reconnect) {
            void supportConnect(true);
            return;
        }
        const text = pane.input.value.trim();
        if (!text || pane.send.disabled || pane.ws?.readyState !== WebSocket.OPEN) return;
        pane.ws.send(text);
        pane.input.value = "";
    }

    function fetchSupportMessages(chatId, beforeId) {
        const query = beforeId === null ? "" : `?before_id=${encodeURIComponent(beforeId)}`;
        return apiFetch(`/support/chats/${chatId}/messages${query}`, { auth: "required" });
    }

    async function loadOlderSupportMessages() {
        const pane = panes.support;
        const { ws, chatId, beforeId } = pane;
        if (pane.older.disabled || beforeId === null) return;
        pane.older.disabled = true;
        try {
            const page = await fetchSupportMessages(chatId, beforeId);
            if (pane.ws !== ws || pane.chatId !== chatId || pane.beforeId !== beforeId) return;
            const content = document.createDocumentFragment();
            for (const message of page.messages) addSupportMsg(message, content);
            const oldHeight = pane.body.scrollHeight;
            const oldTop = pane.body.scrollTop;
            pane.older.after(content);
            pane.beforeId = page.next_before_id;
            syncSupportControls();
            pane.body.scrollTop = oldTop + pane.body.scrollHeight - oldHeight;
        } catch (error) {
            toast(error.message, "error");
        } finally {
            pane.older.disabled = false;
        }
    }

    function showSupportHistory(chatId = null, title = "Завершённые обращения") {
        const pane = panes.support;
        pane.historyView = { chatId, beforeId: null };
        $('[data-role="support-live"]').hidden = true;
        $('[data-role="support-history"]').hidden = false;
        $('[data-role="support-history-back"]').textContent = chatId === null ? "← В чат" : "← К обращениям";
        $('[data-role="support-history-title"]').textContent = title;
        $('[data-role="support-history-body"]').replaceChildren();
        $('[data-role="support-history-back"]').focus();
        void loadSupportHistory();
    }

    async function loadSupportHistory() {
        const pane = panes.support;
        const view = pane.historyView;
        const body = $('[data-role="support-history-body"]');
        const notice = $('[data-role="support-history-notice"]');
        const more = $('[data-role="support-history-more"]');
        more.hidden = true;
        notice.textContent = "Загружаем историю…";
        try {
            if (view.chatId === null) {
                const query = view.beforeId === null ? "" : `?before_id=${encodeURIComponent(view.beforeId)}`;
                const page = await apiFetch(`/support/history${query}`, { auth: "required" });
                if (pane.historyView !== view) return;
                for (const chat of page.chats) {
                    const button = document.createElement("button");
                    const date = new Date(chat.closed_at).toLocaleDateString("ru-RU");
                    button.type = "button";
                    button.className = "btn btn-ghost";
                    button.textContent = `Обращение №${chat.id} · ${date}`;
                    button.addEventListener("click", () => showSupportHistory(chat.id, button.textContent));
                    body.appendChild(button);
                }
                view.beforeId = page.next_before_id;
                notice.textContent = body.children.length ? "" : "Завершённых обращений пока нет.";
                more.textContent = "Ещё обращения";
            } else {
                const page = await fetchSupportMessages(view.chatId, view.beforeId);
                if (pane.historyView !== view) return;
                const older = view.beforeId !== null;
                const oldHeight = body.scrollHeight;
                const oldTop = body.scrollTop;
                body.prepend(...page.messages.map(renderSupportMessage));
                body.scrollTop = older ? oldTop + body.scrollHeight - oldHeight : body.scrollHeight;
                view.beforeId = page.next_before_id;
                notice.textContent = body.children.length ? "" : "В этом обращении нет сообщений.";
                more.textContent = "Ранние сообщения";
            }
            more.hidden = view.beforeId === null;
        } catch (error) {
            if (pane.historyView !== view) return;
            notice.textContent = error.message;
            more.textContent = "Повторить";
            more.hidden = false;
        }
    }

    function leaveSupportHistory() {
        if (panes.support.historyView.chatId !== null) {
            showSupportHistory();
            return;
        }
        hideSupportHistory();
        $('[data-role="support-history-open"]').focus();
    }

    function hideSupportHistory() {
        panes.support.historyView = null;
        $('[data-role="support-history"]').hidden = true;
        $('[data-role="support-live"]').hidden = false;
    }

    /* ---------- вкладки и открытие/закрытие ---------- */

    function selectTab(tab) {
        activeTab = tab;
        root.querySelectorAll("[data-tab]").forEach((b) => {
            b.classList.toggle("active", b.dataset.tab === tab);
        });
        Object.entries(panes).forEach(([name, p]) => { p.el.hidden = name !== tab; });
        $('[data-pane="home"]').hidden = tab !== "home";
        $('[data-role="chat-title"]').hidden = tab !== "home";
        $(".cw-tabs").hidden = tab === "home";

        const st = panes[tab]?.status ?? { text: "", cls: "" };
        statusEl.textContent = st.text;
        statusEl.className = `chat-status ${st.cls}`;

        if (tab === "support") fabDot.hidden = true;
    }

    async function openChatTab(tab, { reloadSupport = false } = {}) {
        selectTab(tab);
        try {
            const pane = panes[tab];
            if (!await ensureAuth()) {
                showLoginPrompt(pane);
                return false;
            }
            if (tab !== activeTab || !isOpen) return false;
            if (tab === "support") {
                if (reloadSupport) hideSupportHistory();
                if (reloadSupport || pane.chatState !== "closed") void supportConnect(reloadSupport);
                if (pane.historyView) {
                    $('[data-role="support-history-back"]').focus();
                    return true;
                }
            }
            if (tab === "agent") await ensureAgentLimit();
            if (tab !== activeTab || !isOpen) return false;
            if (pane.flow.hidden) pane.input.focus();
            return true;
        } catch (error) {
            toast(error.message, "error");
            return false;
        }
    }

    function toggle(open = !isOpen) {
        isOpen = open;
        panel.hidden = !open;
        fabIcon.textContent = open ? "✕" : "💬";
        if (!open) return;
        if (activeTab === "home") $('[data-start="book"]').focus();
        else void openChatTab(activeTab);
    }

    /* ---------- события ---------- */

    fab.addEventListener("click", () => toggle());

    $('[data-role="chat-home"]').addEventListener("click", () => {
        selectTab("home");
        $('[data-start="book"]').focus();
    });
    root.querySelectorAll("[data-tab]").forEach((b) => {
        b.addEventListener("click", () => openChatTab(b.dataset.tab));
    });
    root.querySelectorAll("[data-start]").forEach((button) => {
        button.addEventListener("click", async () => {
            const action = button.dataset.start;
            const tab = action === "operator" ? "support" : "agent";
            if (!await openChatTab(tab)) return;
            const pane = panes[tab];
            if (action === "order") {
                showOrderPicker(pane, (orderId) => {
                    pane.input.focus();
                    void agentSend({ orderId });
                });
            } else if (action === "operator") {
                hideSupportHistory();
                showHandoffPreview(pane, { cancelLabel: "Задать вопрос боту" });
            }
        });
    });

    panes.agent.send.addEventListener("click", () => agentSend());
    panes.agent.input.addEventListener("input", (e) => { if (!e.isComposing) syncAgentInput(); });
    panes.agent.input.addEventListener("compositionend", syncAgentInput);
    panes.agent.input.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.isComposing) agentSend();
    });

    panes.support.send.addEventListener("click", supportSend);
    panes.support.older.addEventListener("click", loadOlderSupportMessages);
    panes.support.input.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.isComposing) supportSend();
    });

    panes.support.close.addEventListener("click", () => {
        const pane = panes.support;
        if (pane.close.disabled || pane.ws?.readyState !== WebSocket.OPEN) return;
        pane.ws.send(JSON.stringify({ action: "close" }));
        pane.closing = true;
        syncSupportControls();
    });

    $('[data-role="support-history-open"]').addEventListener("click", () => showSupportHistory());
    $('[data-role="support-history-back"]').addEventListener("click", leaveSupportHistory);
    $('[data-role="support-history-more"]').addEventListener("click", loadSupportHistory);
    window.addEventListener("online", () => {
        if (panes.support.retryTimer !== null) void supportConnect();
    });

    document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && isOpen) toggle(false);
    });
})();
