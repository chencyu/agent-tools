# Started hidden by restart.ps1 so it outlives the tool call that requested the restart.
# Outcome of each run is appended to %TEMP%\relaunch-session.log as: <time> <sdk> <session id> <result> <typed line>.
# A failed trust grant adds a line whose result is TrustFailed and whose last field is the error.
# -ResumeArgs (the relaunch's arguments) and -Trust (what Get-ExtraArgTrust returned) are
# restart.ps1's base64 UTF-8 JSON string arrays.
param([string]$Sdk, [uint32]$AgentPid, [string]$SessionId, [uint32]$ToolCallPid, [switch]$ExitOnly, [string]$ResumeArgs, [string]$Trust, [string]$PromptFile, [double]$DelaySeconds, [string]$Pane, [uint32]$PanePid)

Add-Type -Path "$PSScriptRoot\SessionConsole.cs"
. "$PSScriptRoot\$Sdk.ps1"

$log = "$env:TEMP\relaunch-session.log"

function ConvertFrom-WorkerArg([string]$Encoded) {
    [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Encoded)) | ConvertFrom-Json
}

# Renders one argument as PowerShell source that passes it to a native command unchanged.
function Format-PwshArg([string]$Arg) {
    if ($Arg -match '^[\w\-.:\\/=]+$') { return $Arg }
    return "'" + $Arg.Replace("'", "''") + "'"
}

function Get-RelaunchLine {
    $relaunchArgs = ConvertFrom-WorkerArg $ResumeArgs
    $command = (@($AgentCommand) + ($relaunchArgs | ForEach-Object { Format-PwshArg $_ })) -join ' '
    # The shell reads the prompt from the file and deletes the file while evaluating this argument,
    # before anything it is passed to runs; the text becomes the agent's initial prompt.
    $promptArg = if ($PromptFile) {
        $path = Format-PwshArg $PromptFile
        Format-PromptArg "`$(Get-Content -Raw -Encoding utf8 -LiteralPath $path; Remove-Item -LiteralPath $path)"
    }
    if (-not $DelaySeconds) { return "$command$promptArg" }
    # The shell itself waits, so the delay shows on screen and Ctrl+C there cancels the relaunch.
    # The prompt enters as the script block's argument, so the file is gone even if the wait is cancelled.
    $delay = $DelaySeconds.ToString([cultureinfo]::InvariantCulture)
    $announce = "Write-Host ""$AgentCommand relaunches at `$((Get-Date).AddSeconds($delay).ToString('yyyy-MM-dd HH:mm:ss'))"""
    return "& { $announce; Start-Sleep -Seconds $delay; $command @args }$promptArg"
}

# The tmux pane route: the agent is asked to exit by its own exit command and the relaunch line is
# typed, both through `send-keys`, without attaching to the agent's console. Every step waits for
# a state it observes (the command shown in the input box, the process gone, the shell in the
# foreground), never for a time, so no interval decides the outcome; the bounds below only end a
# wait that would otherwise never end.
$tmux = (Get-Command tmux, psmux -ErrorAction Ignore | Select-Object -First 1).Source
# tmux writes UTF-8, but a process started without a window decodes native output with the
# system ANSI code page (big5 here), which turns the prompt glyph into '?' and hides it from Wait-PaneText.
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$ExitAttempts = 3
$InputShownSeconds = 5
$ExitWaitMs = 10000
$ShellReadySeconds = 30
# Clears the input box from its end, line by line, whatever it holds: the user's draft, typed-ahead
# text, or a prompt put back by a cancelled turn. On an empty box each key does nothing, and none of
# them cancels a turn, arms an exit or answers a dialog.
$ClearInputKeys = @(1..200 | ForEach-Object { 'C-u'; 'BSpace' })

# The pane must still be the launching shell's own before any key goes to it.
function Test-PaneOwner {
    $paneShell = & $tmux display-message -p -t $Pane '#{pane_pid}' 2>$null
    $LASTEXITCODE -eq 0 -and "$paneShell" -eq "$PanePid"
}

function Wait-PaneText([string]$Pattern, [double]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    do {
        if ((& $tmux capture-pane -p -t $Pane) -match $Pattern) { return $true }
        Start-Sleep -Milliseconds 100
    } while ((Get-Date) -lt $deadline)
    $false
}

