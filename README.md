# mcp-cinnamon

Save named X11 window layouts, preview what would move, and restore them in Cinnamon.
A local stdio MCP server and the `mcp-cinnamon` CLI use the same planner. Login
restore is opt-in. Apps manage their own tabs, documents and unsaved work.

## Requirements

Use a Cinnamon X11 session as your regular desktop user with Python 3.12 or newer.
The server uses python-xlib, Cinnamon's session D-Bus API, and the programs
`wmctrl`, `xrandr`, `gdbus` and `notify-send`. Their Mint package names are
`wmctrl`, `x11-xserver-utils`, `libglib2.0-bin` and `libnotify-bin`.

The server needs the session's `DISPLAY`, `XAUTHORITY` when applicable, and
`DBUS_SESSION_BUS_ADDRESS`. Avoid running it through sudo, on Wayland or on
a shared proxy. Any client allowed to call its write tools can rearrange your
desktop and launch the supported applications.

## Quick start

From the source directory, run the following commands with [uv](https://docs.astral.sh/uv/).

```sh
uv sync --frozen --python 3.12
uv run --frozen mcp-cinnamon --self-test
uv run --frozen mcp-cinnamon status
uv run --frozen mcp-cinnamon capture work
uv run --frozen mcp-cinnamon preview work
```

The self-test uses synthetic windows and needs no display. The other commands
inspect your current desktop. Capture adds a private revision without moving any
windows. To apply the latest revision, use `mcp-cinnamon restore work`. Pass
`--revision 1` to preview or restore an older revision. `mcp-cinnamon list`
shows available names and versions.

### MCP

Start the installed `mcp-cinnamon` command without arguments for stdio, or run
`uv run --frozen mcp-cinnamon serve` in the checkout. There is no network listener.
Set the working directory to the checkout if using uv. An installed server can
be registered as a local stdio upstream using its absolute executable path.

| Tool | Purpose |
| --- | --- |
| `inspect_desktop`, `list_windows`, `list_workspaces`, `list_monitors` | Read eligible windows, workspaces and available monitor rectangles. |
| `list_applications`, `launch_application` | Discover and launch an allowed application by its fixed ID. |
| `label_window` | Set a short local label on one live XID before capture. Use null to clear it. |
| `save_layout`, `list_layouts` | Add a named revision or see revisions and the login pin. |
| `preview_layout`, `restore_layout`, `undo_layout` | Inspect, apply and reverse placements. |
| `focus_window`, `move_window`, `resize_window` | Focus, position or resize by XID. Position offsets start at the monitor's usable upper left. |
| `maximize_window`, `minimize_window` | Set the desired state using `enabled`. |
| `switch_workspace`, `move_to_workspace`, `create_workspace` | Use one-based workspace numbers. Creating one also activates it. |
| `send_notification` | Show up to 400 characters as plain text. |

Call `preview_layout(name="work")`, review the changes and skipped windows, then
pass its `plan_id` to `restore_layout(name="work", plan_id=...)`. Supply the same
revision on both calls if selecting one explicitly. A stale plan is refused.
The CLI's explicit restore command performs both steps immediately.

### Matching and recovery

- Matching uses the application class and an explicit label when available,
  otherwise the class, role and instance. It never guesses by window order,
  title or XID across sessions. Mark two terminals with distinct labels such
  as `build` and `logs` before capturing. A label lives on that window.
  Kitty can recover a label on a managed launch through its `--name` option.
  Other programs need a matching live label or stable unlabelled roles.
- Omit labels containing sensitive data. Names and labels start with an ASCII
  letter or digit, with up to 47 more letters, digits, dots, dashes or underscores.
  The server does not read window titles, browser URLs, file contents or terminal commands.
- Ambiguous or missing matches, including unavailable workspaces, remain untouched
  and appear in the report. Fullscreen, sticky, transient and non-taskbar windows
  are excluded. Save after leaving fullscreen to include such a window.
- Positions scale with the usable monitor area. If a screen is missing, its windows
  fall back to the primary display. Window manager constraints can adjust the final
  size. Check `failed` for placements that could not be verified.
- `mcp-cinnamon undo` repositions surviving windows from the last layout change
  using their original XID, PID and role or label. A repeated no-op restore
  preserves this undo point. Undo leaves launched apps running. Individual
  window commands do not create a layout undo point.

## Optional login restore

First install the command at `~/.local/bin/mcp-cinnamon`. For a source checkout
you can use `uv tool install --python 3.12 .` with uv's default user bin directory.
Arrange the desktop, label duplicate terminals if needed, and run the following
once from the repository.

```sh
scripts/install-desktop baseline
```

This captures a new revision, pins that exact revision and writes the user
autostart entry `$XDG_CONFIG_HOME/autostart/mcp-cinnamon.desktop` (default
`~/.config/autostart`). Its only action is `mcp-cinnamon restore-login`. Ordinary
saves cannot replace the login pin. Change it explicitly with
`mcp-cinnamon capture baseline --enable-login`. Disable with
`mcp-cinnamon disable-login`. The launcher then exits without opening a display.

Restore waits eight seconds for native startup, retries desktop discovery, and
requests only missing applications represented in the pinned layout. It launches
Firefox Nightly, Nemo, ChatGPT and TIDAL Hi-Fi at most once per absent application.
Kitty can reopen the missing number of terminals. The IDs are `firefox-nightly`,
`nemo`, `chatgpt`, `tidal-hifi` and `kitty`. Each uses its matching executable in
`/usr/bin`, preferring `~/.local/bin/kitty` for Kitty. An upper bound of 16 launches
guards against an unexpectedly large layout. The planner waits up to 20 seconds
for newly launched apps, then places unambiguous matches. A manual layout restore
only moves existing windows. No tool accepts custom executable paths, commands,
startup arguments, arbitrary D-Bus calls or Cinnamon JavaScript.

State is private to the user under `$XDG_STATE_HOME/mcp-cinnamon` (default
`~/.local/state/mcp-cinnamon`). Revision files in `layouts/` are retained.
Inspect `last-login.json` for skipped matches, fallback placements and failures.

## Development

```sh
uv sync --frozen --python 3.12
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen mypy
uv run --frozen pytest -q
```

The optional integration test needs `xvfb`, `xauth`, `openbox` and `wmctrl`.
It runs on a disposable display, simulating the Cinnamon monitor query and using
real X11 windows and window manager requests for placement.

```sh
xvfb-run -a env MCP_CINNAMON_X11_TEST=1 uv run --frozen pytest -q tests/test_x11.py
```

[MIT license](LICENSE)

## Releases

The [deployment guide](DEPLOY.md) covers GitHub Actions releases, signature
verification, optional six-hour updates and rollback. Pull requests and tags
run the locked test suite, type checks, dependency audit, secret scan and CodeQL.
