"""Deterministic Temporal history contains opaque references only."""

from datetime import timedelta
from temporalio import workflow
from temporalio.common import RetryPolicy


@workflow.defn
class Objective:
    def __init__(self) -> None:
        self.inbox: list[str] = []

    @workflow.signal
    def deliver(self, ref: str) -> None:
        self.inbox.append(ref)

    @workflow.run
    async def run(self) -> None:
        while True:
            await workflow.wait_condition(lambda: bool(self.inbox))
            ref = self.inbox.pop(0)
            # Virtual schedules advance in PostgreSQL. The durable timer is
            # a coordination boundary and carries no business-clock authority.
            await workflow.sleep(timedelta(milliseconds=1))
            if await workflow.execute_activity(
                "accept",
                ref,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=3),
                result_type=bool,
            ):
                return
