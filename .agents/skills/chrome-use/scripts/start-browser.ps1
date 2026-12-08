<#
.SYNOPSIS
Start Chrome or Edge on a dedicated profile with a DevTools port.

.DESCRIPTION
A browser already running on the profile is reused when its mode matches;
otherwise it is closed gracefully and started again in the requested mode.

Defaults for parameters can be set in start-browser.psd1 under the parameter's
name (see start-browser.example.psd1). Parameters given on the command line
override them.

Output:
  stdout  the port the browser serves (it can differ from -Port when the
          profile's browser already runs on another port) and the
          chrome-devtools command that attaches to it
  stderr  the reason, on failure

Exit status:
  0  the browser is running with a DevTools port
  1  failure: another process holds the port, the profile runs without a
     fixed DevTools port, or the browser cannot be found or started

.PARAMETER Browser
Browser to start: Chrome or Edge.
Default: Browser in start-browser.psd1, else the system default browser.

.PARAMETER Mode
How to run the browser. Default: Auto.
  Auto      keep the mode of the browser already running on the profile; else
            Window if a screen is present, else Headless
  Window    normal window
  Headless  no window; viewport is the largest landscape screen, else 1920x1080

.PARAMETER Port
DevTools port. Default: 9222.

.PARAMETER ProfileDir
Profile directory.
Default: ~\.cache\chrome-devtools-mcp\chrome-profile (Chrome) or msedge-profile (Edge).

.PARAMETER Executable
Browser executable. Default: detected.
#>
#Requires -Version 7
[CmdletBinding()]
param(
    [ValidateSet('Chrome', 'Edge')]
    [string]$Browser,

    [ValidateSet('Auto', 'Window', 'Headless')]
    [string]$Mode = 'Auto',

    [ValidateRange(1, 65535)]
    [int]$Port = 9222,

    [string]$ProfileDir,

    [string]$Executable
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$browserConfigurations = @{
    Chrome = @{
        ProgIdPattern = '^Chrome'
        ProfileName = 'chrome-profile'; ExecutableName = 'chrome.exe'; InstallPath = 'Google\Chrome\Application'
        InstallRoots = @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:LocalAppData)
    }
    Edge   = @{
        ProgIdPattern = '^MSEdge'
        ProfileName = 'msedge-profile'; ExecutableName = 'msedge.exe'; InstallPath = 'Microsoft\Edge\Application'
        InstallRoots = @(${env:ProgramFiles(x86)}, $env:ProgramFiles, $env:LocalAppData)
    }
}

$defaultsPath = Join-Path $PSScriptRoot 'start-browser.psd1'

function Import-ParameterDefaults {
    if (-not (Test-Path -LiteralPath $defaultsPath -PathType Leaf)) { return }

    $defaults = Import-PowerShellDataFile -LiteralPath $defaultsPath
    foreach ($name in $defaults.Keys) {
        if (-not $script:MyInvocation.MyCommand.Parameters.ContainsKey($name)) {
            throw "$defaultsPath sets '$name', which is not a parameter of $($script:MyInvocation.MyCommand.Name)."
        }
        if ($script:PSBoundParameters.ContainsKey($name)) { continue }
        # Assigning the parameter variable reruns its validation attributes
        Set-Variable -Name $name -Value $defaults[$name] -Scope Script
    }
}

function Get-SystemDefaultBrowser {
    # The shell API resolves the https handler however the current Windows build stores it
    Add-Type -Namespace Win32 -Name Shlwapi -MemberDefinition @'
[DllImport("shlwapi.dll", CharSet = CharSet.Unicode)]
public static extern int AssocQueryString(int flags, int str, string assoc, string extra, System.Text.StringBuilder outBuf, ref uint outLen);
'@
    $ASSOCF_IS_PROTOCOL = 0x1000
    $ASSOCSTR_PROGID = 20
    $progId = [System.Text.StringBuilder]::new(512)
    [uint32]$capacity = $progId.Capacity
    $null = [Win32.Shlwapi]::AssocQueryString($ASSOCF_IS_PROTOCOL, $ASSOCSTR_PROGID, 'https', $null, $progId, [ref]$capacity)

    $match = $browserConfigurations.Keys | Where-Object { "$progId" -match $browserConfigurations[$_].ProgIdPattern } | Select-Object -First 1
    if (-not $match) {
        throw "The system default browser (ProgId '$progId') is neither Chrome nor Edge. Pass -Browser, or copy start-browser.example.psd1 to $defaultsPath and set Browser there."
    }
    return $match
}

Import-ParameterDefaults
if (-not $Browser) { $Browser = Get-SystemDefaultBrowser }

$configuration = $browserConfigurations[$Browser]
$configuration.Executables = @(
    $Executable
    (Get-Command $configuration.ExecutableName -CommandType Application -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1)
    $configuration.InstallRoots | Where-Object { $_ } | ForEach-Object { Join-Path $_ "$($configuration.InstallPath)\$($configuration.ExecutableName)" }
)

if ([string]::IsNullOrWhiteSpace($ProfileDir)) {
    $profileRoot = Join-Path $HOME '.cache\chrome-devtools-mcp'
    $ProfileDir = Join-Path $profileRoot $configuration.ProfileName
}
$ProfileDir = [System.IO.Path]::GetFullPath($ProfileDir)
$null = New-Item -ItemType Directory -Path $ProfileDir -Force

$resolvedExecutable = $configuration.Executables |
Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } |
Select-Object -First 1
if (-not $resolvedExecutable) {
    throw "$Browser executable not found. Pass -Executable with its full path or add it to PATH."
}
$resolvedExecutable = (Resolve-Path -LiteralPath $resolvedExecutable).Path

