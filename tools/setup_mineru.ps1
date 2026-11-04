# 安装 MinerU 到独立环境 venv-mineru（PDF 公式/版面解析引擎）
#
# 为什么独立：MinerU 在 Windows 上只支持 Python 3.10-3.12（依赖 ray），
# 主 .venv 是 3.13，装不进去。这里用 uv 单独建一个 3.11 环境，
# 桌宠会自动在 <项目根>/venv-mineru/Scripts/mineru.exe 找到它。
#
# 用法（项目根目录）：
#   powershell -ExecutionPolicy Bypass -File tools\setup_mineru.ps1
#   powershell -ExecutionPolicy Bypass -File tools\setup_mineru.ps1 -Gpu   # 装 CUDA 版 torch，快很多
#
# 首次转换会从 modelscope 下载模型（约 1-2GB），之后不再下载。
param(
    [switch]$Gpu,
    [string]$Python = "3.11"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Venv = Join-Path $Root "venv-mineru"
$Py = Join-Path (Join-Path $Venv "Scripts") "python.exe"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "缺少 uv，先安装：" -ForegroundColor Yellow
    Write-Host "  https://docs.astral.sh/uv/getting-started/installation/"
    exit 1
}

if (-not (Test-Path $Py)) {
    Write-Host "创建 $Venv (Python $Python)..."
    uv venv $Venv --python $Python
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

Write-Host "安装 mineru[core]..."
$env:UV_HTTP_TIMEOUT = "600"
uv pip install --python $Py -U "mineru[core]"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if ($Gpu) {
    Write-Host "安装 CUDA 版 torch（cu128）..."
    uv pip install --python $Py -U torch torchvision --index-url https://download.pytorch.org/whl/cu128
    if ($LASTEXITCODE -ne 0) {
        Write-Host "CUDA 版 torch 安装失败，MinerU 仍可用 CPU 跑，只是慢。" -ForegroundColor Yellow
    }
}

$Exe = Join-Path (Join-Path $Venv "Scripts") "mineru.exe"
if (Test-Path $Exe) {
    Write-Host ""
    Write-Host "完成：$Exe" -ForegroundColor Green
    Write-Host "桌宠导入 PDF 时会自动使用它（app-config.json 的 study.pdfEngine 保持 auto 即可）。"
    Write-Host "首次转换会下载模型，耐心等几分钟。"
} else {
    Write-Host "没找到 mineru.exe，安装可能失败了。" -ForegroundColor Red
    exit 1
}
