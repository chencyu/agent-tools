# Claude Code specifics, dot-sourced by restart.ps1 and restart-worker.ps1.

$AgentName = 'Claude Code'
$AgentCommand = 'claude'

# The console route (no tmux pane) interrupts: one Ctrl+C cancels a turn (plus one to clear any
# typed-ahead input), then two at the idle prompt (`ctrl+c again to exit`). A press sent right after
# cancelling a turn can also be dropped before the prompt settles, so keep pressing until it exits.
$CtrlCPresses = 10
$CtrlCIntervalMs = 400

# The pane route types the exit command into the input box instead; claude runs it at once, also
# mid-turn. With background work running claude asks what to do with it rather than exiting.
$InputPrompt = [string][char]0x276F
$ExitCommand = '/exit'
$ExitBlockedPattern = 'Background work is running'

# Options that choose or seed the conversation; a restart replaces them with --resume <current session>.
# --remote and --prefill are hidden from --help.
$SessionSelectors = '--resume', '--continue', '--session-id', '--fork-session', '--from-pr', '--teleport', '--cloud',
    '--remote', '--prefill'

# Options that end the launch without an interactive session; -ExtraArgs rejects them too.
$ExtraArgRejects = '--help', '--version', '--print', '--init-only'

# A word after an option claude does not define is its positional prompt.
$UnknownOptionKind = 'none'

# Whether Test-ResumeArgs can reject extra args the agent would refuse.
$ExtraArgsChecked = $false

# commander prints --version before validating any other option, so no dry run can check the
# relaunch args ahead of the exit; claude itself reports any error once relaunched.
function Test-ResumeArgs([string]$Exe, [string[]]$ResumeArgs) {}

# claude asks before --add-dir opens a directory no accepted workspace trust covers. Trust lives
# in ~/.claude.json as projects[<key>].hasTrustDialogAccepted, keyed on the git repository root
# (a worktree's main checkout), or outside a repository on the directory itself, which then
# covers its subdirectories; a repository nested in a trusted directory is not covered.
$ClaudeConfig = Join-Path ($env:CLAUDE_CONFIG_DIR ?? $HOME) '.claude.json'