function Test-DevToolsEndpoint([int]$DevToolsPort) {
    try {
        return (Invoke-WebRequest "http://127.0.0.1:$DevToolsPort/json/version" -NoProxy -TimeoutSec 2 -SkipHttpErrorCheck).StatusCode -in 200..299
    }
    catch [System.Net.Http.HttpRequestException] { return $false }
    catch [System.Threading.Tasks.TaskCanceledException] { return $false }
}

function Wait-ForDevToolsEndpoint([int]$DevToolsPort) {
    $deadline = (Get-Date).AddSeconds(30)
    while (-not (Test-DevToolsEndpoint $DevToolsPort)) {
        if ((Get-Date) -ge $deadline) {
            throw "The browser did not serve DevTools on port $DevToolsPort within 30 seconds."
        }
        Start-Sleep -Milliseconds 500
    }
}

# The profile's browser process, whatever port it serves: a second browser started on a profile in use only hands off to the first.
function Get-RunningProfile {
    $profileArgument = '--user-data-dir=("?)' + [regex]::Escape($ProfileDir.TrimEnd('\')) + '\\?\1(\s|$)'
    Get-CimInstance Win32_Process -Filter "Name='$($configuration.ExecutableName)'" |
    Where-Object { $_.CommandLine -match $profileArgument -and $_.CommandLine -notmatch '\s--type=' } |
    Select-Object -First 1 |
    ForEach-Object {
        [pscustomobject]@{
            ProcessId = $_.ProcessId
            Mode      = if ($_.CommandLine -match '\s--headless(\s|=|$)') { 'Headless' } else { 'Window' }
            Port      = if ($_.CommandLine -match '--remote-debugging-port=(\d+)' -and [int]$Matches[1] -gt 0) { [int]$Matches[1] }
        }
    }
}

$script:screens = $null
function Get-Screens {
    if ($null -eq $script:screens) {
        Add-Type -Namespace Win32 -Name Dpi -MemberDefinition '[DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(System.IntPtr context);'
        # Per-monitor-v2 awareness makes Screen report physical pixels instead of DPI-scaled ones
        $null = [Win32.Dpi]::SetProcessDpiAwarenessContext([IntPtr]::new(-4))
        Add-Type -AssemblyName System.Windows.Forms
        $script:screens = @([System.Windows.Forms.Screen]::AllScreens | ForEach-Object { $_.Bounds })
    }
    return $script:screens
}

function Get-HeadlessWindowSize {
    $screens = @(Get-Screens)
    if (-not $screens) { return '1920,1080' }
    $largest = $screens | Sort-Object { $_.Width -ge $_.Height }, { $_.Width * $_.Height } -Descending | Select-Object -First 1
    return '{0},{1}' -f [Math]::Max($largest.Width, $largest.Height), [Math]::Min($largest.Width, $largest.Height)
}

function Resolve-Mode($running) {
    if ($Mode -ne 'Auto') { return $Mode }
    if ($running) { return $running.Mode }
    if ([Environment]::UserInteractive -and @(Get-Screens).Count -gt 0) { return 'Window' }
    return 'Headless'
}

function Assert-PortAvailable($running) {
    $listener = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $listener) { return }
    if ($running -and $listener.OwningProcess -eq $running.ProcessId) { return }
    throw "Port $Port is held by another process or browser profile. Choose another -Port."
}

function Stop-RunningProfile($running) {
    $version = Invoke-RestMethod "http://127.0.0.1:$($running.Port)/json/version" -NoProxy
    $none = [Threading.CancellationToken]::None
    $socket = [System.Net.WebSockets.ClientWebSocket]::new()
    $socket.ConnectAsync([uri]$version.webSocketDebuggerUrl, $none).GetAwaiter().GetResult() | Out-Null
    $message = [Text.Encoding]::UTF8.GetBytes('{"id":1,"method":"Browser.close"}')
    $socket.SendAsync([ArraySegment[byte]]::new($message), 'Text', $true, $none).GetAwaiter().GetResult() | Out-Null
    # Disposing before the reply arrives can drop the request, leaving the browser running.
    $socket.ReceiveAsync([ArraySegment[byte]]::new([byte[]]::new(4096)), $none).GetAwaiter().GetResult() | Out-Null
    $socket.Dispose()

    $deadline = (Get-Date).AddSeconds(30)
    while ($remaining = Get-RunningProfile) {
        if ((Get-Date) -ge $deadline) {
            throw "$Browser (PID $($remaining.ProcessId)) did not exit within 30 seconds of a graceful close request."
        }
        Start-Sleep -Milliseconds 500
    }
}

function Start-Profile([string]$LaunchMode) {
    $arguments = @("--remote-debugging-port=$Port", "--user-data-dir=`"$ProfileDir`"")
    if ($LaunchMode -eq 'Headless') {
        $arguments += '--headless=new', "--window-size=$(Get-HeadlessWindowSize)"
    }
    Start-Process -FilePath $resolvedExecutable -ArgumentList $arguments | Out-Null
}

function Write-Report([int]$DevToolsPort, [string]$ReportedMode) {
    "$Browser is serving DevTools on port $DevToolsPort for $ProfileDir ($($ReportedMode.ToLower()))"
    "Next: chrome-devtools start --browserUrl http://127.0.0.1:$DevToolsPort"
}

$running = Get-RunningProfile
if ($running -and -not $running.Port) {
    throw "$Browser is already running on $ProfileDir without a fixed DevTools port, so it can be neither reused nor closed gracefully. Close it and run this launcher again."
}

$resolvedMode = Resolve-Mode $running
if ($running -and $running.Mode -eq $resolvedMode) {
    Wait-ForDevToolsEndpoint $running.Port
    Write-Report $running.Port $resolvedMode
    exit 0
}

Assert-PortAvailable $running
if ($running) { Stop-RunningProfile $running }
Start-Profile $resolvedMode
Wait-ForDevToolsEndpoint $Port
Write-Report $Port $resolvedMode
