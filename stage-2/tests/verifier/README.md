# Verifier tests (stage 1)

Black-box HTTP tests written from the specification only.

    cd stage-1/tests/verifier
    IMAGE=<built image> python -m pytest -q          # starts limited containers itself
    BASE_URL=http://127.0.0.1:8080 python -m pytest -q   # skips the restart tests

`IMAGE` runs the service with `--cpus 2 --memory 3g`; the restart and two-instance
import tests need it.
