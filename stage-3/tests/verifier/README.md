# Verifier tests (stage 2; stage 1 checks included)

Black-box HTTP tests written from the specification only.

    cd stage-1/tests/verifier
    IMAGE=<built image> python -m pytest -q          # starts limited containers itself
    BASE_URL=http://127.0.0.1:8080 python -m pytest -q   # skips the restart tests

`IMAGE` runs the service with `--cpus 2 --memory 3g`; the restart and two-instance
import tests need it.

`STAGE1_IMAGE=<stage 1 image>` also runs the upgrade tests. The dashboard tests need Playwright
with Chromium (the kickoff checkout's virtualenv has both).
