#Requires -Version 7.5
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Get-AntigravityCustomizationStatus.ps1')

function Assert-Equal($Expected, $Actual, [string]$Check) {
    if ($Expected -cne $Actual) { throw "Antigravity customization fixture: $Check" }
}

function New-View([string]$Name, [string]$Role, [string]$Value, [bool]$GlobalSkillRow = $false) {
    [pscustomobject]@{name=$Name; role=$Role; value=$Value; globalSkillRow=$GlobalSkillRow}
}

$config = 'C:\Fixture User\.gemini\config'
$published = @('alpha', 'beta')
$view = @(
    (New-View 'Search plugins...' 'Edit' ''),
    (New-View 'Filter skills and rules: All' 'Button'),
    (New-View 'Skills and Rules 4' 'Button'),
    (New-View "Global: Installed in $config\AGENTS.md" 'Group'),
    (New-View "Global: Installed in $config\skills" 'Group'),
    (New-View "Global: Installed in $config\skills" 'Group'),
    (New-View '/alpha' 'Text' -GlobalSkillRow $true),
    (New-View 'beta 的更多操作' 'Button' -GlobalSkillRow $true),
    (New-View 'built-in' 'Text'),
    (New-View 'MCP Servers 1' 'Button'),
    (New-View 'magpie' 'Text'),
    (New-View '47 tools enabled' 'Button'),
    (New-View 'private-unrelated-window-content' 'Text')
)

$report = Get-AntigravityInstalledReadback -Nodes $view -ConfigDirectory $config -ExpectedSkills $published
Assert-Equal 'verified' $report.status 'all three surfaces verified'
Assert-Equal 2 $report.skills.matched 'match exact managed names, not the heading total'
Assert-Equal 47 $report.mcp.toolsEnabled 'confirmed tool count'
if (($report | ConvertTo-Json -Depth 5) -match 'private-unrelated-window-content|<test-secret>') {
    throw 'Unrelated UI content appeared in the receipt.'
}

$view[0].value = '<test-secret>'
$report = Get-AntigravityInstalledReadback -Nodes $view -ConfigDirectory $config -ExpectedSkills $published
Assert-Equal 'search-filter-active' $report.reason 'a filtered or stale inventory is not an acceptance check'
Assert-Equal $null $report.skills 'filter branch reports no misleading skill count'
if (($report | ConvertTo-Json -Depth 5) -match '<test-secret>') { throw 'Search value appeared in the receipt.' }

$view[0].value = ' '
$view[1].name = 'Filter skills and rules: Rules'
$report = Get-AntigravityInstalledReadback -Nodes $view -ConfigDirectory $config -ExpectedSkills $published
Assert-Equal 'skill-filter-not-all' $report.reason 'the scope filter is independent of search'

$view[1].name = 'Filter skills and rules: All'
$view[2].name = '技能与规则 4'
$view[11].name = '0 tools enabled'
$report = Get-AntigravityInstalledReadback -Nodes $view -ConfigDirectory $config -ExpectedSkills $published
Assert-Equal 'magpie-tools-unverified' $report.reason 'listed server with zero enabled tools is not sufficient'

$view[11].name = '47 tools enabled'
$view[9].name = 'MCP Servers 2'
$report = Get-AntigravityInstalledReadback -Nodes $view -ConfigDirectory $config -ExpectedSkills $published
Assert-Equal 'magpie-tools-unverified' $report.reason 'an unbound tool count must not be attributed to Magpie'
$view[9].name = 'MCP 服务器 1'
$view[7].name = '/beta-other'
$view += New-View 'See 1 more skills and rules' 'Button'
$report = Get-AntigravityInstalledReadback -Nodes $view -ConfigDirectory $config -ExpectedSkills $published
Assert-Equal 'skill-list-not-expanded' $report.reason 'a partial list is not an acceptance check'

$view = @($view | Where-Object name -ne 'See 1 more skills and rules')
$report = Get-AntigravityInstalledReadback -Nodes $view -ConfigDirectory $config -ExpectedSkills $published
Assert-Equal 'managed-skills-unverified' $report.reason 'prefix match cannot accept a different skill'

