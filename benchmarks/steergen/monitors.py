from pathlib import Path
from src import Steer
import src

ROOT = Path(src.__file__).resolve().parents[1]
PATHS = dict(
    booking="paper/equipment_booking",
    telecom="tau2/telecom/telecom_bill",
    line="tau2/telecom/telecom_line",
    airline="tau2/airline/airline_user",
    hardware="mantra/operation/operations_hardware",
    cabin="mantra/cabin_safety/cabin_bag",
    sasquatch="mantra/sneaky_sasquatch/sasquatch_safety",
)


def monitor(domain, *, explain=False):
    return Steer(
        ROOT / "policies" / (PATHS[domain] + ".policy"),
        explain=explain,
        verbose=False,
        cache_dir=ROOT / "out/yodel-comparison",
    )


if __name__ == "__main__":
    for domain in PATHS:
        print(domain, flush=True)
        monitor(domain)
