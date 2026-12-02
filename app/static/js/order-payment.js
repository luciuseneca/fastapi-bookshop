"use strict";

(() => {
    const root = document.getElementById("order-checkout-status");
    const message = document.getElementById("checkout-status-message");
    const refresh = document.getElementById("checkout-refresh");
    const retry = document.getElementById("checkout-retry");
    const resume = document.getElementById("checkout-resume");
    const orderId = Number(root.dataset.orderId);
    const messages = {
        pending: "Ожидаем подтверждения оплаты.",
        paid: "Заказ оплачен.",
        session_expired: "Срок действия сессии оплаты истёк.",
        unavailable: "Оплата заказа недоступна.",
        refund_required: "Платёж получен. Заказ ожидает возврата средств.",
    };

    function clearFinishedIntent(userId) {
        const key = `bookshop_checkout:${userId}`;
        try {
            const intent = JSON.parse(sessionStorage.getItem(key));
            if (intent?.orderId === orderId) sessionStorage.removeItem(key);
        } catch { /* Хранилище вкладки может быть недоступно. */ }
    }

    async function checkStatus(retryCheckout = false) {
        if (refresh.disabled) return;
        refresh.disabled = true;
        retry.disabled = true;
        resume.hidden = true;
        resume.removeAttribute("href");
        message.textContent = "Проверяем состояние оплаты…";

        try {
            const token = await requireAuth();
            if (!token) {
                message.textContent = "Для проверки оплаты войдите в аккаунт.";
                return;
            }
            const result = await apiFetch(`/orders/${orderId}/${retryCheckout ? "checkout" : "status"}`, {
                auth: "required",
                method: retryCheckout ? "POST" : "GET",
            });
            if (!Object.hasOwn(messages, result.status)) throw new Error("Unknown checkout status");
            message.textContent = `Заказ №${result.order_id}. ${messages[result.status]}`;
            if (result.checkout_url) {
                resume.href = result.checkout_url;
                resume.hidden = false;
            }
            retry.hidden = !result.can_retry_checkout;
            refresh.hidden = result.status !== "pending";
            if (refresh.hidden) clearFinishedIntent(tokenPayload(token).sub);
            if (retryCheckout && result.checkout_url) location.href = result.checkout_url;
        } catch (error) {
            if (error.code === "session_expired") {
                const next = encodeURIComponent(location.pathname + location.search);
                location.href = `/auth?next=${next}`;
                return;
            }
            message.textContent = error.status === 404
                ? "Заказ не найден."
                : "Не удалось проверить состояние оплаты. Попробуйте ещё раз.";
            refresh.hidden = error.status === 404;
            if (error.status === 404) retry.hidden = true;
        } finally {
            refresh.disabled = false;
            retry.disabled = false;
        }
    }

    refresh.hidden = false;
    refresh.addEventListener("click", () => checkStatus());
    retry.addEventListener("click", () => checkStatus(true));
    window.addEventListener("pageshow", ({ persisted }) => {
        if (persisted) checkStatus();
    });
    checkStatus();
})();
