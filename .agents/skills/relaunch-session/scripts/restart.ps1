# Run from an agent's tool shell to restart that session with its launch args. <Sdk> names the
# agent (claude or copilot); it is never detected. Returns at once; once the tool call running this
# script has finished, the agent exits gracefully and the same command, resuming this session, is
# typed into the PowerShell prompt that launched it; inside a tmux (psmux) pane both the exit and
# the typing go through the pane instead of the agent's console. -ExtraArgs are options appended to the launch
# args; the agent's own parser resolves any repeats. -Prompt becomes the resumed session's first
# user message. -DelaySeconds makes the shell wait that long between the exit and the relaunch.
# -ExitOnly stops after the graceful exit.
param(
    [Parameter(Mandatory, Position = 0)][ValidateSet('claude', 'copilot')][string]$Sdk,
    [switch]$ExitOnly, [switch]$Result, [string[]]$ExtraArgs, [string]$Prompt, [ValidateRange('NonNegative')][double]$DelaySeconds
)

if ($Result -and ($ExitOnly -or $ExtraArgs -or $Prompt -or $DelaySeconds)) { throw '-Result only reports; it cannot be combined with other options.' }
if ($ExitOnly -and ($ExtraArgs -or $Prompt -or $DelaySeconds)) { throw '-ExtraArgs, -Prompt, and -DelaySeconds shape the relaunch; they cannot be combined with -ExitOnly.' }

. "$PSScriptRoot\$Sdk.ps1"
Add-Type -Path "$PSScriptRoot\SessionConsole.cs"

$ResultMeanings = @{
    Relaunched      = 'The relaunch line was typed into the shell.'
    Exited          = 'The agent exited; nothing was relaunched, as requested.'
    AttachFailed    = 'The agent exited but its console could not be attached; nothing was typed. Tell the user.'
    StillRunning    = 'The agent did not exit; no relaunch line was typed. Tell the user.'
    BackgroundWork  = 'The agent would not exit while its background work ran, so it was left running; nothing was relaunched. Stop that work, then restart again.'
    PaneMismatch    = 'The tmux pane addressed was not the launching shell''s own; no key was sent. Tell the user.'
    ShellNotReading = 'The agent exited but its shell never returned to a prompt; nothing was typed. Tell the user.'
    InputFailed     = 'The agent exited but typing the relaunch line failed. Tell the user to relaunch by hand.'
}

# What the last restart of this session did, from the log the worker writes.
function Write-RestartResult {
    $sessionId = Get-AgentSessionId
    if (-not $sessionId) { throw "No $AgentName session id in this shell's environment; run it from a $AgentName tool call." }
    $log = "$env:TEMP\relaunch-session.log"
    $mine = @(if (Test-Path -LiteralPath $log) {
        Get-Content -LiteralPath $log -Encoding utf8 | ForEach-Object { , ($_ -split ' ', 5) } | Where-Object { $_.Count -ge 4 -and $_[1] -eq $Sdk -and $_[2] -eq $sessionId }
    })
    $outcomes = @($mine | Where-Object { $_[3] -ne 'TrustFailed' })
    if (-not $outcomes) { 'No restart is recorded for this session.'; return }
    $last = $outcomes[-1]
    "$($last[0]) $($last[3]): $($ResultMeanings[$last[3]] ?? 'unknown result')"
    if ($last[3] -eq 'Relaunched' -and (Test-Path -LiteralPath "$env:TEMP\$Sdk-restart-$sessionId.prompt")) { 'The prompt file still exists, so the typed line never ran.' }
    foreach ($entry in $mine | Where-Object { $_[3] -eq 'TrustFailed' }) { "Trust could not be granted ($($entry[4])); the agent asks for it itself." }
    if ($last.Count -gt 4 -and $last[4]) { "Typed line: $($last[4])" }
}
if ($Result) { Write-RestartResult; exit 0 }

# Index one past the values the agent's argument parser would bind to the option at $Start.
function Get-OptionEnd([string[]]$Tokens, [int]$Start, [string]$Kind) {
    $end = $Start + 1
    $takesValue = { $end -lt $Tokens.Count -and -not $Tokens[$end].StartsWith('-') }
    switch ($Kind) {
        'required' { if ($end -lt $Tokens.Count) { $end++ } }
        'optional' { if (& $takesValue) { $end++ } }
        'variadic' { while (& $takesValue) { $end++ } }
    }
    return $end
}

