param([string]$OutputDirectory = (Join-Path $PSScriptRoot '..\..\..\build'))
$ErrorActionPreference = 'Stop'
$framework = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$speech = Get-ChildItem "$env:WINDIR\Microsoft.NET\assembly\GAC_MSIL\System.Speech" -Filter System.Speech.dll -Recurse | Select-Object -First 1
if (-not $speech) { throw 'System.Speech (.NET Framework 4) is required.' }
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
$exe = Join-Path $OutputDirectory 'Freefall.exe'
$sources = (Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.cs').FullName
& "$framework\csc.exe" /nologo /target:winexe /platform:x64 /optimize+ /warnaserror /codepage:65001 "/out:$exe" `
    "/win32icon:$PSScriptRoot\Freefall.ico" `
    "/resource:$PSScriptRoot\Update.xaml,Update.xaml" `
    "/lib:$framework\WPF" /r:PresentationFramework.dll,PresentationCore.dll,WindowsBase.dll,System.Xaml.dll,UIAutomationClient.dll,UIAutomationTypes.dll `
    /r:System.Web.Extensions.dll,System.Windows.Forms.dll,System.Drawing.dll "/r:$($speech.FullName)" `
    "/resource:$PSScriptRoot\Theme.xaml,Theme.xaml" "/resource:$PSScriptRoot\Setup.xaml,Setup.xaml" "/resource:$PSScriptRoot\Settings.xaml,Settings.xaml" "/resource:$PSScriptRoot\Library.xaml,Library.xaml" "/resource:$PSScriptRoot\Panel.xaml,Panel.xaml" "/resource:$PSScriptRoot\Buddy.xaml,Buddy.xaml" $sources
if ($LASTEXITCODE -ne 0) { throw 'Desktop compilation failed' }
Write-Output $exe
