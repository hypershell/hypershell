# 03 — Destination by configuration: launched clients and relay site clients

Read on `feature/task-output-storage` (2026-11-27). Paths are under `src/hypershell/` unless they
start with `tests/`, `docs/` or `spec/`.

## Findings

1. **`--capture`/`--monitor` emission.** `client_launch()` (`cluster/launch.py:169-256`) builds
   the options once through `client_options()` (`:232-237`), which appends a bare `--capture`
   (`:526-527`) and `--monitor` (`:528-529`). All three modes share it: launcher/`--mpi`
   (`:246-256`, argv `launcher… remote_exe client options`), `--ssh` (`:238-245`, the options go
   inside the `sh -c` script, `ssh_remote_script()` `:449-470`), and autoscale (`AutoScalingCluster`
   calls `client_launch(... capture=capture, monitor=monitor ...)` at `cluster/remote.py:1032`;
   `RemoteCluster` at `cluster/remote.py:315-322`; `SSHCluster` at `cluster/ssh.py:309-318`).
   **`--capture` and `--monitor` are both within the option floor:** `tests/test_cluster_launch.py:970`
   pins `CONTRACT_TAG = '2.9.0a4'`; `CONTRACT_CLIENT_OPTIONS` (`:981-992`) lists
   `'--capture': False, '--monitor': False` (flag, no value) at `:989`.
   `test_launch_contract_uses_only_known_client_options` (`:1009-1027`) checks every emitted word in
   launcher, launcher-zone and ssh modes; `test_launch_contract_matches_tagged_client` (`:1043-1051`)
   checks the frozen set against `git show 2.9.0a4:src/hypershell/client.py`. No option for a
   destination may be added.

2. **Launched-client environment.**
   - Launcher modes: `ClientLaunch.start()` (`cluster/launch.py:121-151`) gives the process
     `{**os.environ, **load_task_env()}` minus every key variable (`:133-134`), then `launch.env`
     (`:135-136`). `launch.env` is `{AUTH_ENV: auth}` (`:246`), plus `HYPERSHELL_ZONE` when
     `expose_zone` (`:247-250`), plus `OMPI_MCA_mca_base_env_list` naming only `AUTH_ENV` for Open MPI
     launchers, or an extra `-x HYPERSHELL_SERVER_AUTH` beside a user `-x` (`:251-255`,
     `ompi_env_list()` `:549-555`). So any `HYPERSHELL_TASK_OUTPUT` already in `hs cluster`'s own
     environment is inherited by the launcher; `srun` passes it on by default (Slurm's
     `--export=ALL`, not checked here), but **Open MPI remote ranks get only the forwarded names**, so
     it would not reach them unless added to the forward list.
   - `--ssh`: `inherit_env=True`, `env={}` (`:245`); the remote side sees only the `NAME=value`
     words of `ssh_env_exports()` (`:386-408`), and `SSHCluster` fills those only under `--env`, from
     every `HYPERSHELL_*` variable (`cluster/ssh.py:301`, `Namespace.from_env('HYPERSHELL')`). Without
     `--env` an env-only destination never reaches ssh clients.
   - `hs cluster` putting `HYPERSHELL_TASK_OUTPUT` into `launch.env` would reach: srun/plain
     launchers (yes), Open MPI remote ranks (only if also named in the forward list / `-x`), ssh (no:
     `env` is ignored there; it must be an export word).
   - **Precedent.** `HYPERSHELL_SERVER_AUTH` is a *config-key* variable (`server.auth`) the launch
     sets and forwards through Open MPI (`core/config.py:645`, `cluster/launch.py:246,251-255`): the
     closest precedent. `HYPERSHELL_ZONE` is a *process* variable, not a key
     (`core/config_schema.py:152` `PROCESS_VARIABLES`), set for the launcher only and deliberately
     never forwarded to Open MPI (`cluster/launch.py:215-221`; invariants §11;
     `tests/test_cluster_launch.py:1297-1305`).
   - Otherwise clients see config the usual way: system/user files on a shared filesystem,
     `HYPERSHELL_CONFIG_FILE` (`core/config.py:792-794`), and `HYPERSHELL_SITE` (a process variable)
     when inherited/exported. `load_task_env()` (`core/config.py:944-957`, the `[export]` table) is
     also merged into launched clients' environment (`cluster/launch.py:133`).
   - Tests that pin `launch.env` exactly: `tests/test_cluster_launch.py:1211,1245,1279` and
     `tests/test_relay_launch.py:365` (`{AUTH_ENV: …, ZONE_ENV: …}`); `:1228` pins the forward list to
     `AUTH_ENV` alone. These hold only while no destination is configured in the test environment.

