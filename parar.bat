@echo off
rem Agente de RM - desliga o banco de dados
cd /d "%~dp0"
docker compose stop
echo Banco desligado. Feche tambem as janelas da API e do frontend, se estiverem abertas.
pause
