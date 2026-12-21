#Requires -Version 7.0

[CmdletBinding()]
param(
    [Parameter()]
    [ValidateSet("agent", "claude", "codex", "github", "copilot")]
    [string]$Agent = "agent",
    [Parameter()]
    [ValidateSet(".agents", ".claude", ".codex", ".github", ".copilot")]
    $AgentDirName = $null,
    [Parameter()]
    [ValidateNotNullOrEmpty()]
    [string]$TargetRoot = $HOME,
    # Entries to switch, e.g. @{ "skills/chrome-use" = "on"; "agents/foo" = "off" }; unlisted entries stay as they are
    [Parameter()]
    [hashtable]$Pick,
    [Parameter()]
    [switch]$List
)
class AgentProfile {
    [string]$AgentName
    [string]$SkillsTargetDir
    [string]$AgentsTargetDir
    [string]$InstructionsTargetDir
}

$general_agent = [AgentProfile] @{
    AgentName             = "agent"
    SkillsTargetDir       = Join-Path -Path ($AgentDirName ?? ".agents") -ChildPath "skills"
    AgentsTargetDir       = Join-Path -Path ($AgentDirName ?? ".agents") -ChildPath "agents"
    InstructionsTargetDir = Join-Path -Path ($AgentDirName ?? ".agents") -ChildPath "instructions"
}
$claude_agent = [AgentProfile] @{
    AgentName             = "claude"
    SkillsTargetDir       = Join-Path -Path ($AgentDirName ?? ".claude") -ChildPath "skills"
    AgentsTargetDir       = Join-Path -Path ($AgentDirName ?? ".claude") -ChildPath "agents"
    InstructionsTargetDir = Join-Path -Path ($AgentDirName ?? ".claude") -ChildPath "rules"
}
$codex_agent = [AgentProfile] @{
    AgentName             = "codex"
    SkillsTargetDir       = Join-Path -Path ($AgentDirName ?? ".agents") -ChildPath "skills"
    AgentsTargetDir       = Join-Path -Path ($AgentDirName ?? ".agents") -ChildPath "agents"
    InstructionsTargetDir = Join-Path -Path ($AgentDirName ?? ".agents") -ChildPath "instructions"
}
$github_agent = [AgentProfile] @{
    AgentName             = "github"
    SkillsTargetDir       = Join-Path -Path ($AgentDirName ?? ".github") -ChildPath "skills"
    AgentsTargetDir       = Join-Path -Path ($AgentDirName ?? ".github") -ChildPath "agents"
    InstructionsTargetDir = Join-Path -Path ($AgentDirName ?? ".github") -ChildPath "instructions"
}
$copilot_agent = [AgentProfile] @{
    AgentName             = "copilot"
    SkillsTargetDir       = Join-Path -Path ".agents" -ChildPath "skills"
    AgentsTargetDir       = Join-Path -Path ($AgentDirName ?? ".copilot") -ChildPath "agents"
    InstructionsTargetDir = Join-Path -Path ($AgentDirName ?? ".copilot") -ChildPath "instructions"
}

$selected_agent_profile = switch ($Agent) {
    "agent" { $general_agent }
    "claude" { $claude_agent }
    "codex" { $codex_agent }
    "github" { $github_agent }
    "copilot" { $copilot_agent }
}


$ErrorActionPreference = "Stop"

$target_root = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($TargetRoot)
$target_root_item = Get-Item -LiteralPath $target_root -Force -ErrorAction SilentlyContinue
if ($target_root_item -and (-not $target_root_item.PSIsContainer -or -not (Test-Path -LiteralPath $target_root -PathType Container))) {
    throw "TargetRoot exists and is not a directory: $target_root"
}

$REPO_DIR = (Get-Item -Path $PSScriptRoot).Parent.FullName
$SOURCE_DIR = Join-Path -Path $REPO_DIR -ChildPath ".agents"

