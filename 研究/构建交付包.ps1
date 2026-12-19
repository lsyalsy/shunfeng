# 从最终冻结结果生成干净交付包与 ZIP
#
#   .\构建交付包.ps1            # 生成 交付包/ 和 顺丰杯_赛题1.3_交付包.zip
#   .\构建交付包.ps1 -NoZip     # 只生成目录
#
# 只复制 最终选型.json 中的五套 plan/paths，不混入实验输出。
# 不随包分发内部 verifier、批量实验工具、研究结论和任意 N 主表。

param([switch]$NoZip, [switch]$HistoricalRelease)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.IO.Compression.FileSystem
$root = Split-Path -Parent $PSScriptRoot
$res = $PSScriptRoot
$pkg = Join-Path $root "交付包"
$zip = Join-Path $root "顺丰杯_赛题1.3_交付包.zip"
$version = "v1.3.0-official"
$backupDir = Join-Path $root "OLD"
$buildId = [guid]::NewGuid().ToString("N").Substring(0, 8)
$work = Join-Path $root ".package-tmp\$buildId"
$stage = Join-Path $work "package"
$newZip = Join-Path $work "release.zip"

Write-Host "== 1/6 读取最终选型 =="
$selectionPath = Join-Path $res "code\output\最终选型.json"
if (-not (Test-Path $selectionPath)) { throw "缺少 $selectionPath，请先运行 gen_delivery_tables.py --final" }
$selection = (Get-Content $selectionPath -Raw -Encoding UTF8 | ConvertFrom-Json).selection
if ($selection.Count -ne 5) { throw "最终选型必须恰好 5 套，实际 $($selection.Count)" }

# 版本闸门必须在任何删除/覆盖之前执行：只有正式 tag 对应的干净 HEAD
# 才能生成名为 v1.3.0-official 的交付包，研究分支不得覆盖正式 ZIP。
$gitCommit = [string](& git -C $root rev-parse HEAD)
if ($LASTEXITCODE -ne 0) { throw "无法读取 Git HEAD，禁止构建正式包" }
$gitCommit = $gitCommit.Trim()
$tagCommit = [string](& git -C $root rev-list -n 1 $version)
if ($LASTEXITCODE -ne 0 -or $tagCommit.Trim() -ne $gitCommit) {
    throw "HEAD=$gitCommit 不是 $version 指向的提交，禁止生成正式包；请在正式 tag 上构建"
}
$gitDescribe = [string](& git -C $root describe --tags --always --dirty)
$gitDescribe = $gitDescribe.Trim()
$gitStatus = (@(& git -C $root status --porcelain) -join "`n").Trim()
if ($gitStatus) {
    throw "工作区存在未提交改动，不能构建正式包：`n$gitStatus`n请先提交并在最终提交上重建。"
}
if ($gitDescribe -match "dirty") { throw "Git 版本仍为 dirty：$gitDescribe" }

# 复制前核对冻结记录中的原始轨迹哈希。不能先复制本地 CSV、再根据复制后
# 的文件重算 SHA256SUMS，否则被替换的忽略轨迹也能得到“自洽”的新清单。
$freezeCsv = Join-Path $res "最终冻结\冻结记录.csv"
if (-not (Test-Path $freezeCsv)) { throw "缺少冻结记录：$freezeCsv" }
$freezeRows = Import-Csv $freezeCsv
foreach ($item in $selection) {
    $tag = [string]$item.tag
    if ($tag -notmatch '^(?<case>M\d+_\d+)_(?<n>\d+)agv_final$') {
        throw "最终选型标签无法解析：$tag"
    }
    $caseId = $Matches.case
    $n = [int]$Matches.n
    $record = @($freezeRows | Where-Object {
        $_.case -eq $caseId -and [int]$_.N -eq $n -and $_.status -eq 'pass'
    })
    if ($record.Count -ne 1) {
        throw "冻结记录中 $caseId N=$n 的 pass 行应为 1，实际 $($record.Count)"
    }
    foreach ($kind in @("plan", "paths")) {
        $src = Join-Path $res "code\output\${kind}_${tag}.csv"
        if (-not (Test-Path $src)) { throw "缺少冻结轨迹：$src" }
        $expected = [string]$record[0]."${kind}_sha256"
        if ([string]::IsNullOrWhiteSpace($expected)) {
            throw "冻结记录缺少 ${kind}_sha256：$caseId N=$n"
        }
        $actual = (Get-FileHash $src -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actual -ne $expected.Trim().ToLowerInvariant()) {
            throw "$caseId N=$n 的 $kind 与冻结记录不一致，禁止重建正式包"
        }
    }
}
$pythonExe = "D:\SoftWare\Anaconda\anaconda\envs\Shunfeng_env\python.exe"
if (-not (Test-Path $pythonExe)) { $pythonExe = "python" }
$checkArgs = @((Join-Path $res "分析脚本\check_release.py"), "--skip-zip")
if ($HistoricalRelease) { $checkArgs += "--historical-release" }
& $pythonExe @checkArgs
if ($LASTEXITCODE -ne 0) {
    if ($HistoricalRelease) {
        throw "历史产物一致性检查失败，禁止重建 v1.3.0 包"
    }
    throw "新发布验收失败；如仅复核历史 v1.3.0，请显式使用 -HistoricalRelease"
}
if (-not $HistoricalRelease) {
    foreach ($item in $selection) {
        $metricPath = Join-Path $res "最终冻结\metrics_$($item.tag).json"
        if (-not (Test-Path $metricPath)) { throw "缺少最终 metrics：$metricPath" }
        $metric = Get-Content $metricPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($metric.verification_state -ne "passed" -or $metric.energy_checked -ne $true) {
            throw "$($item.tag) 缺少独立校验或能量核验，禁止作为新发布"
        }
        if ($metric.charge_compliance -ne "passed") {
            throw "$($item.tag) 缺少 charge_compliance=passed，禁止作为新发布"
        }
        foreach ($field in @("step_max_ms", "attempt_max_ms")) {
            $value = $metric.$field
            if ($null -eq $value -or [double]$value -gt 100) {
                throw "$($item.tag) 的 $field 缺失或超过内部加严 100ms，禁止作为新发布"
            }
        }
    }
} else {
    Write-Host "历史模式：仅复核 v1.3.0 原冻结产物，不代表全项官方验收。"
}

