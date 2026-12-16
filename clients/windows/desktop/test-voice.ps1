$ErrorActionPreference = 'Stop'
Add-Type -Path (Join-Path $PSScriptRoot 'VoiceRequest.cs')

function Test-VoiceSubmission([bool]$enabled, [string]$initial, [string]$words,
                              [string]$current, [bool]$released, [bool]$expected) {
    $request = [Freefall.VoiceRequest]::new($enabled, $initial)
    $request.Append($words)
    if ($request.CanSubmit($current, $released) -ne $expected) {
        throw "Unexpected voice submission decision"
    }
}
Test-VoiceSubmission $true '' 'go' 'go' $true $true
Test-VoiceSubmission $false '' 'go' 'go' $true $false
Test-VoiceSubmission $true 'draft' 'go' 'go' $true $false
Test-VoiceSubmission $true '' 'go' 'edited' $true $false
Test-VoiceSubmission $true '' '' '' $true $false
Test-VoiceSubmission $true '' 'go' 'go' $false $false
$multiple = [Freefall.VoiceRequest]::new($true, '')
$multiple.Append('first')
$multiple.Append('second')
if (-not $multiple.CanSubmit('firstsecond', $true)) { throw 'Lost a phrase' }
$partial = [Freefall.VoiceRequest]::new($true, '')
$partial.Preview = 'earlier'
$partial.Preview = 'revised'
if ($partial.CanSubmit('revised', $true)) { throw 'Sent interim speech' }
$partial.Append('final')
if ($partial.Preview -or -not $partial.CanSubmit('final', $true)) { throw 'Preview leaked into final' }
$partial.Preview = 'unfinished'
if ($partial.CanSubmit('final', $true)) { throw 'Submitted a truncated request' }
$partial.Reject()
$partial.Append('next')
if ($partial.Preview -or $partial.CanSubmit('finalnext', $true)) { throw 'Silently lost a rejected phrase' }
Write-Output 'Voice policy passed'
