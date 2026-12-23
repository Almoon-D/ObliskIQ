# AGENTS.md — ObliskIQ

A global, autonomous wealth manager for one IBKR account: the Hunter, whose working book is the thesis book (written ideas about companies, sectors and the economy from the LLM analyst and the owner, every one graded forward, traded as shares or long options; it may hold all investable capital while its record allows, MASTER_PLAN §5.5, DECISIONS D185) and whose systematic stock book stays unbuilt while no test of it can pass; a reserve where capital without a thesis waits (a static risk balance of bonds, gold, commodities and equities, §5.4, D194); and a hard decision, risk and execution layer. Python 3.14, Pydantic v2, IBKR Client Portal Web API (the Client Portal Gateway for paper, OAuth 1.0a for live; DECISIONS D42).

## Read first — your slice, not whole files

1. Your task: `make prompt S=<N>` prints the common header and your section of `docs/SESSION_PROMPTS.md`.
2. `docs/MASTER_PLAN.md` — the design. Do not re-derive or relitigate it. Read the §§ your prompt names, in full, before writing code; other §§ when a question sends you there.
3. `docs/DECISIONS.md` — why things are as they are; what was rejected. The entries that cite your §§ or touch your modules, and the previous session's.
4. `docs/ROADMAP.md` — the session table, "Where the evidence stands" and the latest session-log entry. Search the Follow-ups and the Live verification queue for your session's number and for a condition it meets (such as the first session with a working login); do not read them whole.
5. `docs/knowledge/` — observed broker and data-source behaviour, tagged by route and date: the files your work touches.

Find sections with `grep -n '^#'` and read them by line range. If the code contradicts the plan or your prompt, stop and report it in the PR description before writing code around it.

## Context budget

Read what the work in front of you needs, when it needs it.

- Legacy material is read per deliverable, when you start it, not all upfront. The snapshot of the three earlier repositories was deleted in Session 20; release `v0.28.0` is the last tree that holds it (`git fetch origin tag v0.28.0 --depth 1`, then `git show v0.28.0:legacy/<path>`; `docs/knowledge/legacy-findings.md` says what it was). It is frozen there, so a `legacy/…:a-b` range in a prompt (a prose section or a YAML key) is exact. Code is named by symbol: read it with the helpers and types it uses; a module you port, read whole. A range or a symbol is where reading starts, not a fence: follow what it calls.
- The snapshot's `MANIFEST.md` and lite's `config.yaml` are searched or read by range, never whole.
  Large data files (a universe, fixtures, CSVs) are inspected by script, `head` or `grep`.
- Read at the source yourself what you port or edit, and every money-path mechanic: broker replies and message ids, order types, failure modes, guards.
- Never poll. Background subagents and CI report when they finish.
- `docs/archive/` is searched, never read whole.

## Build for evidence (DECISIONS D150)

- An engine is built only for a hypothesis whose test left it sufficient or inconclusive-positive, as the mechanism the test ran. Nothing is built "for later". A hypothesis that can only be tested forward (the thesis book, D156) gets the least machinery that produces its record, in shadow.
- A test is not run when its probability of a sufficient outcome, before data and at the effect
  the literature supports net of decay, costs and tax, is below 0.5 (DECISIONS D154). θ is never
  raised to meet it.
- A prompt's `DO NOT BUILD` list is part of its scope. If the work seems to need something on it, stop and report.
- A session ends with something observable: a verdict, a command the owner can run, or a behaviour a test shows.

## Hard rules (money and safety)

