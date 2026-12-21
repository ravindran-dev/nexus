# Demo guide: Operation Chennai Flood (SYNTHETIC)

## One command

```
pip install -e ".[all,dev]"        # once
python scripts/demo_scenario.py    # paced; add --fast for no pauses
```

It needs Python 3.11+ and the packages above. At run time it needs no internet, no accounts, no fixed ports. Free ports are
picked automatically.

| Option | Effect |
|---|---|
| `--fast` | No pauses (what the regression test uses) |
| `--hold` | Leave the four nodes running after the story so you can open the dashboards; Ctrl+C stops and cleans up |
| `--keep` | Keep the demo directory (node logs, databases, `demo_run.json`) |
| `--record` | Also write the run to `benchmarks/results/demo_run.json` |

## What runs

- A new synthetic group, created for this run only: group name "Operation Chennai Flood
  (SYNTHETIC)" with fresh keys. All reports and resources are flagged `synthetic`.
- Four separate `nexus node` processes, each with its own identity, SQLite database and HTTP API:

  ```
  A Control Room (admin) - B Volunteer Relay - C Field Responder - D Zone Coordinator
  ```

  The topology is a chain, so A and D only ever meet through relays.
- A short-lived fifth process, E (a spare handset), used only in step 4.

## The story and its checks

| Step | What happens | Checked |
|---|---|---|
| 1 | Processes start and link | all four linked |
| 2 | B reports a rooftop rescue | reaches D after 2 relays, `hops=2` |
| 3 | C reports the same rooftop | A gets a duplicate *suggestion* with an evidence score; the coordinator links it; both originals are kept |
| 4 | E sends A one tampered event (payload changed after signing) and one forged event (claims to be from B) | both quarantined (`bad_event_id`, `bad_signature`); neither appears in A's state |
| 5 | Partition {A,B} \| {C,D}; each side books boat-2 | replicas diverge; D's booking is `awaiting_owner`, because boat-2's owner is on the other side |
| 6 | Reconnect | all digests equal; the double booking is a `resource_overallocated` conflict; it is cleared only when a human cancels one booking |
| 7 | Stop C, report on B, restart C | C's database passes `nexus verify` while stopped; after restart C catches up and all replicas agree |

The script exits 0 only if every check passes, and prints `N/N checks passed`.

## Cleanup and safety

- Data goes to a new temporary directory (`nexus-demo-*` in the system temp folder) that
  carries a `.nexus-demo` marker. Only that directory is deleted, and only if the marker is
  present. Existing data directories, including `~/.local/share/nexus` and any `demo-data/`, are
  never read or written.
- Every process the script started is stopped on exit, including after a failure or Ctrl+C.
- Partitions use the demo-only `/api/demo/partition` hook. Nodes started with `nexus up` (real
  use) refuse it.

## Regression test

`tests/test_demo.py` runs `--fast` and checks:

- exit code 0, at least 12 checks, all passing;
- the forged/tampered, conflict and catch-up checks are present;
- the temporary directory is gone and no new `nexus-demo-*` directory is left behind.

The latest recorded run is in `benchmarks/results/demo_run.json`: 12/12 checks, about 6 s.

## What this does not show

The nodes run on one machine over localhost TCP. This shows protocol and coordination
behaviour, not radio range, interference, battery or physical multi-hop performance. Those
need `docs/PHYSICAL_DEVICE_TEST_PLAN.md`.

The older in-process `nexus demo` command still exists. It starts four nodes in one process
with no seeded scenario, for manual exploration.
