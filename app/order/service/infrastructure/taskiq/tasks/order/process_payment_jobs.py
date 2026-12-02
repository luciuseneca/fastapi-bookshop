import asyncio
import logging
from datetime import timedelta

from dishka import AsyncContainer, Scope

from app.shared.service.infrastructure.taskiq.broker import taskiq_broker

logger = logging.getLogger(__name__)

MAX_JOBS_PER_RUN = 30
RUN_BUDGET_SECONDS = 120
JOB_TIMEOUT_SECONDS = 45
CLAIM_LEASE = timedelta(minutes=3)


@taskiq_broker.task(
    task_name="process_order_payment_jobs",
    schedule=[{"cron": "* * * * *"}],
)
async def process_order_payment_jobs() -> None:
    from app.shared.service.infrastructure.dishka.base import get_container

    try:
        async with asyncio.timeout(RUN_BUDGET_SECONDS):
            await process_jobs(get_container())
    except TimeoutError:
        logger.info("Order payment job run reached its time limit")


async def process_jobs(container: AsyncContainer) -> None:
    from app.order.usecase.order.process_payment_jobs import ProcessPaymentJobs
    from app.user.services.infrastructure.customer.reco_profile import CustomerPersonalBooksRecoProfile

    async with container(scope=Scope.REQUEST) as request:
        jobs = await request.get(ProcessPaymentJobs)
        for _ in range(MAX_JOBS_PER_RUN):
            claim = await jobs.claim(CLAIM_LEASE)
            if claim is None:
                break

            try:
                async with asyncio.timeout(JOB_TIMEOUT_SECONDS):
                    user_id = await jobs.prepare(claim)
                    if user_id is None:
                        continue
                    async with container(scope=Scope.REQUEST) as profile_request:
                        profile = await profile_request.get(CustomerPersonalBooksRecoProfile)
                        rebuilt = await profile.rebuild_after_purchase(user_id)
                    if rebuilt:
                        await jobs.complete(claim)
                        continue
            except Exception as exc:
                logger.warning(
                    "Order payment job will be retried",
                    extra={"order_id": claim.order_id, "job_kind": claim.kind, "error_type": type(exc).__name__},
                )

            delay = timedelta(seconds=min(60 * 2 ** (claim.attempts - 1), 900))
            await jobs.defer(claim, delay)
