# 从研究目录生成交付包与 zip
#
# 用法：
#   .\构建交付包.ps1            # 生成 交付包/ 和 顺丰杯_赛题1.3_交付包.zip
#   .\构建交付包.ps1 -NoZip     # 只生成 交付包/，不打包
#
# 交付包只放交付必需的内容：源码、数据、四份文档、一键运行.bat。
# 研究过程产物（分析脚本、队友备份、官方材料、效果说明）留在研究目录。

param([switch]$NoZip)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot          # 顺丰杯/
$res = $PSScriptRoot                              # 研究/
$pkg = Join-Path $root "交付包"
$zip = Join-Path $root "顺丰杯_赛题1.3_交付包.zip"

Write-Host "== 1/4 清空旧交付包 =="
if (Test-Path $pkg) { Remove-Item $pkg -Recurse -Force }
New-Item -ItemType Directory -Path $pkg | Out-Null

Write-Host "== 2/4 复制代码与数据 =="
Copy-Item (Join-Path $res "code") (Join-Path $pkg "code") -Recurse -Force
Copy-Item (Join-Path $res "data") (Join-Path $pkg "data") -Recurse -Force

Write-Host "== 3/4 复制文档 =="
foreach ($f in @("readme.md", "使用说明.md", "赛题要求全景.md", "需求分析与算法设计.md")) {
    Copy-Item (Join-Path (Join-Path $res "文档") $f) $pkg -Force
}
Copy-Item (Join-Path $res "一键运行.bat") $pkg -Force

# 交付包里不留 Python 缓存
Get-ChildItem $pkg -Recurse -Directory |
    Where-Object { $_.Name -eq "__pycache__" } |
    ForEach-Object { Remove-Item $_.FullName -Recurse -Force }

$size = [math]::Round((Get-ChildItem $pkg -Recurse -File |
        Measure-Object Length -Sum).Sum / 1MB, 1)
Write-Host "   交付包体积 $size MB"

if ($NoZip) {
    Write-Host "== 已跳过打包（-NoZip）=="
    exit 0
}

Write-Host "== 4/4 打包 =="
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path "$pkg\*" -DestinationPath $zip -CompressionLevel Optimal -Force

$zsize = [math]::Round((Get-Item $zip).Length / 1MB, 2)
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash
Write-Host "   $zip"
Write-Host "   $zsize MB  SHA256 $hash"
Write-Host "== 完成 =="