# The shell reads typed keys only once it is the pane's foreground process again; the agent's own
# children (MCP servers and the like) can hold the foreground a moment after the agent is gone.
function Wait-ShellForeground {
    $shellName = (Get-Process -Id $PanePid -ErrorAction Ignore).ProcessName
    $deadline = (Get-Date).AddSeconds($ShellReadySeconds)
    $steady = 0
    while ($shellName -and (Get-Date) -lt $deadline) {
        $steady = if ((& $tmux display-message -p -t $Pane '#{pane_current_command}') -eq $shellName) { $steady + 1 } else { 0 }
        if ($steady -ge 3) { return $true }
        Start-Sleep -Milliseconds 100
    }
    $false
}

function Restart-ThroughTmux([string]$Line, [Action]$AfterExit) {
    if (-not (Test-PaneOwner)) { return 'PaneMismatch' }
    $agent = Get-Process -Id $AgentPid -ErrorAction Ignore
    $shown = "$([regex]::Escape($InputPrompt))\s*$([regex]::Escape($ExitCommand))(\s|$)"
    for ($attempt = 0; $agent -and -not $agent.HasExited -and $attempt -lt $ExitAttempts; $attempt++) {
        & $tmux send-keys -t $Pane @ClearInputKeys
        & $tmux send-keys -t $Pane -l $ExitCommand
        # Enter is pressed only on the command in the input box: in a menu or a question it would
        # confirm whatever is highlighted.
        if (-not (Wait-PaneText $shown $InputShownSeconds)) { continue }
        & $tmux send-keys -t $Pane Enter
        if ($agent.WaitForExit($ExitWaitMs)) { break }
        if ($ExitBlockedPattern -and (Wait-PaneText $ExitBlockedPattern 0)) {
            # Its own dialog asks what to do with the work still running; the answer is the agent's.
            & $tmux send-keys -t $Pane Escape
            return 'BackgroundWork'
        }
    }
    if ($agent -and -not $agent.HasExited) {
        & $tmux send-keys -t $Pane @ClearInputKeys
        return [RestartResult]::StillRunning
    }
    if ($AfterExit) { $AfterExit.Invoke() }
    if (-not $Line) { return [RestartResult]::Exited }
    if (-not (Wait-ShellForeground)) { return [RestartResult]::ShellNotReading }
    if (-not (Test-PaneOwner)) { return 'PaneMismatch' }
    & $tmux send-keys -t $Pane -l $Line
    if ($LASTEXITCODE) { return [RestartResult]::InputFailed }
    & $tmux send-keys -t $Pane Enter
    if ($LASTEXITCODE) { return [RestartResult]::InputFailed }
    [RestartResult]::Relaunched
}

$line = if ($ExitOnly) { $null } else { Get-RelaunchLine }

# An exit during the requesting tool call would record it as interrupted, so the exit waits for
# that call's process to end; the margin covers the agent recording the result after the exit.
Wait-Process -Id $ToolCallPid -ErrorAction Ignore
Start-Sleep -Milliseconds 500

# Grant-ExtraArgTrust runs as SessionConsole.Restart's afterExit: no host output, no native command.
# A grant that fails still lets the relaunch run; the agent then asks for that trust itself.
$trustItems = if ($Trust) { @(ConvertFrom-WorkerArg $Trust) }
$afterExit = if ($trustItems) {
    [Action] {
        try { Grant-ExtraArgTrust $trustItems }
        catch { Add-Content -LiteralPath $log -Value "$(Get-Date -Format o) $Sdk $SessionId TrustFailed $_" }
    }
}

$result = if ($Pane) { Restart-ThroughTmux $line $afterExit }
else { [SessionConsole]::Restart($AgentPid, $line, $CtrlCPresses, $CtrlCIntervalMs, $afterExit) }
# Only a typed relaunch line consumes the prompt file; on every other outcome nothing will read it.
if ($PromptFile -and $result -ne [RestartResult]::Relaunched) { Remove-Item -LiteralPath $PromptFile -ErrorAction Ignore }
Add-Content -LiteralPath $log -Value "$(Get-Date -Format o) $Sdk $SessionId $result $line"
