<!-- SPDX-License-Identifier: Apache-2.0 -->
# Bring up the local workspace console

The console shows a plain Markdown knowledge map, Python symbols and the
actual objects read by four running components. The terminal starts an
isolated echo program. A line such as `help` comes back as text. It never
selects a program or runs a shell.

## 1. Prepare an isolated environment

Use Python 3.11 or newer and a trusted, stable local workspace owned by
your account. Keep state out of shared or synchronized folders. Run the
following from the checkout. For an offline installation, place a reviewed
wheel in a local directory and use its filename.

```sh
python -m venv ../console-env
. ../console-env/bin/activate
python -m pip install --no-index ../wheels/patchwork_os-0.2.0-py3-none-any.whl
pwos cmd --help
```

In PowerShell activate with `..\console-env\Scripts\Activate.ps1`. If the
environment is managed by uv, use `uv pip install --no-index` with the wheel.
To build from source offline, supply the build tools in a local wheelhouse
and use `python -m pip wheel --no-index --find-links ../wheels -w ../wheels .`.
The console and the four [class flow examples](../architecture/python-class-flow-engine.md)
require only the Python standard library at runtime.

## 2. Choose the baseline

Start with [the sample](../../config/pwos_cmd.example.json). Paths are
relative to the directory from which you run the command. The sample scans
`knowledge` and `src/patchwork_os` and keeps state under `.patchwork/cmd`.
The directories must be separate, local and free of links. Only approved
source files enter the map. Do not put sensitive names into a shared view.

The baseline uses `localhost`. The server converts that name to the fixed
IPv4 loopback address locally and checks the exact numeric authority in
each Host header. Use the printed URL even when your browser suggests an
alias.

The baseline owns `security_locked_keys`. It fixes loopback, read-only
launch, profiles, roots, state, optional vendor hashes, body and drain
bounds, session and lease lifetimes, graph budgets and scrollback limits.
An input file containing `{"port": 8100}` can select a port. A final
`--set port=0` lets the OS choose one. Overrides apply in that order.
The resolver rejects unknown keys, duplicate fields, malformed paths and
attempts to override locked values. Change policy in a reviewed copy of
the baseline. Keep private copies outside version control.

## 3. Run read-only preflight

```sh
pwos cmd --config-json config/pwos_cmd.example.json doctor
```

Check the interpreter, adapter availability, roots, graph, UI and stamp.
A first run can show `stamp_status` of `absent` and exit 0. Add `--strict`
to require a verified stamp. Exit 1 means an operational check failed.
Exit 2 means the command or configuration was refused. The doctor neither
starts a worker nor creates state.

## 4. Initialize state and verify the deployment

```sh
pwos cmd --config-json config/pwos_cmd.example.json init
pwos cmd --config-json config/pwos_cmd.example.json doctor --strict
```

Initialization takes an exclusive state lock and atomically writes
`.deploy-version.json`. A repeat with the same measurement is idempotent.
The manifest covers installed Python files, including the engine and echo
worker, packaged example configuration and required and enabled UI assets.
For a source checkout with an in-tree Git directory, the stamp also records
the current commit. Install a wheel when the source metadata is external
or unavailable. An installed wheel uses its package manifest independently
of the Git state of your notes.
The listener pins the measurement. The version route checks the bounded
stamp and the on-disk entry module without starting a subprocess. Restart
after changes to other files so the full manifest is measured again.
The stamp detects drift relative to your local baseline. It cannot certify
the origin of a package.

## 5. Verify a disposable session

```sh
pwos cmd --config-json config/pwos_cmd.example.json smoke
```

Require exit 0, `ok` equal to true, all checks true and `orphan_count` 0.
This command makes a temporary wiki, module and state tree, binds port zero,
and uses the built-in renderer assets. It exercises authentication, graph
inspection, launch refusals, lease grant and revocation, literal UTF-8
echo, stream and poll agreement, resize, stamp drift and cleanup. It does
not use a running console. This HTTP check does not render browser pixels.

## 6. Start the listener and try the browser

```sh
pwos cmd --config-json config/pwos_cmd.example.json serve
```

