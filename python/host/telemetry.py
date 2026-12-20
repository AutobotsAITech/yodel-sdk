"""Opt-in tenant-local OTLP. No ambient context, SDK exporters or user attributes."""

from collections import Counter, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from http.client import HTTPConnection
from queue import Queue, Full
from threading import Lock, Thread
from typing import Any, ParamSpec, TypeVar
import hmac
import re

from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider, ReadableSpan
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import Link, Span, get_current_span, set_span_in_context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from yodel import Data, canonical

W3C = TraceContextTextMapPropagator()
NAMES = frozenset(
    "wake assessment graph harness agent model plan authorize reserve tool verify reconcile notify".split()
)
CORRELATION = "langsmith.metadata.yodel_correlation_id"
P = ParamSpec("P")
T = TypeVar("T")


def collector(port: int = 4318) -> Callable[[bytes], None]:
    """Only connect to the approved sidecar. Never follow redirects or use proxies."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("COLLECTOR")

    def send(body: bytes) -> None:
        connection = HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            connection.request(
                "POST", "/v1/traces", body, {"Content-Type": "application/x-protobuf"}
            )
            response = connection.getresponse()
            if response.status != 200:
                raise OSError("OTLP")
            from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
                ExportTraceServiceResponse,
            )

            data = response.read(4097)
            if len(data) > 4096:
                raise OSError("OTLP_SIZE")
            reply = ExportTraceServiceResponse.FromString(data)
            if reply.partial_success.rejected_spans:
                raise OSError("OTLP_REJECTED")
        finally:
            connection.close()

    return send


class Telemetry:
    def __init__(
        self,
        tenant: str,
        key: bytes,
        send: Callable[[bytes], None],
        *,
        capacity: int = 256,
        sampled: bool = True,
    ):
        if not tenant or len(key) < 32 or not 1 <= capacity <= 4096:
            raise ValueError("TELEMETRY_CONFIG")
        self.tenant = tenant
        self.key = key
        self.sampled = sampled
        self._closed = False
        self._send = send
        self._queue: Queue[bytes | None] = Queue(capacity)
        self._lock = Lock()
        self._counts: Counter[str] = Counter()
        self.logs: deque[Data] = deque(maxlen=capacity)
        # Explicit empty context and resource prevent ambient baggage, process
        # metadata and OTEL_RESOURCE_ATTRIBUTES leaking onto the wire.
        provider = TracerProvider(
            resource=Resource({"service.name": "yodel"}),
            sampler=ALWAYS_ON,
            shutdown_on_exit=False,
        )
        self._tracer = provider.get_tracer("yodel.host")
        self._thread = Thread(target=self._drain, daemon=True)
        self._thread.start()

    def _count(self, name: str) -> None:
        with self._lock:
            self._counts[name] += 1

    def metrics(self) -> Data:
        with self._lock:
            return dict(
                {"drops": 0, "retries": 0, "exported": 0, "errors": 0, "duplicates": 0},
                **self._counts,
                queue=self._queue.qsize(),
            )

    def _drain(self) -> None:
        while True:
            payload = self._queue.get()
            try:
                if payload is None:
                    return
                for attempt in range(2):
                    try:
                        self._send(payload)
                        self._count("exported")
                        break
                    except Exception:
                        self._count("drops" if attempt else "retries")
            finally:
                self._queue.task_done()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._queue.join()
        self._queue.put(None)
        self._thread.join()

    def _mac(self, *parts: str) -> str:
        return hmac.digest(self.key, canonical([self.tenant, *parts]), "sha256").hex()

    def _links(self, correlation: str, prior: Any) -> list[Link]:
        if isinstance(prior, dict) and set(prior) == {"traceparent", "seal"}:
            raw, seal = prior["traceparent"], prior["seal"]
            if (
                isinstance(raw, str)
                and re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-0[13]", raw)
                and isinstance(seal, str)
                and seal.isascii()
                and hmac.compare_digest(self._mac("link", correlation, raw), seal)
            ):
                ctx = W3C.extract({"traceparent": raw}, context=Context())
                link = get_current_span(ctx).get_span_context()
                if link.is_valid:
                    return [Link(link)]
        return []

    def _finish(self, span: Span, name: str, correlation: str, failed: bool) -> None:
        try:
            outcome = "error" if failed else "ok"
            span.set_attribute("outcome", outcome)
            span.end()
            if not isinstance(span, ReadableSpan):
                raise ValueError("NON_RECORDING")
            payload = encode_spans([span]).SerializeToString()
            if len(payload) > 4096:
                raise Full
            with self._lock:
                if self._closed:
                    raise Full
                self.logs.append(
                    dict(event=name, correlation=correlation, outcome=outcome)
                )
                self._queue.put_nowait(payload)
        except Exception:
            self._count("drops")


# Context is private and never attached to the OpenTelemetry global provider.
_active: ContextVar[tuple[Telemetry, str, Context] | None] = ContextVar(
    "yodel_segment", default=None
)


@contextmanager
def segment(
    route: Telemetry | None, tenant: str, objective: str, build: str, prior: Any = None
) -> Iterator[Data | None]:
    if route is None or route.tenant != tenant or not route.sampled:
        token = _active.set(None)
        try:
            yield None
        finally:
            _active.reset(token)
        return
    try:
        correlation = route._mac("objective", objective)
        span = route._tracer.start_span(
            "wake",
            context=Context(),
            links=route._links(correlation, prior),
            attributes={
                CORRELATION: correlation,
                "langsmith.span.kind": "chain",
                "build": build if build in ("v1", "v2") else "other",
            },
        )
        context = set_span_in_context(span, Context())
        carrier: dict[str, str] = {}
        W3C.inject(carrier, context=context)
        parent = carrier["traceparent"]
        reference = dict(
            traceparent=parent, seal=route._mac("link", correlation, parent)
        )
    except Exception:
        route._count("drops")
        with segment(None, tenant, objective, build):
            yield None
        return
    token = _active.set((route, correlation, context))
    failed = True
    try:
        yield reference
        failed = False
    finally:
        _active.reset(token)
        if failed:
            route._count("errors")
        route._finish(span, "wake", correlation, failed)


@contextmanager
def step(name: str) -> Iterator[None]:
    active = _active.get()
    if not active or name not in NAMES:
        yield
        return
    route, correlation, context = active
    try:
        kind = {"model": "llm", "tool": "tool"}.get(name, "chain")
        span = route._tracer.start_span(
            name,
            context=context,
            attributes={CORRELATION: correlation, "langsmith.span.kind": kind},
        )
        token = _active.set((route, correlation, set_span_in_context(span, context)))
    except Exception:
        route._count("drops")
        yield
        return
    failed = True
    try:
        yield
        failed = False
    finally:
        _active.reset(token)
        route._finish(span, name, correlation, failed)


def traced(name: str) -> Callable[[Callable[P, T]], Callable[P, T]]:
    def decorate(fn: Callable[P, T]) -> Callable[P, T]:
        @wraps(fn)
        def call(*args: P.args, **kwargs: P.kwargs) -> T:
            with step(name):
                return fn(*args, **kwargs)

        return call

    return decorate