# What one option token sets: canonical names, the arity of the words after it, and the value it
# carries itself ($null if none). Both parsers accept -xVALUE and bundled short flags -xy; those
# are split only when the whole token is no spelling of its own (claude's -d2e is one).
function Read-OptionToken([string]$Token, [hashtable]$Table, [string]$Exe) {
    $name, $inlineValue = $Token -split '=', 2
    $option = Resolve-Option $Table $name $Exe
    if ($option) { return @{ Names = @($option.Name); Kind = $option.Kind; Value = $inlineValue } }
    if ($Token -match '^-(\w)(.+)$') {
        $attached = $Matches[2]
        $short = Resolve-Option $Table "-$($Matches[1])" $Exe
        if ($short -and $short.Kind -ne 'none') { return @{ Names = @($short.Name); Kind = $short.Kind; Value = $attached } }
        if ($short) {
            $names = foreach ($char in $Token.Substring(1).ToCharArray()) { (Resolve-Option $Table "-$char" $Exe)?.Name ?? "-$char" }
            return @{ Names = @($names); Kind = 'none'; Value = $null }
        }
    }
    return @{ Names = @($name); Kind = $UnknownOptionKind; Value = $inlineValue }
}

# The tokens as the parser binds them: each group is an option with its values, or a positional,
# and everything after `--` is one positional group.
function Get-ArgGroups([string[]]$Tokens, [hashtable]$Table, [string]$Exe) {
    $i = 0
    while ($i -lt $Tokens.Count) {
        $token = $Tokens[$i]
        if ($token -eq '--' -or -not $token.StartsWith('-')) {
            $end = if ($token -eq '--') { $Tokens.Count } else { $i + 1 }
            @{ Positional = $true; Tokens = $Tokens[$i..($end - 1)] }
            $i = $end
            continue
        }
        $read = Read-OptionToken $token $Table $Exe
        # An inline value fills a single-value option; a variadic one goes on taking words.
        $kind = if ($null -ne $read.Value -and $read.Kind -ne 'variadic') { 'none' } else { $read.Kind }
        $end = Get-OptionEnd $Tokens $i $kind
        $values = @(if ($null -ne $read.Value) { $read.Value }) + @($Tokens | Select-Object -Skip ($i + 1) -First ($end - $i - 1))
        @{ Positional = $false; Names = $read.Names; Kind = $read.Kind; Values = $values; Tokens = $Tokens[$i..($end - 1)] }
        $i = $end
    }
}

# The launch args minus what chose or seeded the original conversation. Positional args are the
# initial prompt (claude) or a subcommand (copilot), neither of which belongs in a resume.
function Get-KeptLaunchArgs([string[]]$LaunchArgs, [hashtable]$Table, [string]$Exe) {
    foreach ($group in Get-ArgGroups $LaunchArgs $Table $Exe) {
        if ($group.Positional -or $group.Names.Where({ $_ -in $SessionSelectors })) { continue }
        $group.Tokens
    }
}

# Throws on any extra arg that would not be a relaunch option: a stray value, a positional, or an
# option that chooses the conversation (it would contest --resume) or never starts an interactive one.
function Assert-ExtraArgs([hashtable[]]$Groups) {
    foreach ($group in $Groups) {
        $token = $group.Tokens[0]
        if ($group.Positional) {
            throw "-ExtraArgs takes only options, but '$token' is not one or its value. Pass the first message with -Prompt; give an option the parser cannot place its value as --opt=value."
        }
        if ($group.Names.Where({ $_ -in $SessionSelectors })) { throw "-ExtraArgs cannot carry $token`: the restart itself chooses the conversation to resume." }
        if ($group.Names.Where({ $_ -in $ExtraArgRejects })) { throw "-ExtraArgs cannot carry $token`: it ends the launch or starts no interactive session." }
        if ($group.Kind -eq 'required' -and -not $group.Values) { throw "-ExtraArgs: $token needs a value." }
    }
}

# Base64 of a UTF-8 JSON string array, so the worker's command line needs no quoting of the
# strings' own quotes and backslashes.
function ConvertTo-WorkerArg([string[]]$Strings) {
    [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $Strings -Compress)))
}

$agentPid = Get-AgentPid
$sessionId = Get-AgentSessionId
if (-not $agentPid -or -not $sessionId) { throw "No $AgentName process or session id in this shell's environment; run it from a $AgentName tool call." }

$agent = Get-CimInstance Win32_Process -Filter "ProcessId=$agentPid"
$shell = Get-CimInstance Win32_Process -Filter "ProcessId=$($agent.ParentProcessId)"
# The typed line uses PowerShell quoting, and only an interactive shell reads it back as a command.
if (-not $ExitOnly -and $shell.Name -notin 'pwsh.exe', 'powershell.exe') {
    throw "$AgentName was launched by $($shell.Name), not PowerShell; restarting would only exit it."
}

