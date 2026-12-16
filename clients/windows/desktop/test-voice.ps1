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
Write-Output 'Voice policy passed'
