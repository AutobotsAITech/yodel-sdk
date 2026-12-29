"""Run the trusted service factory from an installed application package."""

import argparse
from importlib import import_module
import json
import logging
from signal import SIGINT, SIGTERM, signal
from threading import Event
from time import monotonic

from . import Data
from .assistant import Assistant

log = logging.getLogger(__name__)


def tick(host: Assistant, *, alert_seconds: int) -> Data:
    began = monotonic()
    runs = host.work()
    counts = host.store.metrics()
    for run in runs:
        log.info(
            json.dumps(
                dict(
                    event="progress",
                    plan=run.context["assistantPlan"],
                    run=run.id,
                    state=run.status,
                    operation=run.operation,
                )
            )
        )
    if (
        counts["uncertain_calls"]
        or counts["partial_plans"]
        or counts["errors"]
        or counts["handed_over"]
        or (counts["oldest_hold_seconds"] or 0) >= alert_seconds
    ):
        log.warning(json.dumps(dict(event="investigate", metrics=counts)))
    return dict(
        event="poll",
        moved=len(runs),
        metrics=counts,
        milliseconds=int((monotonic() - began) * 1000),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("factory", help="trusted installed module:factory")
    parser.add_argument("command", choices=("ready", "once", "serve", "metrics"))
    parser.add_argument("--interval", type=int, default=5)
    parser.add_argument("--alert-seconds", type=int, default=300)
    args = parser.parse_args()
    if min(args.interval, args.alert_seconds) <= 0:
        parser.error("Times must be positive")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    stop = Event()
    for sig in SIGTERM, SIGINT:
        signal(sig, lambda *_: stop.set())
    module, name = args.factory.split(":")
    host: Assistant = getattr(import_module(module), name)()
    try:
        if args.command == "ready":
            host.ready()
            print("ready")
            return
        if args.command == "metrics":
            print(json.dumps(host.store.metrics()))
            return
        while not stop.is_set():
            log.info(json.dumps(tick(host, alert_seconds=args.alert_seconds)))
            if args.command == "once":
                return
            stop.wait(args.interval)
    finally:
        host.close()


if __name__ == "__main__":
    main()
