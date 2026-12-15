# Autorun log

One line per run by the `autorun` lane, newest at the bottom. Format and rules: `docs/autorun-queue.md`.

- 2026-11-08 11:46 UTC AR.1 DONE: Added tools/truth/team_times.py and test_team_times.py. Test passes: temp git repo with 3 messages, one 2h off reported exactly.
- 2026-11-08 11:46 UTC AR.2 DONE: Ran team_times.py on repo, committed docs/logs/autorun-team-times-2026-11-08.log. 8 findings (5 from 2026-11-03 ~5.5h diff, 3 from 2026-11-07/08 54-492min diff), 0 not_checkable.

- 2026-12-15 16:17 UTC AR.9 DONE: Added tools/truth/test_check_citations.py. It runs tools/check-citations.py --root on a temp tree. Plant (docs cites a missing docs/missing-target.md) -> exit 1, names exactly that path. Control (target created) -> exit 0. Discover: Ran 2, OK. tools/check-citations.py not edited.
