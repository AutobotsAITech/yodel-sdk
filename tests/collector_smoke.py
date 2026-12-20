"""Optional real Collector fan-out test with two isolated loopback destinations."""

from contextlib import ExitStack
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import subprocess
import tempfile
from threading import Thread
import time

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from host.policy import require
from host.telemetry import CORRELATION, Telemetry, collector, segment, step
from yodel import ROOT, inquiry
from yodel.replay import write


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
        if (
            self.path != "/v1/traces"
            or self.headers.get("x-api-key") != self.server.key
            or b"never-export-this" in data
        ):
            self.send_error(400)
            return
        for resource in ExportTraceServiceRequest.FromString(data).resource_spans:
            for scope in resource.scope_spans:
                for span in scope.spans:
                    self.server.received[span.span_id.hex()] = dict(
                        trace=span.trace_id.hex(),
                        parent=span.parent_span_id.hex(),
                        name=span.name,
                        attributes={
                            a.key: a.value.string_value for a in span.attributes
                        },
                        links=[link.span_id.hex() for link in span.links],
                    )
        self.send_response(200)
        self.send_header("Content-Type", "application/x-protobuf")
        self.end_headers()


def main():
    with ExitStack() as stack:
        env = dict(PATH=os.environ["PATH"], LANGSMITH_API_KEY="loopback-only")
        sinks = []
        for name in ("LANGSMITH", "SECONDARY"):
            server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
            server.key = env["LANGSMITH_API_KEY"] if not sinks else None
            server.received = {}
            sinks.append(server.received)
            stack.callback(server.server_close)
            stack.callback(server.shutdown)
            Thread(target=server.serve_forever, daemon=True).start()
            env[name + "_OTLP_TRACES_ENDPOINT"] = (
                f"http://127.0.0.1:{server.server_port}/v1/traces"
            )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        config = (
            Path(stack.enter_context(tempfile.TemporaryDirectory())) / "collector.yaml"
        )
        config.write_text(
            (ROOT / "ops/collector.yaml")
            .read_text()
            .replace("127.0.0.1:4318", f"127.0.0.1:{port}")
        )
        proc = subprocess.Popen(["otelcol-contrib", "--config", config], env=env)
        stack.callback(proc.wait, 10)
        stack.callback(proc.terminate)
        for _ in range(100):
            require(proc.poll() is None, "COLLECTOR_START")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
                break
            except OSError:
                time.sleep(0.05)
        else:
            raise TimeoutError("COLLECTOR")
        previous = None
        for stage, expected in [("resolved", "NEEDS_APPROVAL"), ("verified", "ALLOW")]:
            route = Telemetry("local", b"a" * 32, collector(port))
            try:
                with segment(
                    route, "local", "never-export-this", "v1", previous
                ) as previous:
                    with step("graph"), step("harness"), step("agent"), step("tool"):
                        require(
                            inquiry.run(stage)["decision"]["verdict"] == expected,
                            "DECISION",
                        )
            finally:
                route.close()
            require(route.metrics()["exported"] == 5, "EXPORT")
        for _ in range(100):
            if all(len(sink) == 10 for sink in sinks):
                break
            time.sleep(0.1)
        records = sinks[0]
        require(len(records) == 10 and records == sinks[1], "FANOUT")
        require(
            len({row["attributes"][CORRELATION] for row in records.values()}) == 1,
            "CORRELATION",
        )
        roots = {k: r for k, r in records.items() if r["name"] == "wake"}
        require(
            len(roots) == 2
            and sum(len(r["links"]) for r in roots.values()) == 1
            and any(a in r["links"] for a in roots for b, r in roots.items() if a != b),
            "RESTART",
        )
        write(
            ROOT / "artifacts/diagnostic/collector.json",
            dict(localOnly=True, receivers=2, spans=records),
        )


if __name__ == "__main__":
    main()
