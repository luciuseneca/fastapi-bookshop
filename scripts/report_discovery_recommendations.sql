-- Одна пара «читатель — книга» на вариант по первому показу.
-- В выборке только показы, после которых прошло 168 часов.
WITH first_impressions AS (
    SELECT DISTINCT ON (variant, user_id, book_id)
        variant, kind, user_id, book_id, shown_at
    FROM book_exploration_impressions
    WHERE shown_at <= CURRENT_TIMESTAMP - INTERVAL '168 hours'
    ORDER BY variant, user_id, book_id, shown_at, session_id
),
outcomes AS (
    SELECT impression.variant, impression.kind, impression.user_id, impression.book_id,
        EXISTS (
            SELECT 1
            FROM user_events AS event
            WHERE event.user_id = impression.user_id
              AND event.book_id = impression.book_id
              AND event.event_type = 'wishlist_add'
              AND event.created_at > impression.shown_at
              AND event.created_at <= impression.shown_at + INTERVAL '168 hours'
        ) AS wishlisted,
        EXISTS (
            SELECT 1
            FROM user_events AS event
            WHERE event.user_id = impression.user_id
              AND event.book_id = impression.book_id
              AND event.event_type = 'purchase'
              AND event.created_at > impression.shown_at
              AND event.created_at <= impression.shown_at + INTERVAL '168 hours'
        ) AS purchased
    FROM first_impressions AS impression
)
SELECT
    variant,
    CASE WHEN GROUPING(book.id) = 0 THEN 'book' ELSE COALESCE(kind, 'all') END AS kind,
    book.id AS book_id,
    book.title AS book_title,
    COUNT(DISTINCT user_id) AS readers,
    COUNT(*) AS reader_book_pairs,
    COUNT(*) FILTER (WHERE wishlisted) AS wishlisted,
    ROUND(100.0 * COUNT(*) FILTER (WHERE wishlisted) / COUNT(*), 2) AS wishlist_pct,
    COUNT(*) FILTER (WHERE purchased) AS purchased,
    ROUND(100.0 * COUNT(*) FILTER (WHERE purchased) / COUNT(*), 2) AS purchase_pct
FROM outcomes
JOIN books AS book ON book.id = outcomes.book_id
GROUP BY GROUPING SETS ((variant), (variant, kind), (variant, book.id, book.title))
HAVING GROUPING(book.id) = 1 OR BOOL_OR(wishlisted OR purchased)
ORDER BY variant, GROUPING(book.id) DESC, GROUPING(outcomes.kind) DESC, kind, book_id;
