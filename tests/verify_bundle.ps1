# Run only StandaloneBundle.Prepare from a locally built launcher in an isolated folder.
param([Parameter(Mandatory=$true)][string]$Exe,
      [Parameter(Mandatory=$true)][string]$Parent,
      [switch]$Recovery)
$ErrorActionPreference = 'Stop'
if (Test-Path -LiteralPath $Parent) { throw "Verification folder already exists" }
$env:LOL_PROBE = Join-Path $Parent 'profile'
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
$assembly = [Reflection.Assembly]::LoadFrom((Resolve-Path -LiteralPath $Exe).Path)
$prepare = $assembly.GetType('StandaloneBundle',$true).GetMethod('Prepare',[Reflection.BindingFlags]'Static, NonPublic')
$parameter = [object[]]@($assembly, $null)
$parameter[1] = [string[]]@([IO.Path]::GetFullPath($Parent))
$clock = [Diagnostics.Stopwatch]::StartNew()
$root = $prepare.Invoke($null,$parameter)
$cold = $clock.Elapsed.TotalMilliseconds
$clock.Restart()
$warmRoot = $prepare.Invoke($null,$parameter)
$warm = $clock.Elapsed.TotalMilliseconds
if ($root -cne $warmRoot -or [IO.Path]::GetDirectoryName($root) -cne $parameter[1][0]) {throw 'Unexpected cache path'}
if ($Recovery) {
    # Only the marker from this fresh test is touched. Never modify installed files.
    [IO.File]::WriteAllText((Join-Path $root '.complete'),'incomplete-test')
    $recovered = $prepare.Invoke($null,$parameter)
    if ($root -cne $recovered -or [IO.File]::ReadAllText((Join-Path $root '.complete')).Length -ne 64) {
        throw 'Failed to recover a partial first run'
    }
}
[ordered]@{coldPrepareMs=[math]::Round($cold,2); cachedPrepareMs=[math]::Round($warm,2);
           directory=[IO.Path]::GetFileName($root); recovered=$Recovery.IsPresent} | ConvertTo-Json -Compress
