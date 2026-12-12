#requires -Version 7.4
# Pass the two parsed RemoteStep payloads, not the transport envelopes.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateCount(2, 2)][object[]]$Snapshots,
    [Parameter(Mandatory)][string]$ExpectedComputer,
    [Parameter(Mandatory)][ValidatePattern('^ai/[\w.-]+$')][string]$ExpectedModel,
    [Parameter(Mandatory)][string]$ExpectedEffort
)
$ErrorActionPreference = 'Stop'
foreach ($sample in $Snapshots) {
    if ($sample.computer -isnot [string] -or $sample.computer -ne $ExpectedComputer) { throw 'wrong-device' }
    if ($sample.gatewayOK -isnot [bool] -or !$sample.gatewayOK) { throw 'gateway-unavailable' }
    if ($sample.gateway -isnot [array]) { throw 'gateway-invalid' }
    if ($sample.gateway.Count -eq 0) { throw 'gateway-empty' }
    $profileData = $sample.dsh
    if ($profileData.localGateway -isnot [bool] -or !$profileData.localGateway -or
        $profileData.api -cne 'openai-responses') { throw 'route-mismatch' }
    $selection = $profileData.selected
    if ($selection -isnot [array] -or $selection.Count -ne 1 -or
        $selection[0].provider -cne 'magpie-responses' -or $selection[0].model -cne $ExpectedModel -or
        $selection[0].effort -cne $ExpectedEffort) { throw 'default-mismatch' }
    $model = @($profileData.models | Where-Object { $_.id -ceq $ExpectedModel })
    $spec = @($sample.spec | Where-Object { $_.id -ceq $ExpectedModel })
    if ($model.Count -ne 1 -or $spec.Count -ne 1 -or
        @($sample.gateway -ceq $ExpectedModel).Count -ne 1) { throw 'catalog-mismatch' }
    if ($model[0].efforts.$ExpectedEffort -cne $ExpectedEffort -or
        $spec[0].reasoning_levels -isnot [array] -or $spec[0].reasoning_levels -cnotcontains $ExpectedEffort) {
        throw 'effort-unsupported'
    }
    foreach ($value in @($model[0].window, $model[0].maxTokens, $spec[0].context_window, $spec[0].max_output_tokens)) {
        if (($value -isnot [long] -and $value -isnot [int]) -or $value -le 0) { throw 'limits-mismatch' }
    }
    if ($model[0].window -gt $spec[0].context_window -or $model[0].maxTokens -gt $spec[0].max_output_tokens) {
        throw 'limits-mismatch'
    }
    $observation = [guid]::Empty
    if ($profileData.hash -isnot [string] -or $profileData.hash -notmatch '^[a-f0-9]{64}$' -or
        $sample.observation -isnot [string] -or ![guid]::TryParseExact($sample.observation, 'D', [ref]$observation)) {
        throw 'invalid-observation'
    }
}
if ($Snapshots[0].observation -eq $Snapshots[1].observation) { throw 'repeated-observation' }
if ($Snapshots[0].dsh.hash -ne $Snapshots[1].dsh.hash) { throw 'profile-drift' }
[pscustomobject]@{
    scope = 'profile-and-gateway'; model = $ExpectedModel; effort = $ExpectedEffort
    sessionVerified = $false; inferenceVerified = $false
}
