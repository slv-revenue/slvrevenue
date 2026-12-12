# Agente de RM - inicia o sistema no Windows.
# Primeira vez: prepara banco, backend, usuario de supervisao e dados demo.
# Proximas vezes: so liga o banco, a API e o frontend.
# Uso: de dois cliques em iniciar.bat (ou rode: powershell -ExecutionPolicy Bypass -File iniciar.ps1)

# "Continue": verificamos $LASTEXITCODE manualmente; "Stop" no PowerShell 5.1 transforma
# qualquer aviso de programa externo (stderr) em erro fatal antes das mensagens amigaveis.
$ErrorActionPreference = "Continue"
$env:PYTHONIOENCODING = "utf-8"
$raiz = $PSScriptRoot
$backend = Join-Path $raiz "backend"
$frontend = Join-Path $raiz "frontend"
$pyVenv = Join-Path $backend ".venv\Scripts\python.exe"
$marcaSetup = Join-Path $backend ".setup-ok"
$arquivoTokens = Join-Path $raiz "tokens-locais.txt"

function Passo($texto) { Write-Host ""; Write-Host "==> $texto" -ForegroundColor Cyan }
function Falha($texto) {
    Write-Host ""; Write-Host "ERRO: $texto" -ForegroundColor Red
    Read-Host "Pressione Enter para fechar"; exit 1
}
function Existe($cmd) { return [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }

# ---------------------------------------------------------------- pre-requisitos
Passo "Verificando programas necessarios"
if (-not (Existe "docker")) { Falha "Docker nao encontrado. Instale o Docker Desktop: https://docker.com" }
if (-not (Existe "node"))   { Falha "Node.js nao encontrado. Instale a versao LTS: https://nodejs.org" }
if (-not (Existe "npm"))    { Falha "npm nao encontrado. Reinstale o Node.js: https://nodejs.org" }

$python = $null
foreach ($cand in @(@("py", "-3"), @("python"))) {
    if (Existe $cand[0]) {
        $args0 = @()
        if ($cand.Length -gt 1) { $args0 = $cand[1..($cand.Length - 1)] }
        $versao = & $cand[0] @args0 -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $versao) {
            $maior, $menor = $versao.Trim().Split(".")
            if ([int]$maior -eq 3 -and [int]$menor -ge 12) { $python = $cand; break }
        }
    }
}
if (-not $python -and -not (Test-Path $pyVenv)) {
    Falha "Python 3.12 ou mais recente nao encontrado. Instale em https://python.org e marque 'Add Python to PATH'."
}

docker info *> $null
if ($LASTEXITCODE -ne 0) { Falha "O Docker Desktop nao esta rodando. Abra o Docker Desktop, espere ele iniciar e tente de novo." }

# ---------------------------------------------------------------- banco
Passo "Ligando o banco de dados (Docker)"
Set-Location $raiz
docker compose up -d db
if ($LASTEXITCODE -ne 0) {
    Falha "Nao foi possivel subir o banco. Se a mensagem fala da porta 5432, ja existe um PostgreSQL instalado neste computador: pare o servico dele (services.msc) e tente de novo."
}
Write-Host "Aguardando o banco ficar pronto..."
$pronto = $false
for ($i = 0; $i -lt 60; $i++) {
    docker compose exec -T db pg_isready -U postgres *> $null
    if ($LASTEXITCODE -eq 0) { $pronto = $true; break }
    Start-Sleep -Seconds 1
}
if (-not $pronto) { Falha "O banco nao respondeu em 60 segundos. Veja os logs com: docker compose logs db" }