1. Open the exact URL printed by the foreground process. On POSIX read
   `.patchwork/cmd/api.token` privately while the server is running. On
   Windows use the access token displayed on the controlling console.
   Keep the Windows directory restricted to your account. Paste the token
   into **Access token** and choose **Connect**. Keep it out of addresses,
   shell arguments, recordings, browser storage and support reports.
2. Use the layer buttons, zoom, drag and search. Find `FlowContext`,
   select its class and follow a definition. Select a Markdown page to see
   incoming and outgoing links. The inspector returns metadata only. Links
   outside the source manifest are never fetched. Source edits require a
   restart. **Refresh** gets the latest runtime graph.
3. Launch **echo-worker**. Verify the input stays disabled. Select **Take
   control**, type a short line and press Enter. Resize the display and
   check the reported size. The pipe adapter stores a logical size. A
   baseline with `"profiles": ["echo-worker", "pty-echo"]` also offers
   the POSIX PTY adapter, which updates the kernel window size.
4. Open the flow details in the header. Inspect the new `opened` binding
   from `TerminalPaneManager` to both `FlowStatusService` and
   `PwosCmdServer`. Terminal text stays out of this graph and the local
   JSONL trace. History can expire. A reset indicates a scrollback gap.
5. Select **Release control**. Verify read-only mode. Take control again
   to close the pane, then stop the server with Ctrl+C. An orderly stop
   closes the listener, reaps owned children and releases the state lock.
   POSIX also accepts SIGTERM. A forced termination can leave stale files.

The server starts a fresh `class_flow.jsonl` on each launch. It records
component lifecycle events and up to `max_trace_events` runtime events.
`trace_dropped` counts subsequent omitted events and `evicted_runs` counts
older runs removed from the graph. Archive the trace privately before
restarting if you need to keep it.

### HTTP client contract

`GET /`, packaged assets, `/api/health` and `/api/version` are public
only at the exact bound authority. All POSTs require an exact Origin,
a single Content-Length and a JSON object. Send a bearer token once to
`POST /api/session` with an empty object. Retain the HttpOnly, SameSite
Strict cookie and send the returned page value in `X-PWOS-CSRF` on every
protected request, including streaming fetches. Sessions expire. Authenticate
each new tab separately. No token belongs in a query parameter.

| Request | Expected behavior |
| --- | --- |
| GET `/api/graph`, `/api/graph/node?id=...` | Use the opaque ID. Add the revision to detect a stale selection. |
| GET `/api/flow/status`, `/api/panes` | Read scoped component status, lineage and page-relative pane state. |
| POST `/api/launch` | Send only `{"profile":"echo-worker"}`. Retain the returned id and birth. |
| POST `/api/panes/<id>/control` | Send birth and action `grant`. For `revoke` include the live lease. |
| POST `/api/panes/<id>/keys`, `resize`, `close` | Include birth, lease and the last returned next_seq as seq. Add text for keys or integer cols and rows for resize. |
| GET `/api/stream/terminal` | Supply id, birth and optional after cursor. Advance only after applying each event. |
| GET `/api/panes/<id>/output` | Supply birth and after to poll the same sequence. A reset discards local screen state. |

Never retry uncertain input. Inspect the selected pane and grant first.
Protect the local account and browser profile. A lease coordinates pages,
and cannot isolate mutually untrusted processes sharing one account. Keep
this listener on loopback without proxies, tunnels or port forwarding.

## 7. Use a reviewed local XTerm build

The default terminal works without downloaded assets. To use an optional
renderer, stage a reviewed browser build exposing `window.Terminal` in
`web/vendor/xterm.js` and its stylesheet in `web/vendor/xterm.css`. Preserve
the licenses and review the files for network references and compatibility
with the strict script and style policy. Compute local digests.

```sh
python -c "import hashlib,pathlib; print({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in pathlib.Path('web/vendor').glob('xterm.*')})"
```

