# Source this from anywhere. Paths come from the README's setup steps.
root=$(git rev-parse --show-toplevel)
export WORK=${WORK:-$root/artifacts/telecom-tau2/work}
export PATH=${MONA_BIN:-/private/tmp/yodel-mona-bin/bin}:$PATH
export PYTHONPATH=$WORK/steergen:$WORK/tau2/src:$root/benchmarks/steergen/telecom
export TAU2_DATA_DIR=$WORK/tau2/data
export PY=$WORK/env/bin/python
