# Quick Tutorial: From Raw Data to Analysis

This guide walks through the full pipeline: download the stat.ink archive, convert it to Parquet, generate the EDA report, and run your own weapon/map/mode/patch analysis.

All commands run from the repo root (`dsan6000-final-project/`).

## 1. Set up the environment

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m pytest -q              # sanity check; runs offline
```

## 2. Download the raw archive (~1 GiB)

```bash
python scripts/download_data.py
```

This saves `data/raw/battle-results-csv.zip`. If the download is interrupted, rerun the same command and it resumes. The archive updates regularly; delete the ZIP and rerun to refresh it.

## 3. Ingest into Parquet

Start with a smoke test on the first 5 daily CSVs:

```bash
python scripts/ingest_archive.py --limit-files 5 --overwrite
```

If that works, run the full archive (this takes a while):

```bash
python scripts/ingest_archive.py --overwrite
```

Output goes to `data/processed/`:

| Path | What it is |
| --- | --- |
| `battles/balance_patch=<patch>/game_version=<ver>/*.parquet` | Every original column, stored as strings, partitioned by patch |
| `reports/version_summary.csv` | Records and date range per software version |
| `reports/balance_patch_summary.csv` | Records per balance era |
| `reports/patch_mode_counts.csv` | Records per patch and mode |
| `reports/patch_stage_counts.csv` | Records per patch and map |
| `reports/patch_weapon_counts.csv` | Picks, wins and observed win rate per patch and weapon (A1 excluded) |
| `reports/run_metadata.json` | Data-quality counts; check this first |

Need only the counts? Add `--summary-only` to skip writing Parquet.

## 4. Generate the EDA report

```bash
python scripts/eda_patches.py
```

This writes `reports/eda/eda_report.md` and three charts. It reads only the small summary CSVs, so it runs in seconds.

## 5. Quick analysis with the summary tables

The fastest way to start is `patch_weapon_counts.csv`, which is already aggregated:

```python
import pandas as pd

w = pd.read_csv("data/processed/reports/patch_weapon_counts.csv")

# Top weapons by observed win rate in one patch, ignoring rarely picked weapons
patch = w[(w.balance_patch == "12.0.0") & (w.picks_excluding_A1 >= 500)]
print(patch.sort_values("observed_pick_win_rate", ascending=False).head(10))

# How one weapon's pick count and win rate shift across reviewed patches
reviewed = w[~w.balance_patch.str.startswith("UNREVIEWED_")]
print(reviewed[reviewed.weapon == "wakaba"].sort_values("balance_patch"))
```

## 6. Deeper analysis from the Parquet files

The summary tables don't break results down by map or mode. For that, load the Parquet files. Read only the columns and patches you need, because the full dataset is large.

```python
import pandas as pd
import pyarrow.dataset as ds

dataset = ds.dataset("data/processed/battles", format="parquet", partitioning="hive")

slots = ["A2", "A3", "A4", "B1", "B2", "B3", "B4"]   # A1 (uploader) excluded
cols = ["balance_patch", "mode", "stage", "win"] + [f"{s}-weapon" for s in slots]

# Load one patch only
df = dataset.to_table(
    columns=cols,
    filter=ds.field("balance_patch") == "12.0.0",
).to_pandas()

# Keep valid outcomes and the ranked modes (drop Turf War, "nawabari")
df = df[df.win.isin(["alpha", "bravo"]) & (df["mode"] != "nawabari")]

# Reshape: one row per (battle, player slot)
long = df.melt(
    id_vars=["balance_patch", "mode", "stage", "win"],
    value_vars=[f"{s}-weapon" for s in slots],
    var_name="slot", value_name="weapon",
)
long = long[long.weapon.fillna("") != ""]
long["team"] = long.slot.str[0].map({"A": "alpha", "B": "bravo"})
long["won"] = (long.win == long.team).astype(int)

# Win rate by weapon x mode x stage, with a minimum sample size
summary = (
    long.groupby(["weapon", "mode", "stage"])
    .agg(picks=("won", "size"), win_rate=("won", "mean"))
    .reset_index()
    .query("picks >= 200")
    .sort_values("win_rate", ascending=False)
)
print(summary.head(20))
```

To compare across patches, change the filter to something like `ds.field("balance_patch").isin(["11.3.0", "12.0.0"])` and add `balance_patch` to the `groupby`.

### Same thing in Spark

```python
from pyspark.sql import SparkSession, functions as F

spark = SparkSession.builder.appName("splatoon3").getOrCreate()
df = spark.read.parquet("data/processed/battles")   # partitions become columns

slots = ["A2", "A3", "A4", "B1", "B2", "B3", "B4"]
long = df.select(
    "balance_patch", "mode", "stage", "win",
    F.explode(F.array(*[
        F.struct(F.lit(s[0]).alias("side"), F.col(f"`{s}-weapon`").alias("weapon"))
        for s in slots
    ])).alias("p"),
).where(F.col("win").isin("alpha", "bravo") & (F.col("p.weapon") != ""))

long = long.withColumn(
    "won", (F.col("win") == F.when(F.col("p.side") == "A", "alpha").otherwise("bravo")).cast("int")
)

(long.groupBy("balance_patch", "mode", "stage", F.col("p.weapon").alias("weapon"))
     .agg(F.count("*").alias("picks"), F.avg("won").alias("win_rate"))
     .where("picks >= 200")
     .orderBy(F.desc("win_rate"))
     .show(20, truncate=False))
```

## 7. Before you draw conclusions

- **Rows are uploads, not unique matches.** The same battle can be uploaded by several players.
- **The sample is volunteer data**, so it isn't representative of all players. Observed win rates describe this sample and are not causal weapon strength.
- **`UNREVIEWED_*` patches aren't verified balance eras.** Add older versions to `config/version_to_balance_patch.csv`, then rerun step 3 before comparing across those patches.
- **`period` is a 2-hour rotation window**, not an exact match time.
- **Set a minimum pick count** (for example `picks >= 200`) so rare weapon/map combinations don't produce extreme win rates.
- **Check `reports/run_metadata.json`** for CSV width anomalies and missing values before trusting the numbers.
