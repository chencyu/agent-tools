# Install the CLI

Read this only when `chrome-devtools` is not installed or its version needs attention.

The CLI ships with the `chrome-devtools-mcp` npm package and requires Node.js/npm. Install it globally, then verify the executable:

```shell
npm install --global chrome-devtools-mcp@latest
chrome-devtools --version
```

If `npm` is not installed, prefer installing Node.js with:
- `scoop install nodejs` on Windows.
- nvm on Linux, because distribution `nodejs` packages are often older than `chrome-devtools-mcp` allows (see the Node.js requirement in the package's README at `https://github.com/ChromeDevTools/chrome-devtools-mcp`), as `https://nodejs.org/en/download` describes. The first line resolves the latest nvm release tag:

  ```bash
  nvm_tag=$(curl -fsSLI -o /dev/null -w '%{url_effective}' https://github.com/nvm-sh/nvm/releases/latest | sed 's|.*/||')
  curl -o- "https://raw.githubusercontent.com/nvm-sh/nvm/$nvm_tag/install.sh" | bash
  \. "$HOME/.nvm/nvm.sh"
  nvm install --lts
  ```

  A shell that does not read `~/.bashrc`, such as a tool-spawned non-interactive shell, needs `\. "$HOME/.nvm/nvm.sh"` before `node` or `chrome-devtools` resolves.

If `scoop` is not installed, prefer installing it first with the following commands:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
Invoke-RestMethod -Uri https://get.scoop.sh | Invoke-Expression
```

Ask the user before installing Scoop.
