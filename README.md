# Primary Mirror for Omarchy

[![CI](https://github.com/sumoward/omarchy-primary-mirror/actions/workflows/ci.yml/badge.svg)](https://github.com/sumoward/omarchy-primary-mirror/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-1f7a4c.svg)](LICENSE)
[![Omarchy](https://img.shields.io/badge/Omarchy-Quattro%204.5%2B-2b6777.svg)](https://omarchy.org)

A lightweight Wayland clipboard-to-primary selection mirror daemon and Omarchy bar widget. Whenever you copy plain UTF-8 text to the regular Wayland clipboard from apps that never populate the primary selection (Electron apps, `pi`, browsers, webviews), Primary Mirror mirrors it to the primary selection so middle-click paste works everywhere.

![Preview](preview.png)

> **Styling:** The popup panel uses a Financial Times-inspired look — paper `#fff1e5`, cards `#fff7ef`, ink `#33302e`, muted `#66605c`, claret `#990f3d`, teal `#0d7680`, rules `#ccc1b7`, and Georgia display headings with clean rules. The bar widget itself stays tasteful and theme-aware, and theme status colours are kept for urgent semantics. `preview.png` predates this restyle and is stale until it is recaptured on Omarchy; there is no preview-generation script in this repo.

## Why

On Linux/Wayland, middle-click paste reads from the **primary selection**, while Ctrl+C / Copy buttons in Electron apps, browsers, and clipboard-only TUIs only write to the **regular clipboard**. Primary Mirror bridges that gap safely:

- **Event-driven, zero polling:** Uses `wl-paste --watch` + `wl-copy --primary` with argv-only subprocess calls (no shell interpolation).
- **Sensitive-MIME protection:** Skips password-manager payloads advertising `x-kde-passwordManagerHint` and related secret/password MIME hints by default.
- **Safe payload limits:** Mirrors UTF-8 `text/plain` only, enforces a configurable max byte limit (default `65536` bytes / 64 KiB) with bounded streaming reads, and skips binary/image payloads.
- **Loop prevention & deduplication:** Tracks SHA-256 digests and compares against the current primary selection so self-writes and duplicate events never loop.

## External Dependencies

- **Wayland clipboard tools:** `wl-clipboard` (`wl-paste` and `wl-copy`)
- **Runtime:** Python 3.10+ (standard library only, no third-party Python packages)
- **Desktop:** Omarchy Quattro (4.5 / 4.6+) with native Quickshell plugin support, or Waybar on Omarchy 3.x
- **Optional:** `systemd` user session (`systemctl --user`) for autostarting the daemon

## Installation

### Omarchy Quattro Plugin Manager (recommended)

```sh
omarchy plugin add https://github.com/sumoward/omarchy-primary-mirror
```

Enable the plugin if not automatically enabled:

```sh
omarchy plugin enable sumoward.primary-mirror
```

### Local Checkout + CLI Install

To also symlink `omarchy-primary-mirror` into `~/.local/bin`:

```sh
git clone https://github.com/sumoward/omarchy-primary-mirror.git
cd omarchy-primary-mirror
./install.sh
```

### Optional Systemd User Service

To start the mirror daemon automatically with your graphical session:

```sh
omarchy-primary-mirror install-service --enable
```

Or generate the unit file first and enable it manually:

```sh
omarchy-primary-mirror install-service
systemctl --user enable --now omarchy-primary-mirror.service
```

## Removal

### Omarchy Quattro Plugin Manager

```sh
omarchy plugin remove sumoward.primary-mirror
```

### Local Checkout Uninstall

```sh
./uninstall.sh
```

If you installed the optional systemd user service, remove it with:

```sh
omarchy-primary-mirror uninstall-service
```

## Bar Widget Interactions

| Action | Mouse |
| --- | --- |
| Open or close the compact status popup | Left click |
| Toggle mirroring (start / pause / resume) | Right click |
| Force a single one-shot clipboard mirror | Middle click |

The popup panel shows the current mirror state (`Active`, `Paused`, or `Stopped`), a pause/resume/start toggle, a skip-sensitive MIME toggle, the mirrored-copy counter with max payload size, and the optional systemd user service install command.

## CLI Commands

```sh
omarchy-primary-mirror start                  # Start background mirror daemon
omarchy-primary-mirror start --foreground     # Run watcher in foreground (used by systemd)
omarchy-primary-mirror stop                   # Stop running mirror daemon
omarchy-primary-mirror toggle                 # Pause/resume (or start if stopped)
omarchy-primary-mirror pause                  # Pause mirroring while keeping daemon running
omarchy-primary-mirror resume                 # Resume mirroring
omarchy-primary-mirror status [--json]        # Show daemon status, counter, and settings
omarchy-primary-mirror once [--force] [--json]# Run a single clipboard-to-primary mirror pass
omarchy-primary-mirror set-skip-sensitive <on|off|toggle>
omarchy-primary-mirror set-max-bytes <bytes>
omarchy-primary-mirror install-service [--enable]
omarchy-primary-mirror uninstall-service
```

## Configuration

Configuration is stored under `$XDG_CONFIG_HOME/omarchy/primary-mirror/config.json` (default `~/.config/omarchy/primary-mirror/config.json`):

```json
{
  "max_bytes": 65536,
  "skip_sensitive": true,
  "allowed_mime_types": [
    "text/plain;charset=utf-8",
    "UTF8_STRING",
    "text/plain"
  ],
  "sensitive_mime_hints": [
    "x-kde-passwordManagerHint",
    "application/x-kde-passwordManagerHint",
    "org.freedesktop.secret",
    "application/x-bitwarden",
    "application/x-keepass",
    "x-keepass",
    "x-1password",
    "sensitive"
  ]
}
```

Runtime state and PID files are stored under `$XDG_STATE_HOME/omarchy/primary-mirror/` (default `~/.local/state/omarchy/primary-mirror/`).

## Keybindings (Optional)

### Omarchy Quattro (`~/.config/hypr/bindings.lua`)

```lua
o.bind("SUPER + CTRL + SHIFT + M", "Toggle Primary Mirror", "~/.local/bin/omarchy-primary-mirror toggle")
o.bind("SUPER + CTRL + SHIFT + ALT + M", "Mirror Clipboard Once", "~/.local/bin/omarchy-primary-mirror once --force")
```

### Waybar (Omarchy 3.x)

```json
"custom/primary-mirror": {
  "exec": "~/.local/bin/omarchy-primary-mirror status --json",
  "return-type": "json",
  "interval": 2,
  "on-click": "~/.local/bin/omarchy-primary-mirror toggle",
  "on-click-right": "~/.local/bin/omarchy-primary-mirror once --force"
}
```

## Development & Testing

```sh
make check
```

Runs the Python unit test suite (mocked clipboard events, sensitive-MIME skipping, payload size limits, UTF-8 validation, deduplication, loop prevention, and CLI subcommands), manifest schema validation, Qt 6.12 QML static checks, and ShellCheck/qmlformat when installed.

## License

MIT — see [LICENSE](LICENSE).

## Documentation

- Wiki seed (to be published to the GitHub wiki): [wiki/Home.md](wiki/Home.md); once published: https://github.com/sumoward/omarchy-primary-mirror/wiki
- Contributing: [CONTRIBUTING.md](CONTRIBUTING.md)
- Security: [SECURITY.md](SECURITY.md)
- Code of conduct: [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)

## Styling

Financial Times look and feel: salmon paper (`#fff1e5`), dark ink (`#33302e`), claret (`#990f3d`) and teal (`#0d7680`) accents, clean rules and serif display headings. Status colours for warnings/errors are retained. Preview images may need recapture on Omarchy to reflect the current styling.
