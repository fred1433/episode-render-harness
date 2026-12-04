# episode-render-harness

A small reference harness for rendering a long video episode shot by shot against a
generation API, and keeping the money safe when that API misbehaves halfway through.

Nothing here calls a real model. The provider is **simulated** (`render/provider.py`): it
keeps its own billing ledger, renders tiny test clips locally with FFmpeg, and fails on
purpose. Prices follow the shape of one public rule (Kling 3.0 Pro with audio on Runway's
API grid, 17 credits per second at $0.01 a credit, 3 to 15 s, read on 2026-12-04), only
so the dollar amounts in the traces have a realistic scale.

## What it shows

Each shot is a job with a key, a checkpoint and a line in the budget.

| Case | What the harness does | Test |
|---|---|---|
| Answer lost after the provider billed shot 37, worker killed, restarted | Finds the order by its key, keeps shots 1 to 36, pays nothing twice | `tests/test_kill_at_37.py` |
| Same, but the provider cannot look up by key | Marks shot 37 `unknown` and places no new order for it | `tests/test_kill_at_37.py` |
| The same job delivered twice with the same key | One order | `tests/test_cases.py` |
| Two workers reach for the same shot | One claim | `tests/test_cases.py` |
| Provider says SUCCEEDED, clip is 2 s long | ffprobe rejects it; the shot is never marked ready | `tests/test_cases.py` |
| Spend cap reached in the middle of the episode | Stops before the order that would cross it; unknown orders count | `tests/test_cases.py` |
| A late result for an older version of a shot | Ignored; the current version stays | `tests/test_cases.py` |
| Character reference version | Recorded for every shot | `tests/test_cases.py` |
| Provider key | Read from `SIM_PROVIDER_KEY` only; a canary value never reaches traces, logs, clips, this repository or the page build | `tests/test_canary.py` |

`render/naive.py` is a loop written for this exercise with four deliberate defects
(progress in memory, a fresh key per attempt, a budget counted on results received, no
clip measurement). Three tests document those defects so the before and after can be
compared on the same scenarios.

What this does **not** prove: visual consistency of a character across an episode. It
proves that every shot carries the reference version it was rendered with.

## Run it

Python 3.10 or later and FFmpeg (`ffmpeg`, `ffprobe`) on the path. No packages to install.

```sh
python3 -m unittest -v                        # all tests, about three minutes
python3 -m unittest tests.test_cases -v       # the fast ones, about fifteen seconds

export SIM_PROVIDER_KEY=any-local-value
python3 -m render.worker --mode harness --work out/ep1 --trace out/ep1.jsonl --shots 20
python3 -m render.worker --mode naive   --work out/ep2 --trace out/ep2.jsonl --shots 20 --lose-on 7
python3 -m render.provider out/ep1            # orders, spend and re-ordered shots from the ledger

python3 tools/make_traces.py                  # rewrites traces/*.json from committed code
```

Worker options: `--cap 40` (USD), `--hang-on 37`, `--lose-on 37`, `--truncate-on 58`,
`--no-lookup`, `--timeout-rate 0.03`, `--seed 37`, `--kept 6`.

## Traces

`traces/*.json` are produced by `tools/make_traces.py` from a real run of the code at the
commit named in each file (`code_commit`). Each holds the event list and the provider
ledger; every count shown on the companion page is recomputed from them.