3. **Relay site clients.**
   - Launch: `site_cluster()` builds an `AutoScalingCluster` with no `capture`/`monitor`
     (`relay/site.py:138-148`; its default is `capture=False`, `cluster/remote.py:978`), then
     replaces `cluster.launch` with `zone_launch()` (`relay/site.py:151-154`). `zone_launch()`
     (`:164-190`) calls `client_launch(...)` at `:185-190` passing neither `capture` nor `monitor`,
     so both default False (`cluster/launch.py:184-185`). Further zones: `RelayThread.__init__`
     builds each fleet with `zone_launch(...)` (`relay/__init__.py:588-596`), likewise without
     capture. **That is why site clients never capture.** `hs relay` has no `--capture` (usage,
     `relay/__init__.py:1040-1043`; no `capture` anywhere in `relay/`).
   - Fence: `fence_site()` (`relay/site.py:533-554`), called once in
     `RelayThread.run_with_exceptions` (`relay/__init__.py:629-630`), checks invocations and
     `[export]`, then `scrub_environment()` (`relay/site.py:487-511`) deletes from the relay's own
     `os.environ` every name where `is_fenced()` (`:425-427`: prefix `HYPERSHELL_RELAY_` or
     `is_relay_variable()`, `core/config.py:663-669`, a name the matcher maps under `relay`) or whose
     name/value contains the upstream key. `HYPERSHELL_CONFIG_FILE` is pointed at a copy without the
     `[relay]` table and key-bearing values (`site_config_copy()` `:453-484`).
   - **A `HYPERSHELL_TASK_*` variable survives the fence** (maps to `task.*`, not `relay.*`, and
     holds no key), and a `[task]` table survives `site_config_copy()` (only `relay` is dropped,
     `:468`). Site clients inherit the scrubbed `os.environ` through `ClientLaunch.start()`. So the
     relay's config/env layer **already reaches site clients** for any non-relay key; only the
     capture switch is missing. Corollary: the destination key must **not** live under `[relay]`
     (e.g. `relay.output` would be fenced and never reach a site client).
   - The relay reads its own config like any process; only `[database]` is swapped at import when
     `RELAY_PROCESS` (`core/config.py:772`, swap at `:840-841`).

4. **Relay GOAL non-goal.** `spec/relay/GOAL.md:203-205`: "Cross-site captured-output retrieval.
   `outpath`/`errpath`/`csvpath` name files on site filesystems; the SFTP retrieval behind `hs info`
   is not extended across sites (`issues/turso.md` R13–R15 soften this later)." This cycle's R7
   lifts that via `s3://`.

5. **Declaring `task.output` (and a retention key).**
   - `KEYS` (`core/config_schema.py:75-123`): add `'task.output': T` beside the `[task]` row (`:96`).
     `TABLES` needs nothing (`task` is already `CLOSED`, `:132`). Note an undeclared
     `HYPERSHELL_TASK_OUTPUT` today already matches `('task','output')` as `UNTYPED`
     (`match_name` `:287-323`), so a 2.9 client handed the variable holds it unread (confirmed for
     the current matcher; not checked against every 2.9 alpha).
   - Default: `core/config.py:130-136` `[task]` table; with no default (`PARAM_UNSET`/`<none>`) the
     key must also go in `EMPTY_UNSET` (`core/config_schema.py:161-170`), enforced by
     `tests/test_config_schema.py:384-397` (`test_empty_unset_keys`: every optional text key with no
     default, in code and reference, is in `EMPTY_UNSET`). `test_defaults_declared` (`:70-78`) checks
     any default reads back through its kind.
   - Reference entry: `docs/_include/config_param_ref.rst`, `[task]` section at `:733`, as
     ``` ``.output`` ``` with a `versionadded:: 2.10.0`; `test_reference_entries_declared`
     (`tests/test_config_schema.py:81-89`) requires reference keys == `KEYS` − `PROSE_KEYS` −
     `SCALAR_TABLES`. Invariants §10 require the `KEYS` entry and the reference entry in one commit.
   - Kinds: `T` text, `I` int, `N` number, `D` duration, `S` size (`config_schema.py:72-73`).
     The model to copy, `logging.file.keep`, is `I` (`:80`) with `SETTINGS` range `COUNT_OR_ZERO`
     (`:814-816`, range `:749-751`, 0 = none). A count retention key would be `I` + `COUNT_OR_ZERO`;
     an age key `D` + `DURATION` (`:771-773`; cf. `relay.retention` `D`/`DURATION`). Every numeric key
     needs its `SETTINGS` entry (`tests/test_bounded_table.py`, invariants §10). A duration key that
     no option reads must also be added to `DURATION_KEYS` with forms text in its entry
     (`tests/test_config_schema.py:409-425`).

