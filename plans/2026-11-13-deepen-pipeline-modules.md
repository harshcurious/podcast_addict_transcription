# Deepen the pipeline modules

**Goal:** Implement the five architecture-review candidates one at a time, each landing as a tested, independently deployable change, without disturbing the live service.

**Architecture:** Keep the five top-level scripts and their CLIs as entry points. Add three stdlib-only modules beside them (`intake.py`, `transcript.py`, `durable_queue.py`) and give the Ad classifier and Hindsight retention an injected function at their external dependency. No on-disk format changes: `seen.json`, sidecars, transcript JSON, `.ads.json`, pending and receipt files all keep their current shape and names, so no migration is needed and a rollback is `git revert` + restart.

**Tech Stack:** Python 3.12 in a uv-managed `.venv` (`uv sync`, `uv run`), stdlib only for anything `ingest.py` imports, pytest for tests, GitHub Actions.

## Status

Updated after every step. The table is the authority. Checkboxes below are ticked when done; where the work differs from the wording, the item has an *As built:* note, and an unticked item is not done.

| Task | Status | Commits (branch `deepen-modules`) | Deviations from this plan |
|---|---|---|---|
| 0 Worktree, harness, CI | Done | e1483e8 | Built in this repo's branch, not `~/podcast-transcripts-dev`. Dependencies are managed with uv (`pyproject.toml`, `uv.lock`) instead of `requirements-dev.txt`. |
| 1 Episode intake | Done | 20664b3 | `ingest.py` verification uses `uv run python` instead of `/usr/bin/python3`. |
| 2 Transcript module | Done | 912b1e9 | None found: old renderers are gone (`git grep` clean). |
| 3 Ad classifier seam | Done | 2d1db45 | None found. |
| 4 Durable queue | Done | 5549648 | None found: no `os.replace` left in `postprocess.py` or `hindsight_save.py`. |
| 5 In-process stages | Done, with deviation | 129cb6d | `hindsight_save.py` keeps `load_transcript`; `build_payload` was not split out. `submit` and `retain` exist. `postprocess.py` has no `subprocess`. |
| 6 End-to-end check | Done on the Pi (2026-12-04), rerun on the merged code | — (no code change) | Run from a standalone clone `~/pa-test` (`git bundle` of this branch, sent through herdr; not pushed). `PA_PYTHON` is that clone's uv venv, not the live one. Rerun after merging `146b8ce`: same results. |
| 7 Use an online transcript before transcribing | Not started | — | New step (candidate 6). Mirrors the Mac backfill's order: publisher, third-party, YouTube, then ASR. |
| Deploy | Done for Tasks 1–6 and the post-deploy follow-ups (2026-12-04); the 2026-12-05 fixes (Hindsight follow-up, same-Episode replacement) are not deployed yet | 1f40610, f138f66 | Ahead of Task 7 at the owner's request; Task 7 will be a second deploy. Live venv left as it was (it has `sherpa-onnx`, which `uv sync` would remove); the new code was tested against it first. The live `ingest.py` edit is in `git stash` on the Pi. |
| Follow-up: SQLite | Not started | — | See the section at the end. |

**Post-review fixes (2026-12-02), all made:**

1. Same-name uploads: identical bytes are ignored; different bytes replace the waiting copy; a copy being transcribed is never replaced (the new upload gets a hash-suffixed name).
2. Token redacted from `logs/ingest.log` and the journal.
3. Tooling runs in the uv environment (`uv sync --locked`, `uv run`).
4. Durable queue: receipt-exists check, corrupt JSON quarantined to `.corrupt`, unique fsynced temp files, stale temps removed. Worker and postprocess threads are wake-driven, so no upload is stranded.
5. Unused `WORK` directory removed from `transcribe.py`.
6. `write_outputs` writes both files to temp files, then replaces them.
7. Postprocess also runs every `PA_RETRY_SECONDS` (default 600) while anything is pending.
8. Empty transcripts, and transcripts with every segment removed as an ad, are not sent to Hindsight.
9. Not done, by decision.
10. `backup/` is in `.gitignore`. The backup itself is in a secret gist, not in this repo.

**Other changes:** CI compiles `git ls-files '*.py'`; tests added for every fix above; stale comments updated; `os.environ` reads left as they are; SQLite follow-up added at the end.

## Log

