@echo off
chcp 65001 >nul
cd /d "%~dp0code"
set PYTHONIOENCODING=utf-8

echo ==============================================
echo   SFCUP 1.3 AGV - portable package
echo ==============================================
echo.
echo [1/2] self-check (12x8 tiny map, expect "自检通过")
python selftest.py
echo.
echo [2/2] full case: M10_3000 / 300 AGV
python run_real.py --case 3000 --agv 300
echo.
echo Done. Other cases:
echo   python run_real.py --case 4500 --agv 400
echo   python run_real.py --case 6000 --agv 400
echo   python run_real.py --map M05 --case 4500 --agv 400
echo   python run_real.py --map M20 --case 4500 --agv 400
echo   python run_matrix.py
pause