6. **Completion.** No `share/` change: `hs config get --list-available` prints `ACTIVE_CONFIG_VARS`
   (`config.py:151`, the `hs config` module, not `core/config.py`), built from `KEYS` (`core/config.py:853`), and both completions call it
   (`share/bash_completion.d/hs:155,170,228`; `share/zsh/site-functions/_hs:49`). The man page
   (`share/man/man1/hs.1:3464`, `[task]`) is built from `docs/manual.rst:259` (includes the
   reference) and is regenerated as a release asset, not per commit.

## Recommendation

- **Key:** `task.output` (`Kind.TEXT`, default unset, in `EMPTY_UNSET`, reference entry under
  `[task]`). `--capture`/`--monitor` remain the switch for `hs cluster`/`hs client`; R2's default
  holds (capture off writes nothing; capture on with no destination is `file://<lib>/task/`).
- **Launched clients (R2):** a destination in a shared config file needs no launch change. To make
  the env form (`HYPERSHELL_TASK_OUTPUT`) reach every mode, and to guarantee clients use the value
  `hs cluster` validated, follow the `AUTH_ENV` precedent: give `client_launch()` an
  `output: Optional[str] = None`; when set, put `HYPERSHELL_TASK_OUTPUT` in `env` for launcher modes,
  add it to the Open MPI forward list in `ompi_env_list()`/the `-x` branch, and for `--ssh` append
  one `HYPERSHELL_TASK_OUTPUT=…` word via `ssh_env_exports()` whatever `--env` says. Thread it from
  `RemoteCluster`, `AutoScalingCluster`, `SSHCluster` (the `ClusterApp` caller reads
  `config.task.output`; constructors never read config, per invariants §11). No new client option.
- **Relay (R7):** the destination already crosses the fence; only capture is missing. Add
  `capture: bool = False` to `zone_launch()` (pass to `client_launch` at `relay/site.py:185`) and to
  `site_cluster()` (pass into `zone_launch` at `:151`), and to `RelayThread.__init__` (pass to
  `site_cluster` at `relay/__init__.py:581` and each `zone_launch` at `:588`). `RelayApp` sets it
  true when the relay's resolved `task.output` is set (and passes `output=` too, if the
  `client_launch` change above is taken). `--capture` is in the floor; no `hs relay` option needed.
  Add a fence test that `HYPERSHELL_TASK_OUTPUT` survives `scrub_environment()` and a `[task]`
  table survives `site_config_copy()`.
- **Decision for the maintainer:** whether "destination configured" should imply capture at a
  relay (recommended: yes, since a relay has no `--capture`), versus a boolean key or
  `hs relay --capture` (legal, the relay is not a launched client, but adds CLI surface).

## Risks

- Tests pinning `launch.env`/the forward list (`tests/test_cluster_launch.py:1211,1228,1245,1279`;
  `tests/test_relay_launch.py:365`) break if a developer's or CI environment sets
  `HYPERSHELL_TASK_OUTPUT`; tests should `delenv` it.
- Env layer outranks files: a handed-over `HYPERSHELL_TASK_OUTPUT` overrides a client's own file
  setting. Intended, but a doc point.
- Under `--ssh` the export word sits on the local ssh argv (visible in `ps`); fine for a URL, not for
  a URL carrying credentials. S3 credentials (`AWS_*`) are not `HYPERSHELL_*`: they reach launcher
  clients and site clients by inheritance, but **not** ssh clients or Open MPI remote ranks unless
  the remote host has them (`~/.aws`, instance role); doc requirement, not solved by this key.
- Tasks inherit the client's environment, so `HYPERSHELL_TASK_OUTPUT` appears in task environments; a
  task that runs `hs` itself would pick it up (same as other `HYPERSHELL_*` today).
- A 2.9 client launched with the variable ignores it and writes flat paths (not confirmed for every
  2.9 alpha's matcher; the current matcher holds it as an unread `UNTYPED` key).
- Putting any part of this under `[relay]` would be silently fenced (`is_fenced()`).
- `spec/relay/GOAL.md:203-205` lists cross-site retrieval as a relay non-goal; R7 changes that, and
  the relay docs' description of site capture must change with it (R9).