# Kind, Suffix and Directory define which source entries are pickable: "<Kind>/<entry name minus Suffix>"
$entry_specs = @(
    [pscustomobject]@{
        Kind      = "skills"
        Suffix    = ""
        Directory = $true
        Source    = Join-Path -Path $SOURCE_DIR -ChildPath "skills"
        Target    = Join-Path -Path $target_root -ChildPath $selected_agent_profile.SkillsTargetDir
    }
    [pscustomobject]@{
        Kind      = "agents"
        Suffix    = ".agent.md"
        Directory = $false
        Source    = Join-Path -Path $SOURCE_DIR -ChildPath "agents"
        Target    = Join-Path -Path $target_root -ChildPath $selected_agent_profile.AgentsTargetDir
    }
    [pscustomobject]@{
        Kind      = "instructions"
        Suffix    = ".instructions.md"
        Directory = $false
        Source    = Join-Path -Path $SOURCE_DIR -ChildPath "instructions"
        Target    = Join-Path -Path $target_root -ChildPath $selected_agent_profile.InstructionsTargetDir
    }
)

function Remove-DanglingLinks {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory = $true)]
        [pscustomobject]$entry_spec
    )
    if (-not (Test-Path -Path $entry_spec.Target)) { return }

    # Other repos link into the same directory; only links into this repo are ours to remove
    $ownedPrefix = $entry_spec.Source + [IO.Path]::DirectorySeparatorChar
    $ownedLinks = Get-ChildItem -Path $entry_spec.Target -Force |
        Where-Object { $_.LinkType -eq "SymbolicLink" -and $_.LinkTarget.StartsWith($ownedPrefix, [StringComparison]::OrdinalIgnoreCase) }
    foreach ($link in $ownedLinks) {
        if (Test-Path -LiteralPath $link.LinkTarget) { continue }
        Write-Host "Removing dangling symlink: $($link.FullName) -> $($link.LinkTarget)" -ForegroundColor Yellow
        Remove-Item -LiteralPath $link.FullName
    }
}

function Test-DeveloperModeOff {
    $isElevated = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($isElevated) { return $false }
    $devMode = Get-ItemProperty -LiteralPath "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock" -Name AllowDevelopmentWithoutDevLicense -ErrorAction SilentlyContinue
    return -not ($devMode -and $devMode.AllowDevelopmentWithoutDevLicense -eq 1)
}

function Get-LinkState {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory = $true)]
        [string]$LinkPath,
        [Parameter(Mandatory = $true)]
        [IO.FileSystemInfo]$Entry
    )
    # -Force also finds broken links, which Test-Path reports as missing
    $existing = Get-Item -LiteralPath $LinkPath -Force -ErrorAction SilentlyContinue
    if (-not $existing) { return "off" }
    if ($existing.LinkType -eq "SymbolicLink" -and $existing.Target -contains $Entry.FullName) { return "on" }
    return "blocked"
}

function Add-EntryLink {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory = $true)]
        [string]$LinkPath,
        [Parameter(Mandatory = $true)]
        [IO.FileSystemInfo]$Entry
    )
    switch (Get-LinkState -LinkPath $LinkPath -Entry $Entry) {
        "on" { Write-Host "Already linked: $LinkPath" -ForegroundColor Yellow; return }
        "blocked" { Write-Warning "Skipped, path exists and is not a link to $($Entry.FullName): $LinkPath"; return }
    }
    Write-Host "Creating symlink: $LinkPath -> $($Entry.FullName)"
    try {
        New-Item -ItemType SymbolicLink -Path $LinkPath -Target $Entry.FullName | Out-Null
    }
    catch {
        if (-not (Test-DeveloperModeOff)) { throw }
        [Console]::Error.WriteLine('Switch to enable "Developer Mode", then run this script again.')
        Start-Process ms-settings:developers
        throw
    }
}