Set `vendor` in the private baseline to the JSON object mapping precisely
those two filenames to their lowercase SHA-256 digests. Run doctor and
review the changed manifest. Restamp while stopped. Check the renderer
label in the browser. The optional renderer reads XTerm's public screen
buffer and displays plain text in a local preformatted element. This keeps
dynamic styles out of the page. The built-in renderer supports a small
subset of ANSI colors. A missing or changed declared file fails preflight.
Use `"vendor": {}` to return to the built-in renderer. No CDN fallback or
third-party distribution is included.

## 8. Troubleshoot

| Observation | Recovery |
| --- | --- |
| Config refused | Check layer order, exact field names, numeric types and the lock list. |
| Graph unavailable | Check source permissions, links, UTF-8, entry and byte budgets and the space reserved for live runs. |
| Listener unavailable | Stop the current state owner deliberately or select a different port. Never signal a process by port alone. |
| Stamp invalid or changed | Check the installation, source and assets. Stop, review and run `pwos cmd --config-json config/pwos_cmd.example.json init --restamp`. |
| 401 or 403 | Reopen the exact printed URL and connect with the current token. Check cookies and same-origin headers. |
| 409 or 423 | Refresh the selected pane or graph. Release control in the other tab or wait for expiry. Reacquire before sending. |
| 429 | Reduce concurrent panes, pages or streams and wait for capacity. |
| No streamed output | Check the polling route and cursor. Verify that the pane is still open. |
| Windows worker unavailable | Check the interpreter and Job Object support. The portable worker requires no PTY package. |

## 9. Connect a private knowledge vault or domain

Create a separate owner-controlled workspace with a `notes/index.md` hub
and relative links under `notes/raw`, `notes/wiki` and `notes/rules`.
Put your Python modules in a sibling `domain` directory. In a private copy
of the baseline use `"roots": {"wiki":"notes","code":"domain"}`. Run from
that workspace and repeat preflight and initialization. Keep live or
untrusted trees out of the scan by staging a stable reviewed copy first.

The graph parses those modules without importing them. For executable
behavior, create your own installed package using the
[class flow interfaces](../architecture/python-class-flow-engine.md).
Model a producer and a typed consumer and publish a detached snapshot.
Use verified file envelopes across processes. Keep private dependencies,
data, credentials and executable profiles outside the public package.

## 10. Canonical 5-Zone Cockpit Reference Template

The canonical 5-zone spatial layout (`top_hud`, `left_rail`, `center_canvas`,
`right_workbench`, `bottom_quarry`) matching the full desktop console workbench
is shipped as a clean-room, zero-CDN interactive reference and drag-and-drop
template generator:

- Reference HTML: [`examples/pwos_cmd/canonical_5zone_cockpit_reference.html`](../../examples/pwos_cmd/canonical_5zone_cockpit_reference.html)
- Configuration SSoT: [`config/template_generator.example.json`](../../config/template_generator.example.json)
- Runnable FlowComponentBase verifier: [`examples/pwos_cmd/run_5zone_template_reference.py`](../../examples/pwos_cmd/run_5zone_template_reference.py)

```sh
pwos template-gen --config-json config/template_generator.example.json validate-layout
pwos template-gen --config-json config/template_generator.example.json render --out examples/pwos_cmd/canonical_5zone_cockpit_reference.html
python examples/pwos_cmd/run_5zone_template_reference.py
```

## Persistent Loopback Daemon & Stale-Token Waiter Hygiene

- **Non-colliding daemon namespace (`srv-*`)**: When running `pwos cmd serve` on a remote host, launch it inside a detached supervisor or dedicated `tmux` session whose name does not match the agent pane filter prefix (use `srv-*`, never `ck2-*`). Ephemeral SSH child processes die when the SSH channel closes, and colliding session names self-capture the server inside the agent pane list.
- **Post-restart API token rotation**: Restarting the loopback server rotates its private local API token. Immediately stop any pre-restart decision waiter holding the old token and re-arm a fresh waiter against the current token and latest sequence cursor.
- **Long-idle decision waiters**: Configure finite-but-generous timeouts (up to `86400s` or explicit indefinite decision wait where supported) so overnight idle periods do not trigger repetitive timeout wakeup churn.