- **2026-12-02:** Verified Tasks 0–5 against the code. 70 tests pass under `uv run --locked pytest`. All four CLIs answer `--help`.
- **2026-12-02:** Committed: dependencies and CI (with this status table); durable queue, postprocess, cleaner and transcribe fixes. Next: Task 6 (end-to-end run with a small audio file), then the deploy. Not started; needs ffmpeg and faster-whisper.
- **2026-12-02:** Committed: intake and ingest (same-name rules, token redaction, wake-driven loops), with tests.
- **2026-12-02:** Committed: ignore rules (`backup/`), `PA_RETRY_SECONDS` in the example config, README changes (uv commands, retry, same-name rule, redaction).
- **2026-12-02:** Each commit tested in a clean worktree: dependencies and CI 55 passed; queue and cleaner 58 passed; intake and ingest 70 passed; README and ignore rules 70 passed.
- **2026-12-02:** Checkboxes ticked to match the verified state: 37 done. Still unticked: worktree (Task 0), notify timeout of 30 s (Task 1), `save()` and `from_clean_path` (Task 2), the `build_payload` split (Task 5), and all of Task 6 and the SQLite follow-up.
- **2026-12-02:** Added Task 7 (use an online transcript before transcribing, mirroring the Mac backfill). Deploy moved to after Task 7; D2 updated. Decisions D5–D6 are provisional until Task 7 starts.
- **2026-12-02:** Task 7: owner decided to ignore robots.txt for third-party sites (D7). Added a README step for the Tasker profile headers.
- **2026-12-02:** Bug found by the trial merge of the backfill branch: the receipt rule from the queue commit dropped new work under a name that had been accepted before (the backfill's `--force` redo, and a re-cleaned revision on the Pi). `DurableQueue.enqueue` now removes the old receipt first. Test added; 71 pass.
- **2026-12-02:** Answer on the backfill merge: not yet safe. One CI conflict (keep ours), 13 uncommitted backfill changes (including the Task 7 lookups) that a merge would leave out, and the backfill tests have only run on macOS. Merged tree passes 139 tests. The merge has not been made.
- **2026-12-02:** Live `ingest.py` smoke test under uv: `/health` returns `"ok": true`, and a logged `?token=` request shows `token=REDACTED`.
- **2026-12-04:** Task 6 done on the Pi through herdr, from a bundle clone of this branch (not pushed): 71 tests pass on aarch64; the clip went through transcription, cleaning and pending retention; duplicate, corrupt and re-POST, redaction and reuse on retry all checked; live service untouched. Found that `origin/deepen-modules` (`146b8ce`) diverged from this branch; merge deferred at the owner's request.
- **2026-12-04:** Merged `origin/deepen-modules` (`146b8ce`) at the owner's request. Four files conflicted (`clean_transcript_ai.py`, `ingest.py`, `intake.py`, `tests/test_ingest_http.py`), resolved as recorded under Task 7, Open before deploy. Added a test that a failing pass does not end `run_forever` (fails without the guard). 73 pass. Task 6 rerun on the merged code follows.
- **2026-12-04:** Task 6 rerun on the Pi on the merged code (73 tests pass on aarch64): clip transcribed in 17.8 s, cleaned with one model call across five passes, retention pending; `index.jsonl` written after queueing; duplicate, corrupt `.failed` with digest released, re-POST `queued`, `token=REDACTED` with no token in any log, no STUCK or ERROR lines. Live `seen.json`, `out/`, `inbox/`, `staged/` and `git status` unchanged.
- **2026-12-04:** Owner asked to push and deploy now, ahead of Task 7. Ported the live checkout's archive-cleanup lock into `Intake.finish` (taken before the intake lock, so uploads are not blocked; two tests, one fails without the lock). 75 pass.
- **2026-12-04:** Pushed `deepen-modules`. Deployed on the Pi: idle check, stop, `git stash` of the live `ingest.py` edit, `merge --ff-only` 0526e12 → 1f40610, start. `/health` ok with an empty queue; the 4 old `.failed` files are now listed under `failed_files` (their digests are still in `seen.json`, so re-uploads answer `duplicate` until removed by hand). Before the deploy, the isolated test passed with the live venv as `PA_PYTHON`. `audio_cleanup.py` dry run on the new code: 10 archived files, all skipped as recent (under 7 days), so its verification path is not yet exercised on new receipts. Rollback: stop, `git reset --hard 0526e12`, `git stash pop`, start (previous HEAD saved in `~/pa-deploy-rollback.txt`).
- **2026-12-04:** Post-deploy follow-ups: the archive cleanup is in the repo and tested against Receipts written by the pipeline code; its lock test no longer calls the removed worker; old `.failed` Episodes are released from `seen.json` at startup. 98 pass.
- **2026-12-04:** Follow-ups tested on the Pi, not deployed: 98 pass in `~/pa-test`; the cleanup tests pass under the system Python 3.13 the timer uses; the new cleanup with `--ignore-age` over the live archive found 3 of 10 Episodes eligible and refused 7. Deploy was declined by the permission check and waits for the owner. It needs the untracked `audio_cleanup.py` and `tests/test_audio_cleanup.py` moved aside first, since the merge now adds them. Also found: the old Episode `e37ab…` failed with "No space left on device" (2026-11-28).
- **2026-12-04:** Owner approved deploy and push. The first attempt waited for two real uploads (the first Episodes through the new code; the Radiolab one was cleaned and accepted by Hindsight), then rolled back by itself: `/health` did not answer within 6 s, because the release of old failures hashed about 500 MB (7.6 s warm) before the server started listening. Live was left on 1f40610, healthy, with the cleanup files restored. Fixed: the release now runs at the start of the transcription thread, with errors logged instead of stopping it, so the server listens at once; the deploy script now polls `/health` for up to 60 s. 100 pass.
- **2026-12-04:** Deployed f138f66 (stop, untracked cleanup files moved to `~/pa-deploy-backup-20261204-230649`, fast-forward, start). Healthy after 1 s. 3 s later: "released 4 failed Episode(s)"; `seen.json` 81 → 77 entries. Real check of the cleanup on the first Episodes through the new code (`--ignore-age`, dry run, real Hindsight): one fully verified and eligible, the other refused for the output collision below.
- **2026-12-05:** Failed Hindsight extractions are now followed up and retried. Run on the Pi from a scratch copy of `~/pa-test` over a copy of the live Receipts (notifications off): 48 completed, 7 failed retried, 1 stalled operation's deferred sub-operation run. 111 pass.
- **2026-12-05:** All 8 retried operations and the one pending since 11-26 completed within 9 minutes, so every retained Episode is now in memory. The live Receipts do not record this yet; the deployed check will find them completed on its first pass. A re-download of an Episode now replaces its Transcript and, once complete, its earlier Hindsight document; the cleanup accepts the earlier audio after that. 126 pass, also on the Pi (aarch64), and the cleanup tests under the timer's Python 3.13.5.

## Constraints found in the codebase

- `~/podcast-transcripts` is the live deployment. `pa-ingest` is active and launches `transcribe.py` / `postprocess.py` from this directory for every Episode. **No task edits files in this directory**; all work happens in the worktree created in Task 0.
- `ingest.py` runs in the uv-managed `.venv`, as the systemd unit does. `intake.py` and anything else it imports must not need third-party packages.
- Importing `ingest`, `postprocess`, `clean_transcript_ai` or `hindsight_save` reads `PA_ROOT` at import, and `ingest` also creates directories. The current smoke test therefore touches whatever `PA_ROOT` resolves to (by default the live tree). Task 0 fixes this before any other test is written.
- Tasker depends on the HTTP status codes and JSON bodies of `/ingest`, `/complete`, `/health`, `/transcripts`. They stay byte-compatible except where a task says otherwise.
- README invariants that tests must protect: raw `.md/.srt/.json` are never rewritten by cleaning; an uncleaned Transcript is never sent to Hindsight; only transcript text reaches the AI classifier.

## Decisions (defaults used by this plan)

| # | Decision | Default in this plan |
|---|---|---|
| D1 | What happens to a failed Episode | Its digest is released from `seen.json`, so re-uploading it from the phone queues it again. The `.failed` file is kept for inspection. No automatic retry. The owner is notified on Telegram through `hermes send` (`PA_NOTIFY_TARGET`, default `telegram`; empty disables). |
| D2 | When changes reach the live service | Twice. First the merged Tasks 1–6 (owner's request on 2026-12-04, ahead of Task 7), then Task 7 on its own. Each only when the live queue is empty and the worker is idle. Before each, the whole pipeline is exercised with a small audio file in an isolated `PA_ROOT` on another port. |
| D3 | Commit shape | Branch `deepen-modules`, one commit per task, no pull requests, nothing pushed until asked. |
| D4 | Scope of candidate 5 | Included. It also closes a gap where a Transcript is never cleaned if the service dies between transcription and queuing. |
| D5 | Online transcripts before ASR on the Pi | On. Order: publisher, then third-party sites (`PA_THIRD_PARTY`), then YouTube only with `PA_YOUTUBE=1`. Local ASR runs only after every source gave a definite "no transcript" (404 or 410). Provisional until Task 7 starts. |
| D6 | Outage handling for online lookups | A transient failure defers the Episode: no `.failed` file and no notification. It is retried every `PA_RETRY_SECONDS`, and after `PA_ONLINE_MAX_ATTEMPTS` (default 3) it is transcribed locally. Provisional until Task 7 starts. |
| D7 | robots.txt for third-party sites | Not checked, on the Pi as on the Mac. Decided by the owner on 2026-12-02. |

Smaller choices made without asking: flat modules rather than a package (keeps systemd and README paths valid); the two retry queues keep their separate directories and file formats and share one implementation; the clean Transcript header names the models that actually classified it.

## Task 0: Worktree, test harness, CI

**Files:**
- Create: `requirements-dev.txt`
- Create: `tests/conftest.py`
- Create: `GLOSSARY.md`
- Modify: `.github/workflows/ci.yml`
- Modify: `README.md` (Development checks section)

**Work:**
- [ ] `git -C ~/podcast-transcripts worktree add -b deepen-modules ~/podcast-transcripts-dev main` *Not done: built in this repo's branch instead of a separate worktree.*
- [x] In the worktree: `python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt`. `requirements-dev.txt` contains `pytest>=8,<9` only (tests never import `faster_whisper` or `numpy`; `transcribe.py` imports them lazily). *As built: dependencies are managed by uv (`pyproject.toml` dev group, `uv.lock`); there is no `requirements-dev.txt`.*
- [x] `tests/conftest.py`: before any project import, set `PA_ROOT` and `PA_OUTDIR` to a session temp directory and clear `PA_TOKEN`; add the repo root to `sys.path` so tests use plain `import intake` instead of the `importlib` loader in `test_smoke.py`.
- [x] `GLOSSARY.md` with the terms this plan uses: Episode, Upload, Sidecar, Transcript (raw), Clean transcript, Ad manifest, Retention, Receipt.
- Done with uv instead (`pyproject.toml`, `uv.lock`); the requirements files were removed. CI runs `uv sync --locked`.
- [x] CI: keep the compile and secret-scan steps; add `pip install -r requirements-dev.txt` and `python -m pytest -q`. Extend the compile list as new modules appear. *As built: CI runs `uv sync --locked` and `uv run --locked pytest -q`.*
- [x] README: replace the `py_compile`-only instructions with the pytest command.

**Verification:**
- Run: `cd ~/podcast-transcripts-dev && .venv/bin/python -m pytest -q`
- Expected: 2 passed, and `git -C ~/podcast-transcripts status --short` shows nothing but `plans/`.

## Task 1: Episode intake (candidate 1)

**Files:**
- Create: `intake.py`
- Modify: `ingest.py`
- Create: `tests/test_intake.py`
- Create: `tests/test_ingest_http.py`
- Modify: `tests/test_smoke.py` (delete `test_safe_name_and_show_path`; its cases move to `test_intake.py`)

**Work:**
- [x] `intake.py` holds `safe_name`, `show_from_name`, `show_from_path`, `AUDIO_EXT` and a class `Intake(root, *, keep_audio, require_completed)` that creates `inbox/`, `staged/`, `archive/` on construction and owns one `threading.Lock`.
- [x] `Intake.accept(payload, *, raw_name, show_hint, phone_path, fields) -> Accepted(status, name, show, sha256, existing)`. Does name sanitising, extension check (raises `UnsupportedAudio`), show inference, `.part` write, SHA-256, dedupe, sidecar write, ledger update. Status is `queued`, `staged_until_completion` or `duplicate`. `fields` is the dict of already-trimmed header values the sidecar records today.
- [x] `Intake.complete(name, *, completed_at, source) -> status`: the logic of `_complete_staged`, returning `queued_after_completion`, `already_queued`, `already_processed` or `not_found`.
- [x] `Intake.next_job() -> Job | None` (`name`, `audio_path`, `meta_path`, `meta`) and `Intake.finish(job, ok)`. Success archives or deletes the audio and removes the sidecar, as `worker()` does now. Failure renames to `.failed`, removes the sidecar, **and removes the digest from the ledger** (D1).
- [ ] `ingest.py` gets `notify_failure(name, rc)`: runs `hermes send --to $PA_NOTIFY_TARGET -q <message>` with a 30 s timeout, never raises, and is passed to the worker as a function so tests supply a recorder. `config.env.example` gains `PA_NOTIFY_TARGET=telegram`. *Not done: the timeout is 90 s, not 30 s (kept from the original code).*
- [x] `ingest.py` resolves `transcribe.py` / `postprocess.py` relative to its own file and the interpreter from `PA_PYTHON` (default `<code dir>/.venv/bin/python`), so the code can run against an isolated `PA_ROOT`.
- [x] `Intake.status() -> {"queue": [...], "staged": [...]}` for `/health`.
- [x] Ledger: same `seen.json` format. Every read-modify-write happens under the lock and is written with temp file + `os.replace`.
- [x] `ingest.py`: remove the import-time `os.makedirs` loop and path constants that `Intake` now owns. `main()` builds one `Intake` from env and passes it to `build_server(intake, token, max_bytes, port)`, which sets it on the handler class. `do_POST` shrinks to: auth, length checks, multipart parsing, one `intake.accept` call, map result to the existing status codes and JSON bodies. `worker()` loops on `intake.next_job()` and calls `intake.finish`. The in-memory counters (`received`, `transcribed`, `failed`, `last`, `busy`) stay in `ingest.py`.
- [x] `tests/test_intake.py` against `tmp_path`: accept then duplicate; unsupported extension; show inferred from path, then from name; staged mode then complete; complete for unknown name; `finish(ok=True)` with and without `keep_audio`; **`finish(ok=False)` then accepting the same bytes returns `queued`**; 20 threads accepting distinct payloads leave 20 ledger entries.
- [x] `tests/test_ingest_http.py`: start `build_server` on port 0 in a thread with a temp `Intake` and a no-op worker; assert `POST /ingest` → 202 `queued`, repeat → 200 `duplicate`, wrong token → 401, `GET /health` lists the queued name.

**Verification:**
- Run: `.venv/bin/python -m pytest -q tests/test_intake.py tests/test_ingest_http.py`
- Expected: all pass. `grep -n "seen.json\|\.failed\|\.part" ingest.py` returns no matches.
- Run: `PA_ROOT=$(mktemp -d) PA_PORT=8799 PA_TOKEN=t uv run python ingest.py &` then `curl -s -H X-PA-Token:t http://127.0.0.1:8799/health`
- Expected: JSON with `"ok": true` from the uv environment, then kill the process.

## Task 2: Transcript module (candidate 2)

**Files:**
- Create: `transcript.py`
- Modify: `transcribe.py`, `clean_transcript_ai.py`, `postprocess.py`, `hindsight_save.py`
- Create: `tests/test_transcript.py`
- Create: `tests/fixtures/raw.expected.md`, `tests/fixtures/clean.expected.md`

**Work:**
- [x] Before touching any renderer, generate the two fixture files by calling the existing `transcribe.build_markdown` and `clean_transcript_ai.build_markdown` on one fixed segment list (long enough to produce three paragraphs, one over an hour). These are the byte-for-byte reference.
- [ ] `transcript.py`: `Transcript(json_path, meta, segments)` with `load(json_path)`, `save()`, and properties `md_path`, `srt_path`, `clean_path`, `ads_path` (same derivation as today: replace the final `.json` suffix). `Transcript.from_clean_path(md_path)` for callers that hold the clean Markdown. *Not done: `save_raw()` is used instead of `save()`, and `from_clean_path` does not exist.*
- [x] `render_markdown(segments, meta, *, heading_suffix="", front_matter_extra=(), show_duration=True, notes=())`, `render_srt(segments)`, `timestamp(seconds)`. One paragraphing rule (over 600 characters or over 75 seconds).
- [x] `transcribe.py`: delete `ts_md`, `build_markdown`, `build_srt`; write artifacts through `Transcript`.
- [x] `clean_transcript_ai.py`: delete `ts` and `build_markdown`; load with `Transcript.load`, write to `clean_path` / `ads_path`.
- [x] `postprocess.py`: replace the two `with_suffix` lines with `Transcript` properties.
- [x] `hindsight_save.py`: replace the `.clean.md` → `.ads.json` string replacement with `Transcript.from_clean_path(md).ads_path`. This also stops a raw `.md` being parsed as its own Ad manifest. *As built: uses `json_path_for` and `is_clean_path` instead of `from_clean_path`; a raw `.md` is still never parsed as an Ad manifest.*
- [x] Tests: both fixtures match byte for byte; `save()` then `load()` round-trips; path properties for a name containing extra dots; `render_srt` for a segment crossing an hour.

**Verification:**
- Run: `.venv/bin/python -m pytest -q`
- Expected: all pass. `grep -n "def build_markdown\|with_suffix(\".clean\|replace(\".clean" *.py` returns no matches.

## Task 3: Ad classifier seam (candidate 3)

**Files:**
- Modify: `clean_transcript_ai.py`, `postprocess.py`
- Create: `tests/test_ad_cleaning.py`
- Modify: `tests/test_smoke.py` (delete `test_ad_cleaner_chunk_and_ranges`; delete the file if empty)

**Work:**
- [x] `CleanerConfig` dataclass (`provider`, `model`, `fallback_models`, `timeout`, `max_core_chars`, `context_seconds`, `retries`, `hermes_path`) with `from_env()`. Module-level env constants are removed.
- [x] `clean(transcript, ask_model, config, *, sleep=time.sleep) -> CleanResult(kept, ad_ids, ranges, chunks, models_used)`. `ask_model(prompt, model) -> str` raises on failure. Chunking, prompt building, JSON extraction, core-ID validation, the retry × fallback loop and chunk merging all sit inside; `make_cores`, `build_prompt`, `parse_json_output`, `contiguous_ranges` become private.
- [x] `hermes_ask(config)` returns the production `ask_model`: temp prompt file, the current Hermes command line, timeout, cleanup.
- [x] `write_outputs(transcript, result, config, *, out=None, manifest=None)`: writes the Clean transcript and the Ad manifest. Manifest keys are unchanged. The `ai_cleaner` front-matter line becomes `provider/` followed by the comma-joined `models_used`.
- [x] `is_reusable(transcript, config) -> bool`: the rule now in `postprocess.py` lines 68–76 moves here; `postprocess.py` calls it and no longer reads `PA_CLEAN_PROVIDER` / `PA_CLEAN_MODEL`.
- [x] `main()` keeps its arguments (`json_transcript`, `--out`, `--manifest`) and its JSON line on stdout.
- [x] Tests with a scripted `ask_model` and `sleep=lambda s: None`: no ads; ads spanning two chunks merge into correct intervals (small `max_core_chars`); first model returns non-core IDs and the fallback answers, `models_used` records the fallback; response with no JSON object; every model fails → `clean` raises and no files exist; raw `.json` bytes unchanged after `write_outputs`; `is_reusable` false when the configured model changes or the source is newer.

**Verification:**
- Run: `.venv/bin/python -m pytest -q tests/test_ad_cleaning.py`
- Expected: all pass.
- Run: `.venv/bin/python clean_transcript_ai.py --help`
- Expected: same three arguments as before.

## Task 4: Durable queue (candidate 4)

**Files:**
- Create: `durable_queue.py`
- Modify: `postprocess.py`, `hindsight_save.py`
- Create: `tests/test_durable_queue.py`

**Work:**
- [x] `DurableQueue(pending_dir, receipts_dir, log)` with `enqueue(filename, envelope) -> Path` (temp file + `os.replace`; same filename overwrites) and `drain(handler) -> int`. `handler(envelope)` returns a receipt dict on success or `None` to leave the job pending; an exception is logged and treated as `None`, and the drain continues with the next file. On success the receipt is written atomically under the same filename and the pending file is removed. Returns the number still pending.
- [x] `postprocess.py`: `queue()` and `flush()` use a `DurableQueue` on `postprocess-pending/` and `postprocess-receipts/`; `process()` becomes the handler. Envelope and receipt contents unchanged. Fix the `flush complete` log line so it reports processed and pending counts correctly.
- [x] `hindsight_save.py`: `queue()` and `flush()` use a `DurableQueue` on `hindsight-pending/` and `hindsight-receipts/`; `submit()` becomes the handler. Filenames (`sha256(document_id)[:24].json`), envelope and receipt contents unchanged.
- [x] Tests: enqueue leaves no `.tmp`; success moves pending → receipt; `None` keeps pending and returns 1; a raising handler keeps its job and later jobs still run; re-enqueue under one filename leaves one job; a pending file written before the queue object existed is drained (restart case).

**Verification:**
- Run: `.venv/bin/python -m pytest -q`
- Expected: all pass. `grep -n "os.replace" postprocess.py hindsight_save.py` returns no matches.

## Task 5: In-process stages (candidate 5)

**Files:**
- Modify: `postprocess.py`, `hindsight_save.py`, `transcribe.py`, `ingest.py`
- Create: `tests/test_postprocess.py`
- Modify: `README.md` (architecture diagram and manual commands, only where behaviour changed)

**Work:**
- [ ] `hindsight_save.py`: split `load_transcript` into `build_payload(transcript, clean_text) -> (payload, document_id, operation_id, content_sha)` (pure) and `submit(envelope, post=http_post)`, where `http_post(url, body, timeout) -> (status, text)` is the only place `urllib` is used. Add `retain(transcript, post=http_post) -> bool` that enqueues and drains. CLI unchanged. *Not done: `load_transcript` was kept and `build_payload` was not split out. `submit` and `retain` exist.*
- [x] `postprocess.py`: `process()` calls `is_reusable`, `clean(..., hermes_ask(config), config)`, `write_outputs` and `retain` directly; `run_logged` and both subprocess calls are deleted. `process(envelope, *, ask_model=None, post=None)` accepts the two functions so tests can supply them.
- [x] `transcribe.py`: new flag `--enqueue-postprocess`. When set, after the three artifacts are written it calls `postprocess.queue(base + ".json")`. It no longer writes `transcript_json` back into the sidecar.
- [x] `ingest.py`: the worker passes `--enqueue-postprocess`, drops the sidecar re-read, and after each successful transcription starts `run_postprocess()` in flush mode. `run_postprocess` loses its argument. *As built: the worker wakes the postprocess thread through an event instead of calling `run_postprocess()` directly.*
- [x] Tests for `postprocess.process` with scripted `ask_model` and `post`: happy path writes one postprocess receipt and one Hindsight receipt; **cleaner raises → `post` is never called and the job stays pending**; Hindsight returns 500 → job stays pending, clean files exist, a second drain reuses them without calling `ask_model`; missing transcript file keeps the job pending.

**Verification:**
- Run: `.venv/bin/python -m pytest -q`
- Expected: all pass. `grep -n "subprocess" postprocess.py` returns no matches.
- Run: `.venv/bin/python postprocess.py --help && .venv/bin/python hindsight_save.py --help && .venv/bin/python transcribe.py --help`
- Expected: all previous arguments present, plus `--enqueue-postprocess` on `transcribe.py`.

## Task 6: End-to-end check with a small audio file

**Work:**
- [x] Cut a 30-second clip from an archived Episode with ffmpeg into the scratchpad. *As built: `/tmp/pa-e2e/clip.mp3` on the Pi, 300 s into an archived science Episode, plus a 60 kB random `corrupt.mp3`.*
- [x] Start the worktree's `ingest.py` with `PA_ROOT=<temp dir>`, `PA_PORT=8799`, `PA_PYTHON=~/podcast-transcripts/.venv/bin/python`, `PA_NOTIFY_TARGET=` (empty) and `PA_HINDSIGHT_URL=http://127.0.0.1:9` so nothing reaches the real Hindsight bank. *As built: started from `~/pa-test` in herdr terminal `hermes_pi/pa-e2e`; the live `config.env` was sourced for model and cleaner settings, then `PA_ROOT`, `PA_OUTDIR`, `PA_PORT`, `PA_TOKEN`, `PA_PYTHON`, `PA_NOTIFY_TARGET`, `PA_HINDSIGHT_URL` and `PA_RETRY_SECONDS=30` were overridden. On the Pi, `uv sync --locked` worked and 71 tests pass.*
- [x] POST the clip; wait for the raw Transcript, the Clean transcript and the Ad manifest; confirm the retention job is left pending (Hindsight unreachable) and a second POST returns `duplicate`. *Result: `base.en` transcribed it in 18 s (1.6× real time, under live load). Clean transcript and Ad manifest written by `opencode-go/deepseek-v4.1-flash-free` (0 ads). Retention pending with connection refused; the postprocess job stayed pending and was retried every 30 s, and the model was called once across three passes (clean files reused). Second POST: `duplicate`.*
- [x] POST a corrupt `.mp3`; confirm `.failed`, the digest released, and a re-POST returns `queued`. *Result: `e2e_bad.mp3.failed`, digest gone from `seen.json`, re-POST `queued`. Also checked: `GET /health?token=…` is logged as `token=REDACTED`, and the token appears in no log file.*

**Verification:**
- Expected: the artifacts above exist under the temp root and nothing under `~/podcast-transcripts` changed except through the live service itself.
- Result: as expected. Live `seen.json` checksum, `out/` count (32) and `git status` were the same before and after.

## Task 7: Use an online transcript before transcribing (candidate 6)

**Why:** the Mac backfill never transcribes an Episode while a transcript may be online: publisher, then third-party site, then YouTube captions, then local speech recognition (`backfill/backfill.py`, `obtain()`). The Pi transcribes every Upload, including ones with a published transcript. This task gives the Pi the same order, so it skips transcription when a transcript exists.

**Prerequisite:** the publisher lookup needs the feed and episode URLs, which Tasker sends as `X-PA-Feed-URL` and `X-PA-Episode-URL`. The README documents these headers, but the example Tasker configuration does not send them yet. Third-party and YouTube lookups match on show and title, so they still work without the URLs.

**Files:**
- Create: `online_transcripts.py` (standard library only), holding the publisher and third-party lookups ported from `backfill/publisher_transcripts.py` and `backfill/third_party_transcripts.py`. YouTube is `backfill/youtube_captions.py` run through `yt-dlp`, and is optional.
- Modify: `transcribe.py` (`--online-first`), `intake.py` (`defer`), `ingest.py` (retry rule), `config.env.example`, `README.md`.
- Create: `tests/test_online_transcripts.py`.

**Work:**
- [ ] Move the lookup code into `online_transcripts.py`, keeping its outcome categories: a definite "no transcript" (404 or 410) moves on to the next source; a transient failure (timeout, DNS, connection error, 429, 5xx, yt-dlp asking for sign-in) is `LookupIncomplete`.
- [ ] `transcribe.py --online-first`: try the publisher (sidecar `feed_url` and `episode_url`), then third-party sites (`PA_THIRD_PARTY`), then YouTube if `PA_YOUTUBE=1`. When a transcript is found, write it through `Transcript` with `transcript_source` set to the source, skip decoding and ASR, and queue postprocess as usual. Cleaning and retention still apply.
- [ ] When every source returned a definite "no transcript", run ASR as before.
- [ ] When a source returned `LookupIncomplete`, exit with code 4. `ingest.py` then calls `Intake.defer(job)`: the audio stays in `inbox/`, the Sidecar's `online_attempts` counter goes up, and the worker is woken again every `PA_RETRY_SECONDS` while any Episode is deferred. Deferral is not a failure: no `.failed` file and no notification.
- [ ] After `PA_ONLINE_MAX_ATTEMPTS` deferrals, the Episode is transcribed locally, so an outage cannot hold it back for ever.
- [ ] `config.env.example`: `PA_ONLINE_TRANSCRIPTS=1`, `PA_THIRD_PARTY=whipscribe,trackpodcasts`, `PA_YOUTUBE=0`, `PA_ONLINE_MAX_ATTEMPTS=3`.
- [ ] README: state the rule that an Episode is never transcribed while a transcript may be online, and list the sources in order.
- [ ] README: add an "Updating the Tasker profile" section with the exact steps to add the `X-PA-Feed-URL` and `X-PA-Episode-URL` headers to the Net → HTTP Request action. Find which Tasker variables hold the feed and episode URLs in the Podcast Addict broadcast (check the extras with Tasker's Monitor or Test) and write those names in; do not guess them. If a URL is not available, say so in the section; the lookup then falls back to show and title.
- [ ] Third-party lookups do not check robots.txt (decided by the owner, see D7).
- [ ] Tests with fake fetchers, all offline: a publisher transcript is found and ASR is never called; 404 at every source runs ASR; a transport error exits 4 and does not run ASR; the last allowed attempt runs ASR; `transcript_source` is recorded; the sidecar URLs reach the publisher lookup.

**Open before deploy:**
- Merge of the backfill branch `worktree-backfill-listened-episodes`. Not merged yet. Checked on 2026-12-02 in a throwaway worktree:
  - One conflict, `.github/workflows/ci.yml`. Keep our version: it compiles `git ls-files '*.py'`, so it already covers `backfill/`. Everything else merges cleanly.
  - With the receipt fix (commit 523e62e), the merged tree passes 139 tests (71 root, 68 backfill). Before that fix, the backfill's `--force` test failed.
  - 13 changes in the backfill worktree are not committed, including `third_party_transcripts.py`, `youtube_captions.py` and their tests. A merge would leave them out, and Task 7 needs them. The owner decides whether to commit them first.
  - The backfill tests have only run on macOS. CI runs on Ubuntu, so check them there after the merge.
- Confirm that Tasker sends the feed and episode URLs.
- [x] Merge `origin/deepen-modules` (`146b8ce`, "Address review findings before deploy"). *Done 2026-12-04. Kept from it: the worker stops and notifies when an outcome cannot be recorded (now in `drain_jobs`), `finish` moves the audio before removing the Sidecar and hashes the audio when the digest is missing, `transcribe.py` imports `postprocess` before decoding and queues before writing the index row, and the stop-merge-start deploy steps. Superseded by this branch: its single-file `_write_atomic` (this branch replaces both files only after both are written) and its `worker_lock` / `postprocess_again` race fixes (the wake-driven loops cover both; see `test_ingest_loops.py`). Added while resolving: `run_forever` logs an exception from a pass and keeps waiting, so neither thread can die silently. 73 tests pass.*
- [x] The live checkout had an uncommitted edit to `ingest.py`: an `fcntl` lock on `logs/audio-cleanup.lock` around the archive move in `worker()`, shared with the untracked `audio_cleanup.py` (weekly `podcast-audio-cleanup.timer`, deletes archived audio once Hindsight retention is verified). *Done 2026-12-04: `Intake.finish` takes that lock before its own lock, and only when archiving, so uploads are not held up while the cleanup runs. Tests: archiving waits and uploads do not; a failure does not wait. At deploy the live edit is stashed, not dropped. `audio_cleanup.py` and its test stay untracked; that test's `test_ingest_archive_write_waits_for_cleanup_lock` calls the removed `ingest.worker` and is superseded by the two tests in `tests/test_intake.py`. Checked that the new postprocess and Hindsight receipts carry every field the cleanup verifies, and that the Hindsight prefix is unchanged.*

**Verification:**
- Run: `uv run --locked pytest -q`. Expected: all pass, no network.
- Run: `uv run python transcribe.py --help`. Expected: `--online-first` listed.

## Deploying (once, after Task 7, when the live queue is empty)

Not run until `/health` on the live service shows `"busy": false` and an empty queue.

Stop the service **before** merging. The old `ingest.py` and the new `transcribe.py` do not work together: an Episode transcribed in the window between merge and restart would never be cleaned or retained. The same applies in reverse to a rollback.

```bash
systemctl --user stop pa-ingest
git -C ~/podcast-transcripts merge --ff-only deepen-modules
systemctl --user start pa-ingest
TOKEN="$(grep -oP 'PA_TOKEN=\K.*' ~/podcast-transcripts/config.env)"
curl -s -H "X-PA-Token:$TOKEN" http://127.0.0.1:8787/health
```

Expected: `"ok": true` and `logs/ingest.log` shows the startup line. Rollback: stop, `git -C ~/podcast-transcripts reset --hard <previous main>`, start; no data format changed, so nothing else needs undoing.

Notes for the deploy:
- Episodes that failed under the old code (`inbox/*.failed`) keep their digest in `seen.json` and still answer `duplicate`. Remove their entries by hand if they should be retried. `/health` lists them under `failed_files`, no longer under `queue`.
- `hindsight_save.py X.clean.md` without `--json` now finds `X.json` and so uses the audio digest as the document id; before, it found no metadata and used a content hash.
- With `PA_REQUIRE_COMPLETED=1`, a re-uploaded Episode is staged again and waits for `/complete`; the failure message does not mention that.

## Out of scope

- Streaming uploads to disk instead of reading up to `PA_MAX_MB` into memory.
- Removing the `?token=` query-parameter auth path.
- Linting with ruff in CI.

## Post-deploy follow-ups (2026-12-04)

Found after the deploy of Tasks 1–6; the owner asked for all three to be fixed.

- [x] **The archive cleanup was never checked against Receipts written by the new code.** `audio_cleanup.py` (weekly timer, deletes archived audio after verifying the Episode in Hindsight) lived untracked on the Pi, with its own copies of the root, bank, Hindsight URL, document prefix and Receipt naming. *Done: it is now in the repo and takes all five from `hindsight_save` (`PROVENANCE` is now a constant there); defaults are unchanged, and the live `config.env` has the same URL and bank. A test cleans, retains and archives one Episode with the real pipeline code (model and Hindsight faked), then runs the cleanup with `--delete` over it and expects the audio deleted; renaming one Receipt field makes it fail. A skipped Episode (no speech or all ads) now keeps its audio with the reason "not retained". New `--ignore-age` (dry run only) checks Episodes under a week old, so a real Episode can be verified right after it is retained. Unit examples added under `systemd/`; README section "Archived audio cleanup".*
- [x] **The cleanup's own test called the removed `ingest.worker`.** *Done: `tests/test_audio_cleanup.py` is in the repo. The worker test is replaced by one that runs the cleanup and `Intake.finish` together and checks that archiving waits for the cleanup's lock. Also: it no longer needs `TMPDIR` set (CI does not set it).*
- [x] **Episodes that failed under the old code still answered `duplicate`.** The old code kept a failed Episode's digest in `seen.json`; 4 such `.failed` files are in the live `inbox/`. *Done: at startup `ingest.py` calls `Intake.release_old_failures()`, which applies the rule `finish` now uses: the digest of each `.failed` file is released, unless an identical copy of the Episode is queued, staged or archived (the entry then belongs to that copy). Only files whose name is still in the Ledger are hashed, so later starts cost nothing. Tests: released and re-upload `queued`; kept when an archived copy exists; a failure the Ledger no longer holds changes nothing. Chosen over editing `seen.json` by hand so the rule lives in the code and the deploy restart applies it.*

- [x] **Hindsight fact extraction failed for 6 retained Episodes.** Found by the cleanup dry run: their retain requests were accepted (Receipt written), but the asynchronous operation ended `failed` ("Fact extraction failed: 1/1 chunks failed"), so they are not in memory. The pipeline treats acceptance as done and never looks at the operation again. The cleanup keeps their audio. Separately, 1 archived Episode has a transcript with no `audio_sha256` (written by older code) and will never be verified. *Done: the live bank had 8 failed operations (6 with the extraction model "hy4-flash-free isn't included in OpenCode Go", 2026-11-30 to 12-01; 2 rate limits, 11-22/23), none retried by Hindsight, and 1 `pending` since 11-26 whose sub-operation Hindsight had deferred to 12-15. `hindsight_save.check_operations()` runs after every postprocess pass: it follows each Receipt until Hindsight reports `completed` and records the state on the Receipt; a failed operation is retried with `POST operations/<id>/retry` (same id, so the cleanup's check still matches) after 10 min, 1 h, 6 h, then daily; an operation pending a day has its deferred sub-operations retried; the owner is told once (new `notify.py`, shared with `ingest.py`) after three failed retries, a day pending, or an operation Hindsight does not know. The retry endpoint was tried by hand on one failed operation first: it completed in about 90 s with 70 memory units. The `audio_sha256` gap is left: that Episode's audio stays.*

- [x] **Two downloads of the same Episode write to the same transcript path.** Podcast Addict downloaded Radiolab Episode 51408 twice, 6 minutes apart, with different bytes (52.0 and 53.2 MB, probably different inserted ads). Both are named `<date>-<title slug>`, so the second transcript replaced the first. Hindsight now holds two documents for one Episode (`podcast:8360b8…` and `podcast:d90e3b…`). The first audio never passes the cleanup ("transcript audio hash mismatch") and is kept for ever. The old code named outputs the same way. *Done, as a replacement (a separate output per audio file would keep both documents in memory): `transcript.episode_base` gives a new download the base of the Transcript in the show's folder with the same Podcast Addict episode id (the `_<digits>` before the extension), on any day; a taken name with no conflicting id is the same Episode too; a different Episode with the same title and day gets `-<hash[:8]>`, so nothing is overwritten. The new Transcript lists earlier audio in `meta.replaces_audio_sha256`; it travels to the Hindsight Receipt as `replaces_documents`, and `check_operations` deletes those documents once the new operation is `completed` (404 counts as done, other answers are retried). The cleanup deletes an earlier download's audio only when it is listed there, the replacement passes every check and the earlier document returns 404. Tried on the Pi: two clips named `*_99999.mp3` gave one set of files with the first listed as replaced. The existing Radiolab pair predates this and needs a one-off fix at deploy: add `replaces_audio_sha256` to its transcript and delete `podcast:8360b8…`.*

## Follow-up: keep Episode state in SQLite

**Status:** not started. Deliberately after the deploy: it changes the on-disk format that this plan kept fixed.

**Goal:** replace the three places Episode state lives today (`seen.json`, the `.json` Sidecars, and the `inbox/`, `staged/`, `archive/` directories with `.failed` renames) with one `state.sqlite` file, one row per Episode, and make every state change a single transaction.

**Work:**
- [ ] Schema: `episodes(sha256 PRIMARY KEY, name, show, status, received_at, completed_at, failed_at, meta JSON)` with `status` in `staged | queued | running | failed | archived`. Enable WAL and `busy_timeout`.
- [ ] One-time import on first start: read `seen.json`, the Sidecars and the directory contents; keep the old files in place for one release so `git revert` still works.
- [ ] Re-implement `Intake` on the table with the same public methods and the same return values, so `ingest.py` and the HTTP status codes do not change.
- [ ] Tests: the existing `test_intake.py` and `test_ingest_http.py` pass unchanged; add an import test built from a copy of a live `seen.json` and directory tree.
- [ ] Deploy with the usual rule: only when the live queue is empty and the worker is idle.

**Why:** one transaction per state change removes the window between moving audio and writing the ledger, and makes "what is queued?" a query instead of a directory scan.
