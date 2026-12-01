"use strict";

const BOOK_RECOMMENDATIONS = "/books/main/recommendations";
const HIDDEN_RECOMMENDATIONS = `${BOOK_RECOMMENDATIONS}/hidden`;
const RECOMMENDATION_IMPRESSIONS = `${BOOK_RECOMMENDATIONS}/impressions`;
const RECO_UNDO_MS = 8000;

function observeRecommendationImpressions() {
    const pending = new Map();
    const visibility = new IntersectionObserver(entries => {
        if (document.hidden) return;
        const tokens = [];
        for (const { target, intersectionRatio } of entries) {
            if (intersectionRatio < 0.5 || target.hidden || !pending.has(target)) continue;
            tokens.push(pending.get(target));
            pending.delete(target);
            visibility.unobserve(target);
        }
        for (let offset = 0; offset < tokens.length; offset += 20) {
            apiFetch(RECOMMENDATION_IMPRESSIONS, {
                method: "POST",
                auth: "required",
                json: { tokens: tokens.slice(offset, offset + 20) },
                keepalive: true,
            }).catch(() => {});
        }
    }, { threshold: 0.5 });

    document.addEventListener("visibilitychange", () => {
        if (document.hidden) {
            visibility.disconnect();
            visibility.takeRecords();
        } else {
            for (const card of pending.keys()) visibility.observe(card);
        }
    });

    return {
        observe(card, token) {
            pending.set(card, token);
            if (!document.hidden) visibility.observe(card);
        },
        unobserve(card) {
            pending.delete(card);
            visibility.unobserve(card);
        },
    };
}

function startBookRecommendations() {
    const section = document.getElementById("reco-section");
    const title = document.getElementById("reco-title");
    const grid = document.getElementById("reco-grid");
    const empty = document.getElementById("reco-empty");
    const notices = document.getElementById("reco-notices");
    const retry = document.getElementById("reco-retry");
    const hidden = new Set();
    const impressions = observeRecommendationImpressions();
    let hasNext = true;

    function updateEmpty() {
        empty.hidden = hasNext || Boolean(grid.querySelector(".book-card:not([hidden])"));
    }

    section.hidden = false;
    const pager = createCursorPager({
        sentinel: document.getElementById("reco-more"),
        async fetchPage(cursor) {
            const qs = cursor ? `?encoded_cursor=${encodeURIComponent(cursor)}` : "";
            try {
                const data = await apiFetch(`${BOOK_RECOMMENDATIONS}${qs}`, { auth: "required" });
                hasNext = Boolean(data.next_cursor) && data.books.length > 0;
                return { items: data.books, next: data.next_cursor, hasNext };
            } catch (error) {
                if (!cursor) retry.hidden = false;
                throw error;
            }
        },
        render(items) {
            const visible = items.filter(book => !hidden.has(book.id));
            const firstNewCard = grid.childElementCount;
            grid.insertAdjacentHTML("beforeend", visible.map(bookCard).join(""));
            visible.forEach((book, index) => {
                if (book.impression_token) {
                    impressions.observe(grid.children[firstNewCard + index], book.impression_token);
                }
            });
            retry.hidden = true;
            updateEmpty();
        },
    });
    retry.querySelector("button").addEventListener("click", () => {
        retry.hidden = true;
        pager.loadNext();
    });

    function showUndo(card, button, bookId) {
        const notice = document.createElement("div");
        notice.className = "reco-notice";
        const bookTitle = card.querySelector(".book-title").textContent;
        const message = document.createElement("span");
        message.textContent = `«${bookTitle}» скрыта.`;
        const undo = document.createElement("button");
        undo.type = "button";
        undo.className = "btn btn-ghost btn-sm";
        undo.textContent = "Отменить";
        undo.setAttribute("aria-label", `Отменить скрытие — ${bookTitle}`);
        notice.append(message, undo);
        notices.append(notice);

        function expire() {
            notice.remove();
            impressions.unobserve(card);
            card.remove();
        }

        let timeout = setTimeout(expire, RECO_UNDO_MS);
        undo.addEventListener("click", async () => {
            undo.disabled = true;
            clearTimeout(timeout);
            try {
                await apiFetch(`${HIDDEN_RECOMMENDATIONS}/${bookId}`, { method: "DELETE", auth: "required" });
            } catch {
                message.textContent = "Не удалось вернуть книгу.";
                undo.disabled = false;
                timeout = setTimeout(expire, RECO_UNDO_MS);
                return;
            }
            hidden.delete(bookId);
            card.hidden = false;
            button.disabled = false;
            updateEmpty();
            button.focus({ preventScroll: true });
            notice.remove();
        });
    }

    grid.addEventListener("click", async event => {
        const button = event.target.closest("[data-reco-hide]");
        if (!button || button.disabled) return;
        const card = button.closest(".book-card");
        const bookId = Number(card.dataset.bookId);
        button.disabled = true;
        if (card.contains(document.activeElement)) title.focus({ preventScroll: true });
        hidden.add(bookId);
        card.hidden = true;
        updateEmpty();
        try {
            await apiFetch(`${HIDDEN_RECOMMENDATIONS}/${bookId}`, { method: "PUT", auth: "required" });
        } catch {
            hidden.delete(bookId);
            card.hidden = false;
            button.disabled = false;
            updateEmpty();
            button.focus({ preventScroll: true });
            toast("Не удалось скрыть книгу. Попробуйте ещё раз.", "error");
            return;
        }
        showUndo(card, button, bookId);
        if (!grid.querySelector(".book-card:not([hidden])")) pager.loadNext();
    });
    pager.loadNext();
}

