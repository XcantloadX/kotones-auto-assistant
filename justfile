set dotenv-load
set windows-shell := ["powershell", "-c"]
set shell := ["pwsh", "-c"]

shebang_pwsh := if os() == 'windows' {
  'powershell.exe'
} else {
  '/usr/bin/env pwsh'
}
shebang_python := if os() == 'windows' {
  'python.exe'
} else {
  '/usr/bin/env python'
}

default:
    @just --list

resource:
    python tools/make_resources.py

devtool:
    kbot devtools

# Sync dependencies with uv and generate resources
setup:
    uv sync --extra dev
    python tools/make_resources.py

generate-metadata:
    #!{{shebang_python}}
    # 更新日志
    from pathlib import Path
    with open("docs/CHANGELOG.md", "r", encoding="utf-8") as f:
        content = f.read()
    metadata_path = Path("kaa/metadata.py")
    metadata_path.parent.mkdir(parents=True, exist_ok=True)
    with open(metadata_path, "w", encoding="utf-8") as f:
        f.write(f'CHANGELOG = """\n{content}\n"""')

# Build KAA wheel
@wheel: generate-metadata
    python tools/make_resources.py -p # Make R.py in production mode

    Write-Host "Removing old build files..."
    if (Test-Path dist) { Remove-Item -Recurse -Force dist }
    if (Test-Path build) { Remove-Item -Recurse -Force build }
    Write-Host "Building KAA wheel..."
    @uv build --wheel

    python tools/make_resources.py # Make R.py in development mode

# Upload to PyPI
publish:
    # if (git diff-index --quiet HEAD) { } else { Write-Host "Error: Commit all changes before publishing"; exit 1 }
    @Write-Host "Uploading to PyPI..."
    uv publish --token $env:PYPI_TOKEN

# Upload to PyPI-Test
publish-test: wheel
    @Write-Host "Uploading to PyPI-Test..."
    uv publish --publish-url https://test.pypi.org/legacy/ --token $env:PYPI_TEST_TOKEN

# 
launcher:
    #!{{shebang_pwsh}}
    echo "Building launcher..."
    # 构建 Python
    cd bootstrap
    python -m zipapp kaa-bootstrap
    Move-Item kaa-bootstrap.pyz ../dist/bootstrap.pyz -Force
    
    # 构建 C++
    $msbuild = &"${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe" -latest -prerelease -products * -requires Microsoft.Component.MSBuild -find MSBuild\**\Bin\MSBuild.exe
    if ($msbuild) {
        & $msbuild kaa-wrapper/kaa-wrapper.sln /p:Configuration=Release
        Move-Item kaa-wrapper/x64/Release/kaa-wrapper.exe ../dist/kaa.exe -Force
    } else {
        Write-Host "MSBuild not found. Please install Visual Studio or build kaa-wrapper manually."
    }

# Build kaa wheel and launcher
build: wheel launcher
