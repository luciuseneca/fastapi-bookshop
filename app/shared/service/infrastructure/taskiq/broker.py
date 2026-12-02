from taskiq import TaskiqScheduler
from taskiq.middlewares import SimpleRetryMiddleware, SmartRetryMiddleware
from taskiq.schedule_sources import LabelScheduleSource
from taskiq_aio_pika import AioPikaBroker
from taskiq_redis import RedisAsyncResultBackend
from app.core.config.base import get_settings
from app.shared.service.infrastructure.smtp.send_email import TemporaryEmailDeliveryError

settings = get_settings()

taskiq_broker = AioPikaBroker(
    settings.rabbitmq.url,
    delayed_message_exchange_plugin=True,
).with_result_backend(RedisAsyncResultBackend(
    redis_url=settings.redis.url,
    result_ex_time=900,
)).with_middlewares(
    # ретраи только у задач с label retry_on_error=True (sync_book_task)
    SimpleRetryMiddleware(default_retry_count=3),
    # OTP uses the delayed exchange and retries only temporary delivery failures.
    SmartRetryMiddleware(
        default_retry_label=True,
        default_delay=10,
        use_delay_exponent=True,
        types_of_exceptions=(TemporaryEmailDeliveryError,),
    ),
)

scheduler = TaskiqScheduler(
    broker=taskiq_broker,
    sources=[LabelScheduleSource(taskiq_broker)],
)

import app.user.services.infrastructure.taskiq.tasks
import app.user.services.infrastructure.taskiq.schedules
from app.product.service.infrastructure.taskiq.tasks.book.qdrant_index import qdrant_index_books_task
from app.product.service.infrastructure.taskiq.tasks.book.elastic_index import elastic_index_books_task
from app.product.service.infrastructure.taskiq.tasks.book.update_popular_books import update_books_popularity
from app.product.service.infrastructure.taskiq.tasks.book.sync_book import sync_book_task
from app.order.service.infrastructure.taskiq.tasks.order.cancel_expired import cancel_expired_pending_orders
from app.order.service.infrastructure.taskiq.tasks.order.process_payment_jobs import process_order_payment_jobs
from app.support.infrastructure.taskiq.tasks.faq_index import faq_index_task