function startHiddenBookSettings() {
    const list = document.getElementById("hidden-reco-list");
    const empty = document.getElementById("hidden-reco-empty");
    const error = document.getElementById("hidden-reco-error");
    const more = document.getElementById("hidden-reco-more");
    let cursor = null;
    let hasNext = true;
    let loading = false;

    function updateEmpty() {
        empty.hidden = hasNext || list.childElementCount > 0;
    }

    async function loadNext() {
        if (loading || !hasNext) return;
        loading = true;
        more.disabled = true;
        error.textContent = "";
        try {
            const query = cursor ? `?id_cursor=${encodeURIComponent(cursor)}` : "";
            const data = await apiFetch(`${HIDDEN_RECOMMENDATIONS}${query}`, { auth: "required" });
            cursor = data.next;
            hasNext = data.has_next;
            for (const book of data.books) {
                list.insertAdjacentHTML("beforeend", `
                    <li data-book-id="${book.id}">
                        <a href="/books/${esc(book.slug)}">${esc(book.title)}</a>
                        <button class="btn btn-ghost btn-sm" type="button" data-reco-restore
                                aria-label="Вернуть в рекомендации — ${esc(book.title)}">Вернуть в рекомендации</button>
                    </li>`);
            }
            more.textContent = "Показать ещё";
            more.hidden = !hasNext;
            updateEmpty();
        } catch {
            error.textContent = "Не удалось загрузить скрытые книги.";
            more.textContent = "Повторить";
            more.hidden = false;
        } finally {
            loading = false;
            more.disabled = false;
        }
    }

    list.addEventListener("click", async event => {
        const button = event.target.closest("[data-reco-restore]");
        if (!button || button.disabled) return;
        const row = button.closest("li");
        error.textContent = "";
        button.disabled = true;
        try {
            await apiFetch(`${HIDDEN_RECOMMENDATIONS}/${row.dataset.bookId}`, {
                method: "DELETE", auth: "required",
            });
        } catch {
            button.disabled = false;
            error.textContent = "Не удалось вернуть книгу.";
            return;
        }
        row.remove();
        updateEmpty();
    });
    more.addEventListener("click", loadNext);
    loadNext();
}
