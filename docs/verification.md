# Integration verification

| Evidence | Checked |
| --- | --- |
| Automated | `python3 run_tests.py` passed 199 harness tests and seven installer tests from a clean `git checkout-index` export in a directory with spaces. The export used a temporary index and disposable HOME directories. Numbered scenarios 01–29 are in `live/harness/test_integration.py`. Scenario 30 runs the installer and rollback scripts in `test_install.py`. |
| Mock | Herdr lifecycle tests use fake backend commands. Dispatch scenarios exercise the CLI handler with mocked providers. A separate subprocess test runs `harness.py dispatch`, `herdr_role.py` and a fake legacy multiplexer. It reads the persisted Codex quota cache, launches Claude, records the fallback and collects the report. Separate bug and Critical journeys run fake Herdr subprocesses that build fenced reports from the schemas in the actual packets. |
| Static | Checked the workflow reference against the harness parser and lead command allowlist. Checked the staged diff for whitespace errors. |
| Real | Tests run Git and the Python installer and rollback against temporary repositories and fake HOME. The smoke test runs production hooks for workflow docs, temporary reports, the role launcher and Herdr and harness management commands. |
| Not verified | No real HOME installation, live Claude/Herdr journey, provider billing or quota probe, or independent acceptance. External provider and real release behavior remain unverified. |

## Lead gate compatibility

The differential fixture executes both the original `ed2052b` hook and the current hook using the review's P1 command and file table. The original hook and baseline installer files are stored in the test fixture archive. The ledger fixture retains the measurement fields used by the tests and omits free-form notes.

The legacy shell-variable test uses a fixed project path so an export under `/tmp` does not change its semantics. The legacy Lead fixtures emulate normal project ownership while using disposable paths. The new tests check bounded reads, role launch from unusual working directories, secrets and worker prompt resets.

## Remaining scenario gaps

The numbered tests cover one production path per scenario. They do not exhaustively verify every acceptance clause. Permission and retry edge cases, role and revision checks and crash-after-append recovery also have focused suites. Real activation and the full mixed-role journey belong to the release step.


## Pre-existing shell limitations

The project read budget applies to the Read tool. The baseline allows `cat x > /tmp/packet` to write project source to a temporary file without spending that budget. The baseline also allows some shell-command reads of secrets, including `cp .env /tmp/packet` and interpreter reads. The current gate keeps that behavior.

Report receipts catch role, actor and report mismatches. A lead with a general shell can forge local records, so receipts cannot prove independence.
