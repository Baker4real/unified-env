#requires -Version 7.4
$ErrorActionPreference = 'Stop'
$root = Join-Path $PSScriptRoot '../managed/host-diagnostics'
$check = Join-Path $root 'Confirm-OfficeDshModel.ps1'
$expected = @{ ExpectedComputer = 'office-fixture'; ExpectedModel = 'ai/next'; ExpectedEffort = 'high' }
$sample = @{
    computer = 'office-fixture'; observation = '00112233-4455-6677-8899-aabbccddeeff'
    dsh = @{
        selected = @(@{ provider = 'magpie-responses'; model = 'ai/next'; effort = 'high' })
        localGateway = $true; api = 'openai-responses'; hash = 'a' * 64
        models = @(@{ id = 'ai/next'; efforts = @{ high = 'high' }; window = 200000; maxTokens = 50000 })
    }
    gatewayOK = $true; gateway = @()
    spec = @(@{ id = 'ai/next'; reasoning_levels = @('high'); context_window = 200000; max_output_tokens = 64000 })
}

function Assert-Rejected($First, $Second, [string]$Reason) {
    try { & $check @expected -Snapshots @($First, $Second) | Out-Null }
    catch {
        if ($_.Exception.Message -ne $Reason) { throw }
        return
    }
    throw "Unexpected pass: $Reason"
}

Assert-Rejected $sample $sample 'gateway-empty'
$sample.gateway = @('ai/next')
$second = $sample | ConvertTo-Json -Depth 8 | ConvertFrom-Json
$second.observation = 'fe012345-1234-1234-1234-123456789012'
$second.dsh.selected[0].model = 'ai/old'
Assert-Rejected $sample $second 'default-mismatch'
$second.dsh.selected[0].model = 'ai/next'
$second.dsh.selected[0].effort = 'low'
Assert-Rejected $sample $second 'default-mismatch'
$second.dsh.selected[0].effort = 'high'
Assert-Rejected $sample $sample 'repeated-observation'
$second.dsh.hash = 'b' * 64
Assert-Rejected $sample $second 'profile-drift'
$second.dsh.hash = $sample.dsh.hash
$second.observation = 'invalid'
Assert-Rejected $sample $second 'invalid-observation'
$second.observation = 'fe012345-1234-1234-1234-123456789012'
$report = & $check @expected -Snapshots @($sample, $second)
if ($report.scope -cne 'profile-and-gateway' -or $report.model -cne 'ai/next' -or
    $report.effort -cne 'high' -or $report.sessionVerified -ne $false -or $report.inferenceVerified -ne $false) {
    throw 'A pair of snapshots proves only configuration and gateway presence'
}
$second.dsh.models[0].maxTokens = 65000
Assert-Rejected $sample $second 'limits-mismatch'
$second.dsh.models[0].maxTokens = 50000
$second.spec[0].reasoning_levels = @('low')
Assert-Rejected $sample $second 'effort-unsupported'
$second.spec[0].reasoning_levels = @('high')
$second.gateway = @('ai/next', 'ai/next')
Assert-Rejected $sample $second 'catalog-mismatch'
$second.gatewayOK = $false
Assert-Rejected $sample $second 'gateway-unavailable'
$second.computer = 'other'
Assert-Rejected $sample $second 'wrong-device'

# No SSH or vendor access from CI. A local launch must stop at the target check.
$probe = Join-Path $root 'Get-OfficeDshModel.ps1'
$originalTarget = $env:CODEX_REMOTE_EXECUTION_TARGET
try {
    $env:CODEX_REMOTE_EXECUTION_TARGET = 'study'
    & $probe
    throw 'Probe accepted a different device'
} catch {
    if ($_.Exception.Message -ne 'Remote execution context required: office') { throw }
} finally { $env:CODEX_REMOTE_EXECUTION_TARGET = $originalTarget }
if ([IO.File]::ReadAllText($probe) -match '(?i)provider\s+models|magpie\.(exe|com)') {
    throw 'Read-only inventory must not fetch the vendor catalog'
}
