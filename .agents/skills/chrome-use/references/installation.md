# Install the CLI

Read this only when `chrome-devtools` is not installed or its version needs attention.

The CLI ships with the `chrome-devtools-mcp` npm package and requires Node.js/npm. Install it globally, then verify the executable:

```powershell
npm install --global chrome-devtools-mcp@latest
chrome-devtools --version
```

If `npm` is not installed, prefer installing Node.js with `scoop install nodejs`.

If `scoop` is not installed, prefer installing it first with the following commands:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
Invoke-RestMethod -Uri https://get.scoop.sh | Invoke-Expression
```

Ask the user before installing Scoop.