# ---------------------------------------------------------------- primeira vez
if (-not (Test-Path $marcaSetup)) {
    Passo "Primeira execucao: preparando o backend (leva alguns minutos)"
    Set-Location $backend
    if (-not (Test-Path $pyVenv)) {
        $args0 = @()
        if ($python.Length -gt 1) { $args0 = $python[1..($python.Length - 1)] }
        & $python[0] @args0 -m venv .venv
        if ($LASTEXITCODE -ne 0) { Falha "Nao foi possivel criar o ambiente Python (.venv)." }
    }
    & $pyVenv -m pip install --upgrade pip --quiet
    & $pyVenv -m pip install -r requirements.txt --quiet
    if ($LASTEXITCODE -ne 0) { Falha "Falha ao instalar as dependencias do backend." }
    if (-not (Test-Path ".env")) { Copy-Item ".env.example" ".env" }

    Passo "Criando as tabelas do banco"
    & $pyVenv -m app.cli migrate
    if ($LASTEXITCODE -ne 0) { Falha "Falha ao criar as tabelas (migrate)." }

    Passo "Criando o seu usuario de supervisao"
    $email = Read-Host "Seu e-mail"
    $nome = Read-Host "Seu nome"
    $saidaBoot = & $pyVenv -m app.cli bootstrap $email $nome
    if ($LASTEXITCODE -ne 0) { Falha "Falha ao criar o usuario de supervisao." }
    $tokenSup = ($saidaBoot | Select-String -Pattern "^rm_").Line

    Passo "Criando o hotel demo com dados simulados de Brasilia (cerca de 20 segundos)"
    $saidaDemo = & $pyVenv -m app.cli demo
    if ($LASTEXITCODE -ne 0) { Falha "Falha ao criar os dados demo." }
    $tokenDono = (($saidaDemo | Select-String -Pattern "token_dono:").Line -replace ".*token_dono:\s*", "").Trim()

    @(
        "Tokens de acesso do Agente de RM (somente para este computador; nao compartilhe).",
        "",
        "Supervisor (ve todos os hoteis): $tokenSup",
        "Dono do hotel demo:              $tokenDono"
    ) | Set-Content -Path $arquivoTokens -Encoding UTF8
    New-Item -ItemType File -Path $marcaSetup -Force | Out-Null
    Write-Host "Tokens salvos em: $arquivoTokens" -ForegroundColor Green

    Passo "Baixando 1 ano de agenda do Congresso (Camara e Senado, gratuito; cerca de 1 minuto)"
    $desde = (Get-Date).AddDays(-365).ToString("yyyy-MM-dd")
    & $pyVenv -m app.cli congresso --desde $desde
    if ($LASTEXITCODE -ne 0) { Write-Host "Aviso: nao foi possivel baixar a agenda agora; tentaremos na proxima abertura." -ForegroundColor Yellow }
} else {
    # ------------------------------------------------------------ toda abertura: atualiza
    Set-Location $backend
    Passo "Atualizando dependencias e banco (versao nova do sistema, se houver)"
    & $pyVenv -m pip install -r requirements.txt --quiet
    if ($LASTEXITCODE -ne 0) { Falha "Falha ao atualizar as dependencias do backend." }
    & $pyVenv -m app.cli migrate
    if ($LASTEXITCODE -ne 0) { Falha "Falha ao atualizar as tabelas (migrate)." }

    Passo "Atualizando a agenda do Congresso"
    & $pyVenv -m app.cli congresso
    if ($LASTEXITCODE -ne 0) { Write-Host "Aviso: nao foi possivel atualizar a agenda agora (sem internet?)." -ForegroundColor Yellow }
}

if (-not (Test-Path (Join-Path $frontend "node_modules"))) {
    Passo "Instalando as dependencias do frontend (primeira vez)"
    Set-Location $frontend
    npm install
    if ($LASTEXITCODE -ne 0) { Falha "Falha no npm install." }
}

# ---------------------------------------------------------------- liga tudo
Passo "Abrindo a API, o frontend e a rotina diaria em janelas separadas"
Start-Process powershell -ArgumentList @("-NoExit", "-ExecutionPolicy", "Bypass", "-Command",
    "`$host.UI.RawUI.WindowTitle = 'Agente de RM - API'; Set-Location '$backend'; & '$pyVenv' -m uvicorn app.main:app --reload")
Start-Process powershell -ArgumentList @("-NoExit", "-ExecutionPolicy", "Bypass", "-Command",
    "`$host.UI.RawUI.WindowTitle = 'Agente de RM - Frontend'; Set-Location '$frontend'; npm run dev")
# Fila de jobs: roda a rotina diaria (coleta de tarifas, normalizacao, Congresso) as 03:00
# ou, se o computador ligar depois disso, assim que esta janela abrir.
Start-Process powershell -ArgumentList @("-NoExit", "-ExecutionPolicy", "Bypass", "-Command",
    "`$host.UI.RawUI.WindowTitle = 'Agente de RM - Rotina'; Set-Location '$backend'; & '$pyVenv' -m app.jobs.worker")

Write-Host "Aguardando o sistema iniciar..."
for ($i = 0; $i -lt 60; $i++) {
    try { Invoke-WebRequest -Uri "http://127.0.0.1:5173" -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop | Out-Null; break } catch { Start-Sleep -Seconds 1 }
}
Start-Process "http://localhost:5173"

Write-Host ""
Write-Host "Pronto! O sistema abriu no navegador: http://localhost:5173" -ForegroundColor Green
if (Test-Path $arquivoTokens) { Write-Host "Entre com um dos tokens de: $arquivoTokens" }
Write-Host "Para desligar: feche as janelas 'Agente de RM - API', 'Agente de RM - Frontend' e 'Agente de RM - Rotina' e rode parar.bat."
Read-Host "Pressione Enter para fechar esta janela"
