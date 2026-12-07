# 从研究目录生成交付包与 zip
#
# 用法：
#   .\构建交付包.ps1            # 生成 交付包/ 和 顺丰杯_赛题1.3_交付包.zip
#   .\构建交付包.ps1 -NoZip     # 只生成 交付包/，不打包
#
# 交付包只放交付必需的内容：求解源码、官方数据、结果文件、三份文档、一键运行.bat。
# 不随包分发：独立校验器（属于校验方职责）、批量与出图工具、算法设计说明、
# 任何标注“已校验/达标/优于参照”的结论性材料。

param([switch]$NoZip)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot          # 顺丰杯/
$res = $PSScriptRoot                              # 研究/
$pkg = Join-Path $root "交付包"
$zip = Join-Path $root "顺丰杯_赛题1.3_交付包.zip"

Write-Host "== 1/5 清空旧交付包 =="
if (Test-Path $pkg) { Remove-Item $pkg -Recurse -Force }
New-Item -ItemType Directory -Path $pkg | Out-Null

Write-Host "== 2/5 复制代码与数据 =="
Copy-Item (Join-Path $res "code") (Join-Path $pkg "code") -Recurse -Force
Copy-Item (Join-Path $res "data") (Join-Path $pkg "data") -Recurse -Force

Write-Host "== 3/5 剔除不随包分发的内容 =="
$drop = @(
    "code\verifier.py",        # 独立校验器由校验方自行实现
    "code\run_matrix.py",      # 批量实验工具
    "code\plotting.py",        # 出图工具
    "code\export_view.py",     # 回放页生成
    "code\output\实验矩阵.csv"   # 含校验结论与参照对比
)
foreach ($f in $drop) {
    $p = Join-Path $pkg $f
    if (Test-Path $p) { Remove-Item $p -Force; Write-Host "   移除 $f" }
}
$outDir = Join-Path $pkg "code\output"
if (Test-Path $outDir) {
    foreach ($pat in @("metrics_*.json", "fig_*.png", "viewer_*.html")) {
        Get-ChildItem $outDir -Filter $pat -File -ErrorAction SilentlyContinue |
            ForEach-Object { Remove-Item $_.FullName -Force; Write-Host "   移除 output\$($_.Name)" }
    }
}

Write-Host "== 4/5 复制文档 =="
foreach ($f in @("readme.md", "使用说明.md", "赛题要求全景.md")) {
    Copy-Item (Join-Path (Join-Path $res "文档") $f) $pkg -Force
}
Copy-Item (Join-Path $res "一键运行.bat") $pkg -Force

# 交付包里不留 Python 缓存
Get-ChildItem $pkg -Recurse -Directory |
    Where-Object { $_.Name -eq "__pycache__" } |
    ForEach-Object { Remove-Item $_.FullName -Recurse -Force }

$size = [math]::Round((Get-ChildItem $pkg -Recurse -File |
        Measure-Object Length -Sum).Sum / 1MB, 1)
$n = (Get-ChildItem $pkg -Recurse -File | Measure-Object).Count
Write-Host "   交付包 $n 个文件，$size MB"

if ($NoZip) {
    Write-Host "== 已跳过打包（-NoZip）=="
    exit 0
}

Write-Host "== 5/5 打包 =="
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path "$pkg\*" -DestinationPath $zip -CompressionLevel Optimal -Force

$zsize = [math]::Round((Get-Item $zip).Length / 1MB, 2)
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash
Write-Host "   $zip"
Write-Host "   $zsize MB  SHA256 $hash"
Write-Host "== 完成 =="
