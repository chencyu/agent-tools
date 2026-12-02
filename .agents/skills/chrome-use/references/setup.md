# Start and attach to a browser

Read this at the start of every browser-use task to use the configured browser preference and verify the intended profile.

## Windows launcher

Set the preferred browser once per machine: copy [`scripts/start-browser.example.psd1`](scripts/start-browser.example.psd1) to `scripts/start-browser.psd1` and set `Browser = 'Chrome'` or `Browser = 'Edge'`. Each key there names a launcher parameter and supplies its value whenever that parameter is omitted. Without the file or its `Browser` key, the launcher uses the system default browser and fails if that is neither Chrome nor Edge. Then start the launcher without `-Browser`:

```powershell
.\scripts\start-browser.ps1
```

Pass `-Browser Chrome` or `-Browser Edge` only to override the preference for a single run. Both browsers use port `9222` by default. Their persistent profile directories are:

| Browser | Default profile                                   |
| ------- | ------------------------------------------------- |
| Chrome  | `$HOME\.cache\chrome-devtools-mcp\chrome-profile` |
| Edge    | `$HOME\.cache\chrome-devtools-mcp\msedge-profile` |

The profile persists cookies and sign-ins between runs. On this machine, Edge policy sends a new profile to `edge://force-signin`; complete that first sign-in interactively before relying on the profile for signed-in tasks.

Override the port and profile together when needed:

```powershell
.\scripts\start-browser.ps1 -Port 9223 -ProfileDir "$HOME\.cache\chrome-devtools-mcp\chrome-work"
```

Use the same port for the CLI connection. `-Executable` can select a non-standard browser installation.

## Attach the CLI

```shell
chrome-devtools status
chrome-devtools start --browserUrl http://127.0.0.1:9222
chrome-devtools list_pages
```

Only run `start` when attaching or repairing is intentional: it can replace the daemon's current browser connection. Confirm the requested browser is attached before acting. If `status` shows no `--browser-url` argument, the daemon may be controlling its own default browser instead of the profile you launched.

The launcher refuses to reuse a port owned by another process or browser profile. If the intended browser is already serving that port and profile, it reports success without opening another window.

## Linux launcher

Set the preferred browser once per machine: copy [`scripts/start-browser.example.env`](scripts/start-browser.example.env) to `scripts/start-browser.env` and set `BROWSER=chrome` or `BROWSER=edge`. Each key there names a launcher option and supplies its value whenever that option is omitted. Without the file or its `BROWSER` key, the launcher uses the system default browser, else the only installed one, and stops if both are installed with no default. Then start the launcher without `--browser`:

```bash
./scripts/start-browser.sh
```

Pass `--browser chrome` or `--browser edge` only to override the preference for a single run. Port and profile defaults match the Windows launcher (with `/` separators), and `--port`, `--profile-dir`, and `--executable` override them.

The launcher installs nothing. If neither Chrome nor Edge is installed, ask the user which one they prefer, then install the vendor's package, which also registers an apt/dnf repository for updates (Chromium is not supported):

- Chrome: download `google-chrome-stable_current_amd64.deb` (or `_x86_64.rpm`) from `https://dl.google.com/linux/direct/`, then `sudo apt install ./<file>.deb` or `sudo dnf install ./<file>.rpm`.
- Edge: set up Microsoft's repository per `https://learn.microsoft.com/microsoft-edge/`, then install `microsoft-edge-stable`.

If `node` is missing or older than `chrome-devtools-mcp` allows (see the Node.js requirement in the package's README at `https://github.com/ChromeDevTools/chrome-devtools-mcp`; distribution `nodejs` packages are often older), install it with nvm as `https://nodejs.org/en/download` describes. The first line resolves the latest nvm release tag:

```bash
nvm_tag=$(curl -fsSLI -o /dev/null -w '%{url_effective}' https://github.com/nvm-sh/nvm/releases/latest | sed 's|.*/||')
curl -o- "https://raw.githubusercontent.com/nvm-sh/nvm/$nvm_tag/install.sh" | bash
\. "$HOME/.nvm/nvm.sh"
nvm install --lts
```

A shell that does not read `~/.bashrc`, such as a tool-spawned non-interactive shell, needs `\. "$HOME/.nvm/nvm.sh"` before `node` or `chrome-devtools` resolves. Then follow [installation](references/installation.md).
