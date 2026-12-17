@echo off
echo Building Vrok.exe ...
pip install -r requirements.txt
pyinstaller --onefile --noconsole --name Vrok --collect-all customtkinter vrok.py
echo.
echo Done! Your app is in the "dist" folder: dist\Vrok.exe
pause
