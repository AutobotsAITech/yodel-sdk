"""Temporal sandbox runner with a transactional signal relay."""

import asyncio
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
import errno
import secrets
import socket
import subprocess
from temporalio import activity
from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest
from temporalio.client import Client, WorkflowHandle, WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode
from temporalio.worker import Worker
from yodel import digest
from . import store
from .coordinator import Objective
from .runtime import Runtime
from .telemetry import Telemetry
from .sandbox import Lab
from .policy import require


def frontend_port() -> int:
    # Keep gRPC outside Linux's default ephemeral range. The dev server
    # independently allocates ephemeral ports for its other listeners.
    with socket.socket() as sock:
        for _ in range(16):
            port = 20000 + secrets.randbelow(10000)
            try:
                sock.bind(("127.0.0.1", port))
            except OSError as error:
                if error.errno != errno.EADDRINUSE:
                    raise
            else:
                return port
    raise RuntimeError("NO_TEMPORAL_PORT")


async def started(client: Client, namespace: str) -> bool:
    try:
        await client.workflow_service.describe_namespace(
            DescribeNamespaceRequest(namespace=namespace)
        )
    except RPCError as error:
        if error.status in {RPCStatusCode.NOT_FOUND, RPCStatusCode.UNAVAILABLE}:
            return False
        raise
    return True


@asynccontextmanager
async def server() -> AsyncIterator[Client]:
    # A different process can still bind between the probe and startup, and a
    # connect can then reach that listener before ours fails to bind. Only a
    # server that registered this launch's random namespace is ours.
    # Retry only an exited server, never an entered workflow or its effects.
    for _ in range(3):
        port = frontend_port()
        namespace = "yodel-" + secrets.token_hex(16)
        proc = subprocess.Popen(
            [
                "temporal",
                "server",
                "start-dev",
                "--ip",
                "127.0.0.1",
                "--headless",
                "--port",
                str(port),
                "--namespace",
                namespace,
                "--log-level",
                "error",
            ],
            stdout=subprocess.DEVNULL,
        )
        try:
            for _ in range(150):
                if proc.poll() is not None:
                    break
                try:
                    client = await Client.connect(
                        f"127.0.0.1:{port}", namespace=namespace
                    )
                except RuntimeError:
                    await asyncio.sleep(0.1)
                    continue
                if not await started(client, namespace):
                    await asyncio.sleep(0.1)
                    continue
                if proc.poll() is not None:
                    break
                yield client
                return
            else:
                raise TimeoutError("TEMPORAL_START")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    raise RuntimeError("TEMPORAL_START")


class Relay:
    def __init__(self, lab: Lab, client: Client, *, telemetry: Telemetry | None = None):
        self.telemetry = telemetry
        self.lab = lab
        self.client = client
        self.queue = digest([lab.dep.tenant, "objectives"])

    @activity.defn
    async def accept(self, ref: str) -> bool:
        return await asyncio.to_thread(self.process, ref, activity.info().workflow_id)

    def process(self, ref: str, workflow_id: str) -> bool:
        with store.connect(self.lab.dep.url) as db:
            row = store.one(
                db,
                """SELECT i.id,r.manifest FROM intents i JOIN runs r USING(tenant,id)
                    WHERE i.tenant=current_user AND i.ref=%s""",
                (ref,),
            )
            require(
                workflow_id == digest([self.lab.dep.tenant, row["id"]]),
                "WRONG_WORKFLOW",
            )
        runtime = Runtime(self.lab, row["manifest"]["build"], telemetry=self.telemetry)
        runtime.publish(row["id"])
        status = runtime.advance(ref)
        runtime.publish(row["id"])
        return status in {"DONE", "TERMINATED"}

    def worker(self) -> Worker:
        return Worker(
            self.client,
            task_queue=self.queue,
            workflows=[Objective],
            activities=[self.accept],
        )

    async def start(self, key: str) -> WorkflowHandle:
        return await self.client.start_workflow(
            Objective.run, id=digest([self.lab.dep.tenant, key]), task_queue=self.queue
        )

    async def deliver(
        self, key: str, handle: WorkflowHandle, duplicate: bool = False
    ) -> str:
        """Publish after commit. Re-publication after a relay crash is safe."""
        with store.connect(self.lab.dep.url) as db:
            current = store.one(
                db,
                """SELECT ref,seq FROM runs JOIN intents USING(tenant,id,seq,fence)
                WHERE tenant=current_user AND id=%s AND kind='step' AND status IN ('ACTIVE','TERMINATED')""",
                (key,),
            )
            await handle.signal(Objective.deliver, current["ref"])
            if duplicate:
                await handle.signal(Objective.deliver, current["ref"])
            db.execute(
                "UPDATE intents SET published=true WHERE tenant=current_user AND ref=%s",
                (current["ref"],),
            )
            async with asyncio.timeout(45):
                while True:
                    row = store.one(
                        db,
                        "SELECT seq,status FROM runs WHERE tenant=current_user AND id=%s",
                        (key,),
                    )
                    if row["seq"] != current["seq"] or row["status"] != "ACTIVE":
                        return row["status"]
                    if (
                        await handle.describe()
                    ).status != WorkflowExecutionStatus.RUNNING:
                        await handle.result()
                        return "DONE"
                    await asyncio.sleep(0.02)