- Mandate: no leverage, no shorting, no written options, no futures positions, no leveraged or inverse ETPs; long vanilla options only. What may be bought is decided by the active jurisdiction profile; reading any instrument as data is always allowed.
- No negative cash balance in any currency. Trades in a foreign currency are funded by a spot conversion first.
- Orders are always limit-capped: patient limits, IBKR algos with a limit cap, stop-limit exits. Never a plain market order.
- The LLM never sizes, never builds or sends orders, never overrides a gate. `llm/` must not import `decision/` or `execution/` (import-linter contract).
- Money paths fail closed. Only whitelisted reply messages are confirmed. `o354` (no market data) is confirmed only if the asset class's quote policy accepts delayed quotes, a fresh delayed quote exists and the order is limit-capped inside the collar; otherwise cancel and alert. Unknown message → cancel and alert. Options need real-time quotes by default.
- Idempotency: the intent id (`uuid7`) is the `cOID`; look it up before any placement.
- Kill switch: cancels working entry orders and blocks new risk; keeps protective exits. `flatten` is a separate, explicit command.
- **IBKR credentials.** Cloud sessions may hold **paper** credentials (the paper login the Gateway uses), never live ones, and never set profile `live`. OAuth keys (`.pem` files) are the live account's only: the `oauth` transport refuses any profile but `live`, and a paper run never looks for or reads them (DECISIONS D42). With profile `paper`, every broker write is refused unless the account id has a paper prefix from config; profile `live` needs the promotion gate and an owner command (the guards live in code, not in prose). Live calls in a session are read-only, except the paper order tests a prompt names explicitly, at minimum size or within a managed-capital cap the prompt states. Once the deployed bot runs paper continuously, sessions make no IBKR calls unless the owner says it is paused (one brokerage session per username). Without credentials, build against fixtures and mark checks `VERIFY-LIVE(<what>)` in code and in `docs/ROADMAP.md` → "Live verification queue". The paper Gateway login does not complete from a cloud container (`docs/knowledge/ibkr.md`): sessions there do not attempt it; they build against fixtures and queue `VERIFY-LIVE`.
- Never print, log or commit secrets, account ids, tokens, `.env` files, keys or personal data (a test scans for them). Prompts sent to LLMs carry no account identifiers or balances.
- The kill switch and mode downgrades must work when everything else is failing.

## Engineering rules

- **Nothing hardcoded.** Values live in `config/` (expert defaults in `config/defaults/`, owner overrides in `config/owner.yaml`); jurisdiction and tax rules in `config/jurisdictions/<id>.yaml` plus policies registered in `jurisdiction/`; venues, currencies, schedules, budgets and thresholds are config. Every key has a consumer (test enforced); no magic numbers in decision paths (test enforced).
- **One owner per fact.** Config = values; code = mechanics; `DECISIONS.md` = why; `docs/knowledge/` = observed external behaviour; `MASTER_PLAN.md` = design.
- **Honest degradation.** Missing or immature input → explicit status and zero weight.
  Never fabricate, silently interpolate or substitute an unlabelled proxy. An untested gate is reported as untested, never as passed.
- **Point-in-time.** Every store read is bounded by `as_of`; macro aligns on release date.
- Pydantic v2 only; domain models frozen with `extra="forbid"`.
- `Decimal` at the order boundary; timezone-aware UTC datetimes; local time through `zoneinfo`; sessions through `exchange_calendars`. Never hardcode a trading time.
- asyncio for I/O; numpy vectorisation for compute; no blocking calls in the event loop; no mutable module globals.
- Port from the legacy snapshot at `v0.28.0` (see "Context budget"), never from memory. Keep a legacy module's tests when porting it; adapt, don't delete, unless the plan drops the feature.
- Search before creating. Extend existing code rather than writing parallel versions.
- `mypy --strict` on `src/`. Small commits with conventional prefixes (`feat:`, `fix:`, `refactor:`, `test:`, `docs:`, `chore:`).
- Keep files tidy: documents state the current truth. No version banners or change narratives ("revised", "previously", "the new version") inside docs or code comments — history belongs in git, `CHANGELOG.md` and `DECISIONS.md`.

## Testing rules

- `make check` = `ruff format --check`, `ruff check`, `mypy --strict src`, `lint-imports`, `pytest` with the coverage floor. Green before opening a PR and before merging.
- No network in tests: HTTP mocked with `respx`; fixtures in `tests/fixtures/` with a sidecar note of source and date. Live probes are separate commands, never tests.
- Money paths (sizing, gates, intents, orders, replies, reconciliation, currency conversion, cash flows, tax lots, modes, kill switch) need failure-branch tests, not only the happy path.
- The coverage floor is fixed in `pyproject.toml` (DECISIONS D152).
- Research: code whose output can move capital lives in `src/obliskiq/research/` under every rule above, with tests of data correctness, point in time (perturbing data after `as_of` changes no output), computation and reproducibility. Scripts in `research/explore/` are outside the coverage floor and are never evidence: only a harness run on a merged, locked pre-registration counts (DECISIONS D64).
- Software tests are not evidence of returns. A strategy claim needs a pre-registered test and its outcome under the decision rule (DECISIONS D62).

