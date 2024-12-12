# CanaryBench

CanaryBench is a runnable Windows-fleet regression-gate demo. It ingests deterministic synthetic telemetry, stores it in DuckDB, compares OS builds by hardware and graphics-driver cohort, and exports the evidence behind a gate decision. The default demo proves both **PASS** for a healthy candidate and **BLOCK** for an injected driver regression; it needs Docker Compose, not a real fleet or Windows device.

## Product walkthrough

[![CanaryBench product walkthrough (animated preview)](artifacts/CanaryBench-product-walkthrough-preview.gif)](artifacts/CanaryBench-product-walkthrough.mp4)

[Open the full-resolution MP4](artifacts/CanaryBench-product-walkthrough.mp4).

## Run the demo

With Docker Compose v2 installed, run this from the repository root:

```sh
docker compose up --build --wait --wait-timeout 900 && docker compose logs --no-log-prefix seed
```

The first run builds the API and React UI images, starts the API, loads two synthetic 1,000-device / 10-minute scenarios, runs and checks the gate for each scenario, and then marks the dashboard ready. The seed log prints the gate report and confirms the expected exit codes: **healthy PASS (0)** and **driver-regression BLOCK (4)**. Open <http://localhost:8080/dashboard/>. The API health endpoint is <http://localhost:8000/health>.

The stack listens on host loopback only. The named `canarybench-data` volume keeps the DuckDB file across restarts. To remove the demo database and containers:

```sh
docker compose down --volumes --remove-orphans
```

The default `all` scenario keeps both comparison windows, so a manual gate across the last hour should block. Run the same CLI command as CI:

```sh
docker compose exec api canarybench-cli gate --baseline 26100.1 --canary 26100.2
```

That command prints a machine-readable saved report and exits **4** for the combined demo data. To isolate one scenario, stop and remove the existing volume, then start Compose with `CANARYBENCH_DEMO_SCENARIO=healthy` or `CANARYBENCH_DEMO_SCENARIO=driver-regression`. The seed service accepts `all`, `healthy`, or `driver-regression`; its expected outcomes are enforced before the dashboard starts.

## Architecture

```mermaid
flowchart LR
  Agent[Windows C++ collector\nlocal SQLite outbox] -->|HTTPS telemetry batches| API
  Replay[Compose seed service\nsynthetic replay CLI] -->|HTTP telemetry batches| API
  CLI[canarybench-cli] -->|POST /v1/gate| API
  API[FastAPI receiver\nbounded single writer] -->|raw observations + saved decisions| DB[(DuckDB\nnamed Compose volume)]
  UI[React dashboard\nnginx same-origin proxy] -->|read-only dashboard API| API
  API -->|gate and cohort evidence| CLI
```

In Compose, `api` owns the DuckDB connection and writes, `seed` is a one-shot replay and gate-check job, and `ui` serves the built React dashboard while proxying its read-only API calls to `api`. The C++ Windows collector is built and measured separately in CI; it is not required to run the demo.

## Sample exported Root-Cause Triage Report

The default regression scenario adds a 5,000 ms boot delay to candidate notebooks using graphics driver `32.0.2`. The saved gate evidence identifies one blocking cohort finding:

| Status | OS build | Cohort | Metric | Baseline | Candidate | Δ | Adjusted p |
|:--|:--|:--|:--|--:|--:|--:|--:|
| BLOCK | 26100.2 | Synthetic Notebook / 32.0.2 | Boot duration (p95) | 14,184.4 ms | 19,645.6 ms | +5,461.2 ms | 5.75e-14 |

The dashboard exports its selected saved report as Markdown or JSON, generated from the seeded gate report rather than a hand-authored threshold example.

## Windows collector overhead

The Windows CI job is configured to build the Release collector and measure a 135-second offline run using a temporary SQLite queue. CPU is process time as a percentage of one logical core; RAM is peak working set; disk reports process write-transfer bytes and SQLite queue-file growth per successful observation. These are CI-runner measurements, not estimates or fleet-wide guarantees.

| Measurement | Result | Method |
|:--|--:|:--|
| CPU | 0.3819% of one logical core | Average over 135 seconds |
| Peak RAM | 19,431,424 bytes (18.53 MiB) | Peak working set |
| Process disk writes | 39,357.3 bytes / observation | Windows process write-transfer counter |
| SQLite outbox growth | 5,461.3 bytes / observation | Temporary queue-file growth |

Measured on a `windows-latest` runner over 3 successful observations in 135 seconds; see the [Windows collector job](https://github.com/Sehaan-1/CanaryBench/actions/workflows/demo.yml). A successful run uploads the raw `collector-overhead-windows` JSON artifact for 14 days. Measurements will vary by runner; the collector has a 1% one-core CPU and 25 MB peak-working-set acceptance budget. No network upload is enabled during measurement.

## Verify and develop

The workflow is configured to run Python tests and static checks, frontend checks and production build, and a clean Compose startup for each gate outcome. From a local Python 3.12 environment with [uv](https://github.com/astral-sh/uv), run the Python checks with:

```sh
uv sync --locked --python 3.12
uv run --locked pytest -q -W error
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked mypy
```

Run the dashboard checks and build with Node.js 22:

```sh
npm ci --prefix web
npm --prefix web run check
npm --prefix web run build
```

The replay CLI accepts an input capture or generates bounded deterministic fleets; generated data is demo-only. Use a separate database for real observations, protect captures and local queues, and scrub private fleet data before replaying it.
