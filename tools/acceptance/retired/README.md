# Retired acceptance scripts

U09 (the D29 gate) ran every browser script on the final M4 tree. Four of them drove the **M2/M3
workbench** (`#workbench`): bind a repo → create a Bot → `task.dispatch` → wait for the run to
produce a file/candidate → read `candidate.*` / `review.*` in the `#task` / `#inbox` /
`#candidate-detail` panels. That workflow is no longer reachable in the M4 shell:

- after a repo is selected, `#main-pane:not([data-view="none"]) #workbench { display: none }`
  (`src/postel_studio/web/assets.py`), so those panels are only visible while nothing is selected;
- the run behind them was the **ACP** agent (`opencode acp`), and A01 replaced it with the native
  runtime — a bare test environment has no model that can create `hello.txt`;
- the user-facing claims these scripts protected are now covered by the M4 surfaces (below).

They were **not silently skipped**: they are moved here, and the replacement that covers the same
product claim is named. A retired script is never restored as a green-shaped lie.

| Retired script | Subject | Why retired (evidence) | Replacement(s) |
|---|---|---|---|
| `s10_dispatch.mjs` | workbench: dispatch a prompt, watch `#task` reach `done` | needs an agent that edits the worktree; A01 removed the ACP path and native `ProviderConfig.available` is false in the harness → `ADAPTER_UNAVAILABLE`; workbench hidden after repo selection | `u06_dispatch.mjs` (M4 dispatch dialog + real task), `u02_chat.mjs` (run stream) |
| `s11_candidate.mjs` | workbench: a successful run produces a candidate card + diff | same run dependency; candidate card lives in the hidden workbench | `u05_submission.mjs` (submission page + real `submission.diff`) |
| `s12_inbox.mjs` | workbench `#inbox` fed by candidates | same run dependency; the M4 inbox is `#view-inbox` fed by `submission.list` | `u06_inbox.mjs` (inbox list/detail/empty/error), `u06_dispatch.mjs` |
| `s13_review.mjs` | workbench `#candidate-detail`: approve/reject | same run dependency; review/decide moved to the submission page | `u05_submission.mjs` (`review.start` / `review.comment` / `review.decide` / `submission.integrate`) |

Kept and re-baselined in place (live subject, drifted assertions):

- `s6_bots.mjs` — M2 Bot panel still exists; global Bot names (D03/D04a) mean the second repo's Bot
  gets a different name (`builder-two`), and the check now proves repo isolation via `botId`.
- `s7_worktree.mjs` — worktree branch is now `bot/<bot>/<ULID>` (V02/D04a), not
  `bot/<bot>/workspace`; the assertion is a shape check on the ULID.
- `s9_agent.mjs` — the Agent channel card is live (`#agent`); A01 replaced `acp-stdio` with the
  native runtime, so the positive case configures a provider and the negative case is "no provider
  configured → `ADAPTER_UNAVAILABLE`" (with the panel's native copy).
- `s18_states.mjs` — U07 made `localStorage["postel.theme"]` the single theme door; the light-theme
  contrast check now sets it instead of relying on `prefers-color-scheme`.