## Session workflow

1. Read the files above. Dependabot pull requests belong to the maintenance session (SESSION_PROMPTS §F.2, DECISIONS D96), not to a build session. Branch `s<NN>-<short-slug>` (feature sessions: `f-<short-slug>`) from an up-to-date `main`.
2. Put your plan (5–15 bullets) at the top of the PR description. Do not wait for approval unless a stop condition applies.
3. Keep to your prompt's scope; anything else goes to "Follow-ups" in the PR and ROADMAP.
4. In the same PR update `docs/ROADMAP.md` (session log: landed, deferred, live findings, VERIFY-LIVE items), `docs/DECISIONS.md` (real decisions only), `CHANGELOG.md` (a section for the new version) and the version in `pyproject.toml` (minor per build session or feature, patch for fixes). Records are short (DECISIONS D152): a session-log entry at most 15 lines, a decision at most 12 (an owner ruling that redirects the plan may run longer), a changelog section at most 8 bullets; no test inventory and no file-by-file account, which the PR and git hold. Never create or push tags: the release workflow publishes
   the release when the version change reaches `main`.
5. A pre-registration is merged in its own PR (no version change) before any PR that tests it, and its lock file records the file's SHA-256 and that merge commit. Squash merges would otherwise put the hypothesis and its result in one commit.
6. You may correct later prompts in `docs/SESSION_PROMPTS.md` only to fix facts, paths or dependencies your work changed — never to add scope. Log each edit. A planning session the owner asks for may add, rescope or
   retire prompts, with its reasons in DECISIONS (D212); a build session may not.
7. If you cannot finish everything with quality, merge a coherent, tested subset and insert `Session <N>a` after yours in `docs/SESSION_PROMPTS.md` with the remainder.

## End-of-session protocol (mandatory, performed by the agent)

Where `gh` is missing or unauthenticated, the environment's GitHub tools do the same steps.

1. **PR.** Push and open it with `gh pr create` using `.github/pull_request_template.md`.
2. **Self-review and clean.** Wait for CI (`gh pr checks <n> --watch`) and analyse the PR against the prompt (`make prompt S=<N>`) yourself: every changed money-path file in full (`git diff origin/main...HEAD -- <path>`), the rest from `git diff --stat` and the hunks it points you to. Check for: any mistakes or bugs; incomplete, stubbed or lazily implemented modules that do not genuinely work end-to-end; money-path safety, mandate and eligibility violations; hardcoded values; point-in-time leaks; missing failure-branch tests; cleanliness (dead code, debug prints, stray files, TODOs without an issue, commented-out code, version narratives, secrets); and docs consistency. Tick the template checklist yourself.
3. **Fix.** If your self-review found any issue or CI is red → fix, run `make check` locally, commit and push. At most three fix attempts. Record any out-of-scope items under Follow-ups.
4. **Merge.** Only with green CI and all issues resolved: `gh pr merge <n> --squash`; if the proxy refuses, `gh api -X PUT repos/{owner}/{repo}/pulls/<n>/merge -f merge_method=squash`. Never delete branches yourself (GitHub deletes merged heads). Then `git checkout main && git pull` and run `make check` on `main`; if it is red, open a fix PR at once under this same protocol.
5. **Release.** Confirm the release workflow run on `main` succeeded
   (`gh run list --workflow release.yml --limit 1`) and the release exists
   (`gh release view v<version>`). If it failed, fix it in a patch PR under this protocol.

Never merge with failing CI, unresolved blocking findings, or an unchecked money-path box.
After three attempts with blockers left: leave the PR open, label it `needs-owner`, and summarise why.

## Stop conditions (stop, report in the PR, do not improvise)

- The plan or prompt contradicts the code or a recorded decision.
- A step needs live credentials, an account action, a paid service or an irreversible change.
- A test can only pass by weakening a safety rule.
- A broker or vendor behaviour is unknown and guessing would affect a money path.

## Commands

```
make setup     # uv sync (uv-managed Python 3.14), pre-commit hooks
make check     # format, lint, types, import contracts, tests, coverage
make test      # pytest only
uv run obliskiq --help
```

## Layout

`src/obliskiq/` per `docs/MASTER_PLAN.md` §8 · `config/` · `tests/` · `research/` ·
`docs/` · `deploy/`.