function Get-TrustKey([string]$Dir) {
    $commonDir = if (Get-Command git -ErrorAction Ignore) { git -C $Dir rev-parse --path-format=absolute --git-common-dir 2>$null }
    $inRepo = $LASTEXITCODE -eq 0 -and $commonDir
    # Non-repo directories make git exit 128; clear it so a handled probe never leaks as the script's exit code.
    $global:LASTEXITCODE = 0
    $root = if ($inRepo) { Split-Path $commonDir -Parent } else { [IO.Path]::GetFullPath($Dir).TrimEnd('\') }
    @{ Key = $root.Replace('\', '/'); InRepo = [bool]$inRepo }
}

function Get-AddDirs([hashtable[]]$Groups) { $Groups.Where({ $_.Names -contains '--add-dir' }).ForEach({ $_.Values }) }

# The trust keys the relaunch's --add-dir values need and lack. An answer at the dialog holds only
# for that run, so kept directories need trust as much as extra ones. A relative path resolves
# against the launching shell's directory, which this tool shell cannot see: an extra one is
# refused, a kept one is left to ask, as it did before.
function Get-RelaunchTrust([hashtable[]]$KeptGroups, [hashtable[]]$ExtraGroups) {
    foreach ($dir in Get-AddDirs $ExtraGroups) {
        if (-not [IO.Path]::IsPathFullyQualified($dir)) { throw "-ExtraArgs: give --add-dir an absolute path, not '$dir'." }
        if (-not (Test-Path -LiteralPath $dir -PathType Container)) { throw "-ExtraArgs: --add-dir '$dir' is not a directory." }
    }
    $projects = (Get-Content -Raw -LiteralPath $ClaudeConfig -ErrorAction Ignore | ConvertFrom-Json -AsHashtable)?.projects ?? @{}
    $trusted = @($projects.Keys.Where({ $projects[$_].hasTrustDialogAccepted }))
    $dirs = @(Get-AddDirs $KeptGroups) + @(Get-AddDirs $ExtraGroups)
    $keys = foreach ($dir in $dirs) {
        if (-not [IO.Path]::IsPathFullyQualified($dir) -or -not (Test-Path -LiteralPath $dir -PathType Container)) { continue }
        $target = Get-TrustKey $dir
        $covered = $trusted.Where({ $_ -ieq $target.Key -or (-not $target.InRepo -and $target.Key.StartsWith("$_/", 'OrdinalIgnoreCase')) })
        if (-not $covered) { $target.Key }
    }
    $keys | Select-Object -Unique
}

# Runs after the exit, where no native command can start; every git lookup is done before it, by
# Get-RelaunchTrust. Edited as JSON nodes, which leave every other value as written (ConvertFrom-Json would turn
# date-like strings into dates), and replaced through a temporary file so no reader sees it half written.
function Get-TrustTargets([string[]]$Items) { $Items }

function Grant-ExtraArgTrust([string[]]$Keys) {
    $config = [System.Text.Json.Nodes.JsonNode]::Parse((Get-Content -Raw -LiteralPath $ClaudeConfig))
    if ($null -eq $config['projects']) { $config['projects'] = [System.Text.Json.Nodes.JsonObject]::new() }
    foreach ($key in $Keys) {
        if ($null -eq $config['projects'][$key]) { $config['projects'][$key] = [System.Text.Json.Nodes.JsonObject]::new() }
        $config['projects'][$key]['hasTrustDialogAccepted'] = [System.Text.Json.Nodes.JsonValue]::Create($true)
    }
    $options = [System.Text.Json.JsonSerializerOptions]@{ WriteIndented = $true; Encoder = [System.Text.Encodings.Web.JavaScriptEncoder]::UnsafeRelaxedJsonEscaping }
    $temp = "$ClaudeConfig.relaunch-$PID"
    Set-Content -LiteralPath $temp -Value $config.ToJsonString($options) -Encoding utf8NoBOM -NoNewline
    Move-Item -LiteralPath $temp -Destination $ClaudeConfig -Force
}

function Get-AgentPid { [uint32]$env:CLAUDE_PID }
function Get-AgentSessionId { $env:CLAUDE_CODE_SESSION_ID }

# Maps every option spelling to its canonical name and value arity. Read from `claude --help`
# so the table follows the installed version.
function Get-OptionTable([string]$Exe) {
    $table = [hashtable]::new([StringComparer]::Ordinal)
    foreach ($line in & $Exe --help) {
        if ($line -notmatch '^  (?:(-\w), )?(--[\w-]+)(?:, (--[\w-]+))?(?: ([<\[])[^>\]]*?(\.\.\.)?[>\]])?') { continue }
        $kind = if ($Matches[5]) { 'variadic' } elseif ($Matches[4] -eq '<') { 'required' } elseif ($Matches[4]) { 'optional' } else { 'none' }
        $option = @{ Name = $Matches[2]; Kind = $kind }
        foreach ($spelling in $Matches[1], $Matches[2], $Matches[3]) { if ($spelling) { $table[$spelling] = $option } }
    }
    return $table
}

# A spelling `--help` lacks is looked up in the claude executable, which holds every option's
# commander definition literal, hidden ones included (`--teammate-mode <mode>`, `"--agent-id <id>"`).
# Modern Bun builds pack strings back-to-back without quotes, so matches scan narrow windows around
# each literal occurrence of $Spelling and avoid crossing `--` boundaries between adjacent strings.
function Resolve-Option([hashtable]$Table, [string]$Spelling, [string]$Exe) {
    if ($Table.ContainsKey($Spelling)) { return $Table[$Spelling] }
    $script:ExeText ??= [Text.Encoding]::Latin1.GetString([IO.File]::ReadAllBytes((Get-Command $Exe).Source))
    $flag = '(?:--[a-z0-9]+(?:-[a-z0-9]+)*|(?<!--(?:[a-zA-Z0-9]|-(?=[a-zA-Z0-9]))*)-[a-zA-Z0-9]+)'
    $definition = '(?<!claude )(?<![/-])(?<flags>(?:' + $flag + ', )*' + [regex]::Escape($Spelling) + '(?:, ' + $flag + ')*)(?: (?<open>[<\[])[^>\]"\r\n\x00]*?(?<many>\.\.\.)?[>\]])?'
    $found = @()
    $offset = 0
    while ($offset -lt $script:ExeText.Length) {
        $idx = $script:ExeText.IndexOf($Spelling, $offset, [StringComparison]::Ordinal)
        if ($idx -lt 0) { break }
        $start = [Math]::Max(0, $idx - 40)
        $len = [Math]::Min($script:ExeText.Length - $start, $Spelling.Length + 100)
        $window = $script:ExeText.Substring($start, $len)
        $localIdx = $idx - $start
        foreach ($m in [regex]::Matches($window, $definition)) {
            $flagsGroup = $m.Groups['flags']
            if ($localIdx -lt $flagsGroup.Index -or $localIdx -ge ($flagsGroup.Index + $flagsGroup.Length)) { continue }
            $after = $window.Substring($m.Index + $m.Length)
            if (-not $m.Groups['open'].Success -and $after -cmatch '^(?:[a-z0-9]|-(?!-))') { continue }
            # A bare "--x" literal is any string, not evidence of a definition; a flag found only that way
            # stays unknown, which binds no value just as a flag does.
            if ($m.Groups['open'].Success -or $flagsGroup.Value.Contains(', ')) { $found += $m }
        }
        $offset = $idx + $Spelling.Length
    }
    $option = if ($found.Count) {
        $withValue = $found.Where({ $_.Groups['open'].Success }, 'First') | Select-Object -First 1
        $kind = if (-not $withValue) { 'none' } elseif ($withValue.Groups['many'].Success) { 'variadic' } elseif ($withValue.Groups['open'].Value -eq '<') { 'required' } else { 'optional' }
        $source = $withValue ?? $found[0]
        $long = ($source.Groups['flags'].Value -split ', ').Where({ $_.StartsWith('--') }, 'First')[0]
        @{ Name = $long ?? $Spelling; Kind = $kind }
    }
    $Table[$Spelling] = $option
    return $option
}

# The initial prompt is claude's positional argument.
function Format-PromptArg([string]$Expression) { " $Expression" }