Write-Host "== 2/6 在临时目录构建，不触碰旧交付包 =="
New-Item -ItemType Directory -Path $stage -Force | Out-Null

Write-Host "== 3/6 复制代码与官方数据 =="
$codeDst = Join-Path $stage "code"
New-Item -ItemType Directory -Path $codeDst | Out-Null
foreach ($f in @("core.py", "data_io.py", "fast_kernels.py", "planner.py", "acceptance.py",
                 "charging.py", "requirements.txt", "run_real.py", "selftest.py")) {
    Copy-Item (Join-Path $res "code\$f") $codeDst -Force
}
Copy-Item (Join-Path $res "data") (Join-Path $stage "data") -Recurse -Force

$outDst = Join-Path $codeDst "output"
New-Item -ItemType Directory -Path $outDst | Out-Null
foreach ($item in $selection) {
    $tag = $item.tag
    foreach ($kind in @("plan", "paths")) {
        $src = Join-Path $res "code\output\${kind}_${tag}.csv"
        if (-not (Test-Path $src)) { throw "缺少冻结轨迹：$src" }
        # 包内使用不带 final 的标准标签，便于复跑和校验方识别。
        $stdTag = "$($item.case)_$($item.N)agv"
        Copy-Item $src (Join-Path $outDst "${kind}_${stdTag}.csv") -Force
    }
}
foreach ($f in @("结果摘要.csv", "成本对比.csv", "性能与内存.csv",
                 "电量核验.csv")) {
    $src = Join-Path $res "code\output\$f"
    if (Test-Path $src) { Copy-Item $src $outDst -Force }
}
# 研究区 SHA256SUMS 使用 _final 源文件名；包内轨迹是标准标签，必须逐行映射后
# 重新计算，保证清单中的相对文件名与包内文件一一对应。
$hashSrc = Join-Path $res "code\output\SHA256SUMS.csv"
if (Test-Path $hashSrc) {
    $mapped = foreach ($h in (Import-Csv $hashSrc)) {
        $stdFile = $h.文件 -replace '_final\.csv$', '.csv'
        $physical = Join-Path $outDst $stdFile
        if (-not (Test-Path $physical)) { throw "哈希清单找不到包内文件：$stdFile" }
        [pscustomobject]@{
            算例 = $h.算例
            类型 = $h.类型
            文件 = $stdFile
            SHA256 = (Get-FileHash $physical -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    }
    $mapped | Export-Csv (Join-Path $outDst "SHA256SUMS.csv") `
        -NoTypeInformation -Encoding UTF8
}
$scan = Join-Path $res "code\output\官方档位扫描_official.csv"
if (Test-Path $scan) {
    Import-Csv $scan | Select-Object 算例,N,状态,失败项,window,b0,b1,bf,
        served,tasks,late,single,last,distance,cell_conf,edge_conf,errors,
        solve_s,step_max_ms,peak_mem_mb |
        Export-Csv (Join-Path $outDst "官方档位扫描摘要.csv") -NoTypeInformation -Encoding UTF8
}

Write-Host "== 4/6 复制文档与版本 =="
foreach ($f in @("readme.md", "使用说明.md", "赛题要求全景.md")) {
    Copy-Item (Join-Path $res "文档\$f") $stage -Force
}
Copy-Item (Join-Path $res "一键运行.bat") $stage -Force
Copy-Item (Join-Path $res "最终结果说明.md") (Join-Path $stage "结果说明.md") -Force
@"
version=$version
git_commit=$gitCommit
git_describe=$gitDescribe
data=研究/data/正式实验（官方原始数据，未修改）
fleet_policy=前 N 台、原始车型配比
official_n=100/200/300/400/500
"@ | Set-Content (Join-Path $stage "VERSION") -Encoding UTF8
Copy-Item (Join-Path $root "版本记录.md") (Join-Path $stage "版本记录.md") -Force

Write-Host "== 5/6 清理并核对文件 =="
Get-ChildItem $stage -Recurse -Directory |
    Where-Object { $_.Name -eq "__pycache__" } |
    ForEach-Object { Remove-Item $_.FullName -Recurse -Force }
$forbidden = @("verifier.py", "run_matrix.py", "test_verifier.py", "fleet_bench.py",
               "freeze_final.py", "debug.log", "task_trace")
foreach ($name in $forbidden) {
    $hit = Get-ChildItem $stage -Recurse -File -Filter $name -ErrorAction SilentlyContinue
    if ($hit) { throw "交付包不应包含 $name" }
}
$planCount = (Get-ChildItem $outDst -Filter "plan_*.csv").Count
$pathCount = (Get-ChildItem $outDst -Filter "paths_*.csv").Count
if ($planCount -ne 5 -or $pathCount -ne 5) { throw "结果文件数量异常 plan=$planCount paths=$pathCount" }

$size = [math]::Round((Get-ChildItem $stage -Recurse -File |
        Measure-Object Length -Sum).Sum / 1MB, 1)
$n = (Get-ChildItem $stage -Recurse -File | Measure-Object).Count
Write-Host "   交付包 $n 个文件，$size MB，5 套 plan/paths"

Write-Host "== 6/6 校验 ZIP 并原子替换正式产物 =="
if (-not $NoZip) {
    Compress-Archive -Path "$stage\*" -DestinationPath $newZip `
        -CompressionLevel Optimal -Force
    $archive = [System.IO.Compression.ZipFile]::OpenRead($newZip)
    try {
        # 完整 CRC 由 .NET 读取每个条目验证；任何损坏都会在打开流时抛出。
        foreach ($entry in $archive.Entries) {
            if ($entry.FullName.EndsWith('/')) { continue }
            $stream = $entry.Open()
            try { $stream.CopyTo([System.IO.Stream]::Null) } finally { $stream.Dispose() }
        }
    } finally {
        $archive.Dispose()
    }
}

New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$backupPkg = Join-Path $backupDir "交付包_before_$stamp`_$buildId"
$backupZip = Join-Path $backupDir "顺丰杯_赛题1.3_交付包_before_$stamp`_$buildId.zip"
$backupSha = Join-Path $backupDir "交付包SHA256_before_$stamp`_$buildId.txt"
$shaPath = Join-Path $root "交付包SHA256.txt"
$hadPkg = Test-Path $pkg
$hadZip = (-not $NoZip) -and (Test-Path $zip)
$hadSha = (-not $NoZip) -and (Test-Path $shaPath)
$replacedPkg = $false
$replacedZip = $false
$replacedSha = $false
$updateError = $null
try {
    if ($hadPkg) { Move-Item $pkg $backupPkg }
    if ($hadZip) { Move-Item $zip $backupZip }
    if ($hadSha) { Move-Item $shaPath $backupSha }
    Move-Item $stage $pkg
    $replacedPkg = $true
    if (-not $NoZip) {
        Move-Item $newZip $zip
        $replacedZip = $true
        $zsize = [math]::Round((Get-Item $zip).Length / 1MB, 2)
        $hash = (Get-FileHash $zip -Algorithm SHA256).Hash
        $line = "$version  $hash  $zsize MB  $gitCommit"
        Set-Content $shaPath $line -Encoding UTF8
        $replacedSha = $true
    }
} catch {
    $updateError = $_
    # 每一步独立尝试恢复，不能因前一步失败而跳过其余旧产物。
    if ($replacedPkg -and (Test-Path $pkg)) {
        try { Move-Item $pkg (Join-Path $work "failed-package") -Force } catch {}
    }
    if ($replacedZip -and (Test-Path $zip)) {
        try { Move-Item $zip $newZip -Force } catch {}
    }
    if ($replacedSha -and (Test-Path $shaPath)) {
        try { Remove-Item $shaPath -Force } catch {}
    }
    if ($hadPkg -and (Test-Path $backupPkg) -and -not (Test-Path $pkg)) {
        try { Move-Item $backupPkg $pkg } catch {}
    }
    if ($hadZip -and (Test-Path $backupZip) -and -not (Test-Path $zip)) {
        try { Move-Item $backupZip $zip } catch {}
    }
    if ($hadSha -and (Test-Path $backupSha) -and -not (Test-Path $shaPath)) {
        try { Move-Item $backupSha $shaPath } catch {}
    }
    throw "替换正式产物失败，已尝试恢复旧版；临时构建位于 $work：$updateError"
}
Remove-Item $work -Recurse -Force
if ($NoZip) {
    Write-Host "== 已更新交付目录并跳过 ZIP =="
} else {
    $zsize = [math]::Round((Get-Item $zip).Length / 1MB, 2)
    Write-Host "   $zip"
    Write-Host "   $zsize MB  SHA256 $hash"
}
Write-Host "== 完成 =="
