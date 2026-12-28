# Cldux

An unofficial Linux client for [cmux](https://github.com/manaflow-ai/cmux): workspaces of terminals, a browser and coding agents, with vertical tabs. It is a GTK 4 and libadwaita app that runs on top of cmux's own `cmux-tui` server.

**This is not an official app.** Cldux is not affiliated with Manaflow, the company behind cmux, or with Anthropic. Neither makes, supports or endorses it. Please report problems with this app [here](https://github.com/nay-heinhtet/cldux/issues), not to them.

It is built for the author's own Arch Linux laptop and shared as it is, with no promise of support.

## What works

[PARITY.md](PARITY.md) lists every feature of the Mac app, and whether it works, works differently or is missing here. Features that need a paid cmux account, and Mac-only features, are not included.

## Build

To build and install the Arch package `cldux-git`:

```sh
git clone https://github.com/nay-heinhtet/cldux.git
cd cldux/packaging/arch
makepkg -si
```

The recipe downloads what it needs: the pinned `cmux-tui` server from cmux, Ghostty, Zig and the Chromium runtime (CEF). The package installs one command, `cldux`.

To build by hand you need Rust, GTK 4, libadwaita, VTE 4, CMake, Ninja, and a checkout of cmux beside this folder at the commit named in `Cargo.toml`, with its `cmux-tui` server built.

```sh
cargo build --release
target/release/cldux              # opens the app
target/release/cldux tree         # any command controls it
```

## The browser

The browser pane is Chromium, built into the package. It is updated **about once a month**, so it can be weeks behind on security fixes. Use a normal, up-to-date browser for banking and other sensitive logins.

It runs web pages in Chromium's sandbox, which needs unprivileged user namespaces. Arch's standard kernel allows them. Where they are turned off, the browser pane stays off, says why, and the rest of the app works.

## Coming from cmux-linux

This app was called cmux-linux. Quit it first (menu → Quit, not just closing the window), then install `cldux-git` (it replaces the `cmux-linux` package) and start Cldux. If you install while it is still running, it can no longer stop its background server, and agent hooks fail. The first start copies your settings, workspaces, browser logins and history, scrollback, Chief data and trusted commands to the new names. The old files are left as they are, so you can go back. Your project `cmux.json` files keep working.

After the swap, restart agents that were already running, so they report to Cldux again.

## Licence

GPL-3.0-or-later; see [LICENSE](LICENSE). [NOTICE](NOTICE) says what comes from cmux and what was changed, and lists the third-party parts.
