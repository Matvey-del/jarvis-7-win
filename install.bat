@echo off
chcp 65001 >nul
title JARVIS - установка
echo Установка зависимостей JARVIS...
python --version
if errorlevel 1 (
  echo Python не найден. Установите Python 3.8.10 x64 и добавьте его в PATH.
  pause
  exit /b 1
)
python -m pip install --upgrade "pip<25"
python -m pip install -r requirements.txt
echo.
echo Готово. Теперь скачайте русскую модель Vosk и распакуйте её содержимое в папку model.
pause