function Remove-EntryLink {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory = $true)]
        [string]$LinkPath,
        [Parameter(Mandatory = $true)]
        [IO.FileSystemInfo]$Entry
    )
    switch (Get-LinkState -LinkPath $LinkPath -Entry $Entry) {
        "off" { Write-Host "Not linked: $LinkPath" -ForegroundColor Yellow }
        "blocked" { Write-Warning "Skipped, path exists and is not a link to $($Entry.FullName): $LinkPath" }
        "on" {
            Write-Host "Removing symlink: $LinkPath"
            Remove-Item -LiteralPath $LinkPath
        }
    }
}

function Add-AgentEntries {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory = $true)]
        [pscustomobject]$entry_spec
    )
    if (-not (Test-Path -Path $entry_spec.Source)) { return }

    New-Item -ItemType Directory -Path $entry_spec.Target -Force | Out-Null

    foreach ($entry in Get-ChildItem -Path $entry_spec.Source) {
        Add-EntryLink -LinkPath (Join-Path -Path $entry_spec.Target -ChildPath $entry.Name) -Entry $entry
    }
}

# Pickable entries of every spec, ordered by key
function Get-PickableItems {
    foreach ($entry_spec in $entry_specs | Sort-Object -Property Kind) {
        if (-not (Test-Path -Path $entry_spec.Source)) { continue }
        foreach ($entry in Get-ChildItem -Path $entry_spec.Source | Sort-Object -Property Name) {
            if ($entry.PSIsContainer -ne $entry_spec.Directory) { continue }
            if (-not $entry.Name.EndsWith($entry_spec.Suffix, [StringComparison]::Ordinal)) { continue }
            if ($entry.Name.Length -eq $entry_spec.Suffix.Length) { continue }
            [pscustomobject]@{
                Key      = "$($entry_spec.Kind)/$($entry.Name.Substring(0, $entry.Name.Length - $entry_spec.Suffix.Length))"
                Entry    = $entry
                LinkPath = Join-Path -Path $entry_spec.Target -ChildPath $entry.Name
            }
        }
    }
}

function Assert-ValidPick {
    [CmdletBinding()]
    param (
        [Parameter(Mandatory = $true)]
        [hashtable]$Pick,
        [Parameter(Mandatory = $true)]
        [AllowEmptyCollection()]
        [object[]]$Items
    )
    foreach ($key in $Pick.Keys | Sort-Object) {
        if ($key -cnotin $Items.Key) { throw "Unknown key in -Pick: $key" }
        if ($Pick[$key] -cnotin @("on", "off")) { throw "Invalid value for ${key} in -Pick: $($Pick[$key]) (expected on or off)" }
    }
}

if ($List -and $PSBoundParameters.ContainsKey("Pick")) { throw "-List and -Pick cannot be used together." }

if ($List) {
    foreach ($item in Get-PickableItems) {
        switch (Get-LinkState -LinkPath $item.LinkPath -Entry $item.Entry) {
            "on" { "$($item.Key): on" }
            "off" { "$($item.Key): off" }
            "blocked" { "$($item.Key): off (attention: $($item.LinkPath) exists and is not a link to $($item.Entry.FullName))" }
        }
    }
}
elseif ($PSBoundParameters.ContainsKey("Pick")) {
    $items = @(Get-PickableItems)
    # Validating everything first keeps a bad key from leaving the pick half applied
    Assert-ValidPick -Pick $Pick -Items $items
    foreach ($item in $items | Where-Object { $Pick.ContainsKey($_.Key) }) {
        if ($Pick[$item.Key] -ceq "on") {
            New-Item -ItemType Directory -Path (Split-Path -Path $item.LinkPath -Parent) -Force | Out-Null
            Add-EntryLink -LinkPath $item.LinkPath -Entry $item.Entry
        }
        else {
            Remove-EntryLink -LinkPath $item.LinkPath -Entry $item.Entry
        }
    }
}
else {
    # Links every source entry, including names that -List and -Pick do not cover
    foreach ($entry_spec in $entry_specs) {
        # Removing first frees names that a moved entry's new link would otherwise collide with
        Remove-DanglingLinks -entry_spec $entry_spec
        Add-AgentEntries -entry_spec $entry_spec
    }
}