$view[7].name = '/beta'
$view[7].globalSkillRow = $false
$view += New-View '/gamma' 'Text' -GlobalSkillRow $true
$report = Get-AntigravityInstalledReadback -Nodes $view -ConfigDirectory $config -ExpectedSkills $published
Assert-Equal 'managed-skills-unverified' $report.reason 'a workspace skill cannot borrow another skill''s global location'
$view[7].globalSkillRow = $true
$withoutFilterLabel = @($view | Where-Object name -ne 'Filter skills and rules: All')
$report = Get-AntigravityInstalledReadback -Nodes $withoutFilterLabel -ConfigDirectory $config -ExpectedSkills $published
Assert-Equal 'verified' $report.status 'all exact items prove coverage when the filter control has no accessible label'
$report = Get-AntigravityInstalledReadback -Nodes $withoutFilterLabel -ConfigDirectory $config -ExpectedSkills @('alpha','beta','missing-skill')
Assert-Equal 'skill-filter-unverified' $report.reason 'an unknown scope with partial skill evidence cannot be interpreted'
Assert-Equal $null $report.skills 'unknown scope must not report a misleading count'
$view[3].name = 'Global: Installed in C:\Another User\.gemini\config\AGENTS.md'
$report = Get-AntigravityInstalledReadback -Nodes $view -ConfigDirectory $config -ExpectedSkills $published
Assert-Equal 'shared-rule-unverified' $report.reason 'a different scope cannot substitute for the configured rule'
Add-Type -AssemblyName UIAutomationTypes
function New-CachedElement([string]$Name, $Type, [object[]]$Children = @()) {
    [pscustomobject]@{Cached=[pscustomobject]@{Name=$Name; ControlType=$Type}; CachedChildren=$Children}
}
$group = [Windows.Automation.ControlType]::Group
$button = [Windows.Automation.ControlType]::Button
$scope = New-CachedElement "Global: Installed in $config\skills" $group
$detail = New-CachedElement 'alpha' $button @($scope)
$action = New-CachedElement 'alpha 的更多操作' $button
$actions = New-CachedElement '' $group @($action)
Assert-Equal $true (Test-AntigravityGlobalSkillCard @($detail,$actions) $scope.Cached.Name) 'scope badge and named action in sibling branches of one card'
$neighbor = New-CachedElement '' $group @($detail)
Assert-Equal $false (Test-AntigravityGlobalSkillCard @($neighbor,$actions) $scope.Cached.Name) 'a neighboring card cannot lend its scope badge'

$view[3].name = "Global: Installed in $config\AGENTS.md"
function Read-AntigravityInstalledView([IntPtr]$Window, [int]$ProcessId, [string]$ConfigDirectory) {
    if ($ProcessId -ne 123 -or $ConfigDirectory -ne $config) { throw 'UI read lost its process or configuration binding.' }
    if ($Window -in 20, 30) { $view }
    else { New-View 'Tooltip' 'Text' }
}
$report = Get-AntigravityInstalledWindowReport -Windows @(10,20) -ProcessId 123 -ConfigDirectory $config -ExpectedSkills $published
Assert-Equal 'verified' $report.status 'select the Installed page when a tooltip appears first'
$report = Get-AntigravityInstalledWindowReport -Windows @(10) -ProcessId 123 -ConfigDirectory $config -ExpectedSkills $published
Assert-Equal 'installed-view-unavailable' $report.reason 'a tooltip alone cannot verify the page'
$report = Get-AntigravityInstalledWindowReport -Windows @(20,30) -ProcessId 123 -ConfigDirectory $config -ExpectedSkills $published
Assert-Equal 'installed-view-ambiguous' $report.reason 'refuse to choose between two Installed pages'

function New-LanguageElement([string]$Name, $Type = $button, [bool]$Offscreen = $false) {
    [pscustomobject]@{Cached=[pscustomobject]@{Name=$Name; ControlType=$Type; IsOffscreen=$Offscreen}}
}
$zh = @('设置','项目','新建对话','插件','自动化','搜索对话','添加上下文' | ForEach-Object { New-LanguageElement $_ })
$en = @('Settings','Projects','New Conversation','Plugins','Automations','Search Conversations','Add Context' | ForEach-Object { New-LanguageElement $_ })
$noise = @(
    (New-LanguageElement 'Settings' ([Windows.Automation.ControlType]::Text)),
    (New-LanguageElement 'Projects' -Offscreen $true),
    (New-LanguageElement 'plugins'),
    (New-LanguageElement 'Settings private-unrelated-window-content')
)
$report = Get-AntigravityLanguageReadback ($zh + $noise)
Assert-Equal 'verified' $report.status 'only visible buttons count toward Chinese acceptance'
Assert-Equal 'zh-CN' $report.language 'Chinese main view'
if (($report | ConvertTo-Json) -match 'private-unrelated-window-content') { throw 'Unrelated button name appeared in the receipt.' }
$report = Get-AntigravityLanguageReadback $en
Assert-Equal 'not-verified' $report.status 'English cannot pass Chinese acceptance'
Assert-Equal 'en' $report.language 'English main view'
Assert-Equal 'english-ui' $report.reason 'English readback is conclusive'
foreach ($other in $en) {
    $report = Get-AntigravityLanguageReadback ($zh + $other)
    Assert-Equal 'not-verified' $report.status 'any visible English marker contradicts Chinese acceptance'
    Assert-Equal 'mixed' $report.language 'mixed controls'
    Assert-Equal 'mixed-ui' $report.reason 'mixed readback is not a pure English UI'
}
foreach ($other in $zh) {
    Assert-Equal 'mixed' (Get-AntigravityLanguageReadback ($en + $other)).language 'any Chinese marker contradicts pure English'
}
$report = Get-AntigravityLanguageReadback ($noise + $zh[0] + $zh[0] + $zh[2])
Assert-Equal 'language-inconclusive' $report.reason 'duplicate or secondary controls cannot replace Projects'
Assert-Equal 'unknown' $report.language 'not enough main view evidence'
Assert-Equal 'language-inconclusive' (Get-AntigravityLanguageReadback @()).reason 'an empty automation tree is not conclusive'

