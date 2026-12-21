# agent-tools

A personal collection of AI agent tools: skills, agent definitions, and instructions. The installer links them into the configuration directories of supported agents (Copilot, Claude Code, Codex, and others).

## Repository layout

```
.agents/
├── skills/         # Skills; each subfolder contains a SKILL.md
├── agents/         # Custom agent definitions
└── instructions/   # Instruction files (*.instructions.md)
scripts/
├── install-link.ps1  # Installer for Windows (PowerShell 7+)
└── install-link.sh   # Installer for Linux and macOS
```

## Included skills

| Skill | Purpose |
| ----- | ------- |
| [agent-session-message](.agents/skills/agent-session-message/SKILL.md) | Send messages to other agent sessions; list sessions; diagnose sessions that do not receive messages |
| [chrome-use](.agents/skills/chrome-use/SKILL.md) | Drive Chrome or Edge through the Chrome DevTools CLI |
| [relaunch-session](.agents/skills/relaunch-session/SKILL.md) | Exit or restart the running agent session |
| [spec-query](.agents/skills/spec-query/SKILL.md) | Answer questions from specification documents (`.docx` / `.pdf`) using structured extraction |

### spec-query notes

`spec-query` creates two folders inside the repository. Both are listed in [.gitignore](.gitignore) and can be regenerated at any time:

- `.agents/skills/spec-query/references/source/`: links to spec root folders on this machine, created by `specquery.ps1 add-source`
- `.agents/skills/spec-query/references/cache/`: content extracted from spec documents

The first extraction calls Python, pandoc, and PDF page rendering. It requires Python 3.10+, PowerShell 7, and pandoc (installable through scoop).

## Installation

### Windows: PowerShell 7

Using the built-in installer conveniently requires PowerShell 7; you can also place the skills directly where they are needed. Install PowerShell 7 with:

```powershell
winget install --source winget `
    --id Microsoft.PowerShell `
    --installer-type wix `
    --accept-source-agreements `
    --accept-package-agreements `
    --custom "ADD_FILE_CONTEXT_MENU_RUNPOWERSHELL=1 DISABLE_TELEMETRY=1"
```

Then make it the default profile of Windows Terminal. Run this in PowerShell 7. It changes only the `defaultProfile` line of `settings.json`, or adds that line when it is missing, and leaves the rest of the file as it is:

```powershell
$path = Join-Path $env:LOCALAPPDATA "Packages\Microsoft.WindowsTerminal_8wekyb3d8bbwe\LocalState\settings.json"
$entry = '"defaultProfile": "{574e775e-4f2a-5b96-ac1e-a2962a402336}"'

# If the file does not exist, start from a file that holds only this line, so the logic below applies unchanged.
$text = if (Test-Path -LiteralPath $path) { [IO.File]::ReadAllText($path) } else { "{`r`n    $entry`r`n}" }

# Change only this line; the rest of the file, including comments, stays as it is.
$existing = [regex]'"defaultProfile"\s*:\s*"[^"]*"'
$text = if ($existing.IsMatch($text)) { $existing.Replace($text, $entry, 1) } else { ([regex]'\{').Replace($text, "{`r`n    $entry,", 1) }

New-Item -ItemType Directory -Path (Split-Path $path) -Force | Out-Null
[IO.File]::WriteAllText($path, $text)
```

The path above is for Windows Terminal installed from the Microsoft Store.

### Install the links

Run the installer from the repository root. It creates symbolic links from `.agents/skills`, `.agents/agents`, and `.agents/instructions` into the directories of the selected agent profile, so the agent reads the files in place rather than from copies.

| Profile               | Option                          | Skills             | Agents              | Instructions              |
| --------------------- | ------------------------------- | ------------------ | ------------------- | ------------------------- |
| `agent` (default)     | `-Agent agent` / `-a agent`     | `~/.agents/skills` | `~/.agents/agents`  | `~/.agents/instructions`  |
| `claude`              | `-Agent claude` / `-a claude`   | `~/.claude/skills` | `~/.claude/agents`  | `~/.claude/rules`         |
| `codex`               | `-Agent codex` / `-a codex`     | `~/.agents/skills` | `~/.agents/agents`  | `~/.agents/instructions`  |
| `github` (deprecated) | `-Agent github` / `-a github`   | `~/.github/skills` | `~/.github/agents`  | `~/.github/instructions`  |
| `copilot`             | `-Agent copilot` / `-a copilot` | `~/.agents/skills` | `~/.copilot/agents` | `~/.copilot/instructions` |

Windows (PowerShell):

```powershell
scripts\install-link.ps1 -Agent <agent|copilot|claude>
```

Linux and macOS:

```sh
scripts/install-link.sh -a <agent|copilot|claude>
```

The `-AgentDirName` (PowerShell) and `-d` (shell) option overrides the agent directory name. For `copilot`, skills always stay in `.agents/skills`.

The `-TargetRoot` (PowerShell) and `-t` (shell) option sets the base directory instead of `$HOME`, for example a repository root (`-TargetRoot C:\path\to\repo` or `-t /path/to/repo`). It applies to full install, `--list`, `--pick`, and dangling-link cleanup.

Re-running the installer is safe:

- A link that already points into this repository is left unchanged.
- A dangling link into this repository is removed and recreated.
- An existing file or directory at a target path is never overwritten; the installer skips it with a warning.

### Switching individual entries

`-List` / `--list` prints the state of every entry for the selected profile, and `-Pick` / `--pick` switches only the entries you name. The two cannot be combined.

| Key                    | Source entry                                  |
| ---------------------- | --------------------------------------------- |
| `agents/<name>`        | `.agents/agents/<name>.agent.md`              |
| `instructions/<name>`  | `.agents/instructions/<name>.instructions.md` |
| `skills/<name>`        | `.agents/skills/<name>/`                      |

```powershell
scripts\install-link.ps1 -List
scripts\install-link.ps1 -Pick @{ 'skills/chrome-use' = 'on'; 'agents/foo' = 'off' }
```

```sh
scripts/install-link.sh --list
scripts/install-link.sh --pick skills/chrome-use=on,agents/foo=off
```

- `on` means the target path is a symlink to this repository's entry. Anything else is `off`; `--list` adds an `attention` note when a path exists there but is not that link.
- `-Pick` creates or removes only the listed entries. Unlisted entries stay as they are, and dangling links are not cleaned up.
- `off` removes only a symlink to this repository's entry. Any other path is skipped with a warning.
- An unknown key or a value other than `on`/`off` stops the run before anything changes.