# The tool call is the process the agent spawned for it: this shell's ancestor whose parent is the agent.
$toolCall = Get-CimInstance Win32_Process -Filter "ProcessId=$PID"
while ($toolCall -and $toolCall.ParentProcessId -ne $agent.ProcessId) {
    $toolCall = Get-CimInstance Win32_Process -Filter "ProcessId=$($toolCall.ParentProcessId)"
}
if (-not $toolCall) { throw "This shell does not descend from $AgentName (PID $agentPid); run it from a $AgentName tool call." }

$workerArgs = @('-Sdk', $Sdk, '-AgentPid', $agentPid, '-SessionId', $sessionId, '-ToolCallPid', $toolCall.ProcessId)
# Inside tmux (psmux) the pane carries both the interrupt and the typed line, so the worker skips
# the console route. A pane id such as %1 repeats in every psmux session, so a bare id reaches
# whichever session answers first; the pane is found by its shell's pid among all panes and
# addressed as session id:window id.pane id, which is unique. A stale TMUX_PANE inherited from
# elsewhere finds no pane and leaves the console route in use.
$tmux = (Get-Command tmux, psmux -ErrorAction Ignore | Select-Object -First 1).Source
if ($env:TMUX_PANE -and $tmux) {
    $paneTarget = & $tmux list-panes -a -F '#{session_id}:#{window_id}.#{pane_id} #{pane_pid}' 2>$null |
        ForEach-Object { $address, $panePid = $_ -split ' ', 2; if ($panePid -eq $shell.ProcessId) { $address } } |
        Select-Object -First 1
    if ($paneTarget) { $workerArgs += '-Pane', $paneTarget, '-PanePid', $shell.ProcessId }
    $global:LASTEXITCODE = 0
}
if ($ExitOnly) { $workerArgs += '-ExitOnly' }
else {
    # Built here, while the agent runs: its command line is readable only then, and a rejected
    # -ExtraArgs must fail this call rather than leave the agent exited.
    $argv = [SessionConsole]::SplitCommandLine($agent.CommandLine)
    $exe = $argv[0]
    $table = Get-OptionTable $exe
    $extraGroups = @(Get-ArgGroups $ExtraArgs $table $exe)
    Assert-ExtraArgs $extraGroups
    $keptArgs = @(Get-KeptLaunchArgs ($argv | Select-Object -Skip 1) $table $exe)
    $resumeArgs = $keptArgs + @($ExtraArgs | Where-Object { $_ }) + '--resume', $sessionId
    Test-ResumeArgs $exe $resumeArgs
    $workerArgs += '-ResumeArgs', (ConvertTo-WorkerArg $resumeArgs)
    # Trust the agent would ask for at startup because of the relaunch args. Found and checked here
    # so a bad extra value fails this call; granted by the worker after the exit, so the exiting
    # agent cannot overwrite it with the state it holds in memory.
    $trust = @(Get-RelaunchTrust @(Get-ArgGroups $keptArgs $table $exe) $extraGroups)
    $keptNames = @(Get-ArgGroups $keptArgs $table $exe | ForEach-Object { $_.Names })
    $repeated = @($extraGroups | ForEach-Object { $_.Names } | Where-Object { $_ -in $keptNames })
    if ($repeated) { Write-Host "Note: $($repeated -join ', ') was already launched; $AgentName resolves the repeat (a single-value option takes the later value, a repeatable one keeps both)." }
    if ($extraGroups -and -not $ExtraArgsChecked) { Write-Host "Note: $AgentName cannot check the extra args before exiting; if it refuses them the relaunch fails in the shell after the exit, while the log still reads Relaunched." }
    if ($trust) { Write-Host "Note: after the exit these are trusted permanently so $AgentName starts without asking: $((Get-TrustTargets $trust) -join ', ')" }
    if ($trust) { $workerArgs += '-Trust', (ConvertTo-WorkerArg $trust) }
}
if ($DelaySeconds) { $workerArgs += '-DelaySeconds', $DelaySeconds.ToString([cultureinfo]::InvariantCulture) }
if ($Prompt) {
    # Kept in a file so the typed line stays short ASCII: newlines, quotes, and non-ASCII text in
    # the prompt cannot be typed as keystrokes reliably.
    $promptFile = Join-Path $env:TEMP "$Sdk-restart-$sessionId.prompt"
    Set-Content -LiteralPath $promptFile -Value $Prompt -NoNewline -Encoding utf8
    $workerArgs += '-PromptFile', $promptFile
}

$worker = Join-Path $PSScriptRoot 'restart-worker.ps1'
$commandLine = (@((Get-Command pwsh).Source, '-NoProfile', '-NonInteractive', '-File', $worker) + $workerArgs |
    ForEach-Object { '"' + "$_".Replace('"', '\"') + '"' }) -join ' '
[SessionConsole]::StartWithoutWindow($commandLine) | Out-Null
exit 0
