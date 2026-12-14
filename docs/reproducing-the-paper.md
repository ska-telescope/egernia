# Reproducing the paper's benchmark

How to rebuild what the egernia article measures: generate the data, deploy
the three servers, run the experiments, and turn the runs into the article's
tables and figures. Every step is a command in this repository. The design,
the hypotheses and the reasons behind each choice are in the protocols this
page links to; they were tagged before the data existed and are not repeated
here.

All commands run from the repository root.

## What you need

- A dedicated Linux host with Docker and Docker Compose, and nothing else
  running on it. The published runs used 30 vCPUs and 120 GiB: three servers
  on 8 cores each (cpusets 0–7, 8–15, 16–23) and the load generator on six
  (24–29). The drivers pin by core number and refuse to measure when a
  foreign container is busy.
- [`uv`](https://docs.astral.sh/uv/), `psql`, `shasum` and `taskset` on the
  host.
- About 45 hours of wall clock for the two comparison tables, 8 for the
  backend comparison and 14 for the scaling tiers. A smoke scenario for each
  proves the pipeline in minutes and measures nothing.

A laptop can run every step with the smoke scenarios. It cannot produce
numbers worth quoting.

## 1. Deploy egernia

Build the images with the pinned skycell commit, then bring the stack up
under the comparison's pins (8 cores, 8 GiB, one API worker) with the skycell
geometry backend:

```bash
SKYCELL_REF=0d998bd928e026da05631e6f0e9b3b6dbab7570d \
  docker compose -p egernia build db tap-api tap-executor

docker compose -p egernia -f docker-compose.yml \
  -f benchmarks/tap-compare/final-skycell/pins/egernia-w1.yml \
  -f benchmarks/tap-compare/final-skycell/pins/skycell.yml \
  up -d db tap-api tap-executor
```

The API creates the tables and the `ivoa.obscore` relation when it starts.
The project name `egernia` matters: the drivers look for the containers and
the volume under it.

## 2. Generate the data

Two steps. The seeder fills the database; the export writes the corpus the
other two servers ingest.

```bash
# the compose file's development credentials
export TAP_DATABASE_URL=postgresql://tap:<password>@localhost:5432/tap

TARGET_PRODUCTS=500000 PYTHONPATH=dataset \
  uv run --group dataset python -m egernia_dataset.seed

scripts/export_obscore_snapshot.sh benchmarks/tap-compare/corpus
```

**The seeder** (`dataset/egernia_dataset/seed.py`) generates whole projects
until the target is reached. A project is 128 data products, so half a
million products rounds up to 3907 projects and 500,096 ObsCore rows. It
waits for the API to have created the schema, and it is safe to run again:
every statement is idempotent and an interrupted run resumes where it
stopped. Every value is a function of the seed in
`dataset/config/datasets.yaml`, the row index and the field name, so the same
seed always produces the same rows. `BATCH_PROJECTS`, `SOFTWARE_CANDIDATES`
and `SCHEMA_WAIT_SECONDS` are optional; the defaults are the ones the
published runs used.

**The export** (`scripts/export_obscore_snapshot.sh`) writes the thirty
mandatory ObsCore columns to `obscore.csv`, ordered by `obs_publisher_did`
so the same database always gives a byte-identical file, and `dataset.json`
with the row count and the SHA-256 digest. Check both before going on:

```text
rows    500096
sha256  bc4110500860dfdf09377bf1c1442220c424a8edd58217e21d78734b009f6007
```

The drivers verify this digest and the row count in every server and refuse
to measure on a mismatch.

The backend comparison (experiment 1 below) needs a second egernia on
pg_sphere, with its own volume. Bring it up, then run the seeder again with
`TAP_DATABASE_URL` pointing at its database port, 15432:

```bash
docker compose -p egernia-pgs -f docker-compose.yml \
  -f benchmarks/tap-compare/final-skycell/pins/egernia-ab-pgsphere.yml \
  up -d --no-build db tap-api tap-executor
```

## 3. Deploy DaCHS and argus

Each is deployed as its own project documents, and each ingests
`benchmarks/tap-compare/corpus/obscore.csv` on its first start.

```bash
cd benchmarks/tap-compare

# GAVO DaCHS: the Debian package, DaCHS and its PostgreSQL in one container
docker compose -p tap-compare -f docker-compose.dachs.yml \
  -f final-skycell/pins/dachs.yml -f final-skycell/pins/dachs-as-gavo.yml \
  up -d --build

# CADC argus: the vendor image over PostgreSQL 17 with pg_sphere
docker compose -p tap-compare -f docker-compose.argus.yml \
  -f final-skycell/pins/argus.yml \
  up -d --build

cd ../..
```

DaCHS takes about fifteen minutes to import the corpus. The three TAP roots
are then:

| server | TAP root | cores |
| --- | --- | --- |
| egernia | `http://localhost:8080` | 0–7 |
| DaCHS | `http://localhost:8081` | 16–23 |
| argus | `http://localhost/argus` | 8–15 |

What each deployment is, and why it is the fair one, is in
[`argus/PROTOCOL.md`](https://github.com/ska-telescope/egernia/blob/main/benchmarks/tap-compare/argus/PROTOCOL.md)
and
[`final/PROTOCOL.md`](https://github.com/ska-telescope/egernia/blob/main/benchmarks/tap-compare/final/PROTOCOL.md).

## 4. Run the benchmark

Each experiment has one driver. A driver brings its stacks up under their
pins, checks every promise the pins make (row counts, the corpus digest,
PostgreSQL settings, worker counts, cpusets, the geometry backend), runs the
gates (`taplint` conformance and the cross-server agreement check) and only
then measures. Run them one at a time; each refuses while another is alive.

Two stacks share cores 8–15: argus, and the pg_sphere egernia of experiment 1.
So `ab.sh` refuses while argus is running, and `run.sh` and `scaling.sh`
refuse while the pg_sphere stack is. Stop one before starting the other:

```bash
# before experiment 1
docker compose -p tap-compare -f benchmarks/tap-compare/docker-compose.argus.yml stop

# after experiment 1, before experiments 2 and 3
docker compose -p egernia-pgs -f docker-compose.yml \
  -f benchmarks/tap-compare/final-skycell/pins/egernia-ab-pgsphere.yml stop
```

`run.sh` and `scaling.sh` start argus again themselves, under its pins.

Start with a smoke run of each, in the same order and with the same stops:

```bash
SCENARIO=backend-ab-smoke       benchmarks/tap-compare/final-skycell/ab.sh
PHASE=a SCENARIO=final-smoke    benchmarks/tap-compare/final-skycell/run.sh
SCENARIO=scaling3-skycell-smoke benchmarks/tap-compare/final-skycell/scaling.sh
```

Then the measurements. Each is launched detached because it runs for hours,
and each must have finished before the next is launched: wait for its log to
end with the `publish with:` line.

```bash
# experiment 1: skycell against pg_sphere, about 8 h (argus stopped)
nohup setsid benchmarks/tap-compare/final-skycell/ab.sh > ab.log 2>&1 &

# experiment 2: the three-way comparison, about 21 h per phase
# (pg_sphere stack stopped; phase A finished before phase B starts)
PHASE=a nohup setsid benchmarks/tap-compare/final-skycell/run.sh > final-a.log 2>&1 &
PHASE=b nohup setsid benchmarks/tap-compare/final-skycell/run.sh > final-b.log 2>&1 &

# experiment 3: the scaling tiers at 8, 16 and 24 CPUs, about 14 h
nohup setsid benchmarks/tap-compare/final-skycell/scaling.sh > s3.log 2>&1 &
```

### The standby experiment

The article's standby experiment was measured with egernia on pg_sphere and
was not repeated on skycell. Its driver, `scaling-replicas/run.sh`, does not
layer `skycell.yml`, and it works on the containers and the volume of the
`egernia` project. That volume, seeded in step 2, holds skycell footprints,
and an API on pg_sphere refuses to start against them. The experiment
therefore needs the `egernia` volume seeded on pg_sphere, which cannot exist
at the same time as the skycell one.

Run it as a separate pass, after experiments 1 to 3 are published, or on a
host of its own:

```bash
# removes the egernia project's containers and its seeded volume
docker compose -p egernia down -v

# the same stack on pg_sphere, the compose file's default backend
docker compose -p egernia up -d --build db tap-api tap-executor
TARGET_PRODUCTS=500000 PYTHONPATH=dataset \
  uv run --group dataset python -m egernia_dataset.seed

nohup setsid benchmarks/tap-compare/scaling-replicas/run.sh > replicas.log 2>&1 &
```

`down -v` deletes the skycell data. The seeder is deterministic, so step 2
brings it back, but the three-way experiments cannot run until it has.

Follow a run with `grep PROGRESS <log>`. A run that stops can be continued
with `RUN_NAME=<run directory>`; a run never overwrites another. `ONLY=egernia`
measures egernia's rungs alone while the other two stay up and idle, which is
how the article's reruns after a fix were made.

Results land in `benchmarks/tap-compare/results/<UTC stamp>-<commit>-<label>/`:
every request as Parquet, a summary per rung, the resource samples, the VOSI
documents, the `taplint` reports and the pins as applied.

The order, the cores, the grid and the hypotheses are in
[`final-skycell/PROTOCOL.md`](https://github.com/ska-telescope/egernia/blob/main/benchmarks/tap-compare/final-skycell/PROTOCOL.md)
and
[`scaling-replicas/PROTOCOL.md`](https://github.com/ska-telescope/egernia/blob/main/benchmarks/tap-compare/scaling-replicas/PROTOCOL.md).

## 5. Publish a run

```bash
uv run --group tap-compare python benchmarks/tap-compare publish --run <run directory>
```

This renders the run into `docs/performance/<run directory>/`: the report
(`index.md`) with a verdict per cell, `summary.csv`, `resources.csv` and the
provenance. The runs behind the article are listed in
[Performance](performance/index.md).

## 6. Rebuild the article's tables and figures

`benchmarks/tap-compare/paper/make_final.py` reads the published run
directories and writes the three comparison tables and the two scaling
figures. It writes into `./tables` and `./figures` of the current directory;
`--tables` and `--out` name other destinations:

```bash
P=docs/performance
uv run --no-project --python 3.14 --with matplotlib==3.11.2 \
  python benchmarks/tap-compare/paper/make_final.py \
  --tables <dir for the tables> --out <dir for the figures> \
  --run-ab $P/20261117T003742Z-d360fb1e-tap-compare \
  --run-a  $P/20261117T203446Z-d360fb1e-tap-compare $P/20261123T081838Z-0809d7b3-tap-compare \
  --run-b  $P/20261119T203938Z-19e19fcb-tap-compare $P/20261123T145609Z-0809d7b3-tap-compare \
  --scaling $P/20261120T184934Z-61542dc1-tap-compare-scaling \
            $P/20261123T213856Z-0809d7b3-tap-compare-scaling \
            $P/20261124T020908Z-fb71a9ae-tap-compare-scaling \
  --replicas $P/20260910T084557Z-716fe2a1-tap-compare-scaling
```

These are the run directories the article uses. With them the script
reproduces the article's tables byte for byte. A run of your own gives its
own numbers: the same protocol on other hardware is a new measurement, not a
copy of this one.
