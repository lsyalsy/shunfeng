@echo off
chcp 65001 >nul
cd /d "%~dp0code"
set PYTHONIOENCODING=utf-8

echo ==============================================
echo   SFCUP 1.3 AGV - portable package
echo ==============================================
echo.
echo [1/2] self-check (expect makespan = 22 s)
python agv_sim.py
echo.
echo [2/2] sample run: 500 tasks / 300 AGVs
python run_real.py --case 3000 --agv 300 --limit 500
echo.
echo Done. Full case:  python run_real.py --case 3000 --agv 300
pause