& {
    $frame = [pscustomobject]@{Handle=[IntPtr]20; Stable=$true}
    $frame | Add-Member ScriptMethod Matches { param($Other) $this.Stable -and $this.Handle -eq $Other.Handle }
    $frames = @($frame)
    function Find-AntigravityMainFrame([int]$ProcessId) {
        Assert-Equal 123 $ProcessId 'frame must be bound to the verified process'
        $frames
    }
    function Read-AntigravityLanguageView([IntPtr]$Window, [int]$ProcessId) {
        Assert-Equal 123 $ProcessId 'automation must be bound to the verified process'
        Assert-Equal 20 $Window.ToInt32() 'use the native desktop frame'
        $zh
    }
    Assert-Equal 'verified' (Get-AntigravityLanguageWindowReport 123).status 'one stable main frame'
    $frame.Stable = $false
    Assert-Equal 'desktop-window-unavailable' (Get-AntigravityLanguageWindowReport 123).reason 'do not accept a replaced window'
    $frames = @($frame, $frame)
    Assert-Equal 'desktop-window-ambiguous' (Get-AntigravityLanguageWindowReport 123).reason 'never pool buttons across windows'
    $frames = @()
    Assert-Equal 'desktop-window-unavailable' (Get-AntigravityLanguageWindowReport 123).reason 'a process without a frame is not proof'
}

# Exercise the script entry point without a desktop process or user configuration.
& {
    function Get-CimInstance {
        [CmdletBinding()]
        param($ClassName, $Filter, $Property)
        if ($queryFailure) { throw 'private-unrelated-window-content' }
        if ($starting -and !$poll.Retried) { return }
        foreach ($number in $processIds) {
            [pscustomobject]@{ProcessId=$number; ParentProcessId=4000; SessionId=7; CreationDate=$created;
                ExecutablePath=$appPath; CommandLine=('"{0}"' -f $appPath)}
        }
    }
    function Get-Process($Id) {
        [pscustomobject]@{Id=$Id; SessionId=7; Path=$appPath; StartTime=$created; MainWindowHandle=$handle; HasExited=$false}
    }
    $appPath = 'D:\Apps\Google.Antigravity\Antigravity.exe'
    $created = [datetime]::UtcNow
    $queryFailure = $false
    $starting = $false
    $processIds = @()
    $diagnostic = Join-Path $PSScriptRoot 'Get-AntigravityCustomizationStatus.ps1'
    $report = & $diagnostic -LanguageOnly | ConvertFrom-Json
    Assert-Equal 1 $LASTEXITCODE 'unverified language is not a successful acceptance check'
    Assert-Equal 'not-verified' $report.status 'no desktop process'
    Assert-Equal 'desktop-not-running' $report.reason 'not started is not an automation failure'
    Assert-Equal 'unknown' $report.language 'absence says nothing about language'
    $processIds = @(4101)
    $handle = 0
    $report = & $diagnostic -LanguageOnly | ConvertFrom-Json
    Assert-Equal 'desktop-window-unavailable' $report.reason 'a starting process is not a missing process'
    $processIds = @(4101,4102)
    $handle = 100
    $report = & $diagnostic -LanguageOnly | ConvertFrom-Json
    Assert-Equal 'desktop-window-ambiguous' $report.reason 'never select one of two desktop processes'
    $report = & $diagnostic | ConvertFrom-Json
    Assert-Equal 'desktop-window-unavailable' $report.reason 'the default customization contract is unchanged'

    $poll = @{Retried=$false}
    function Start-Sleep([int]$Milliseconds) {
        if ($Milliseconds -le 0 -or $Milliseconds -gt 1000 -or $poll.Retried) { throw 'Unexpected retry.' }
        $poll.Retried = $true
    }
    $starting = $true
    $report = & $diagnostic -LanguageOnly -WaitSeconds 1 | ConvertFrom-Json
    Assert-Equal 'desktop-window-ambiguous' $report.reason 'recheck after launch and stop immediately at ambiguity'
    $rejected = $false
    try { & $diagnostic -LanguageOnly -WaitSeconds 11 }
    catch [Management.Automation.ParameterBindingException] { $rejected = $true }
    Assert-Equal $true $rejected 'reject startup waits beyond ten seconds'
    $queryFailure = $true
    $receipt = & $diagnostic -LanguageOnly *>&1
    Assert-Equal 1 $LASTEXITCODE 'an identity failure cannot pass acceptance'
    if ($receipt -match 'private-unrelated-window-content') { throw 'Raw error escaped the language check.' }
    Assert-Equal 'client-readback-unavailable' ($receipt | ConvertFrom-Json).reason 'an identity query failure is not a stopped desktop'
}
Write-Output 'PASS AntigravityCustomizationStatus'
exit 0
