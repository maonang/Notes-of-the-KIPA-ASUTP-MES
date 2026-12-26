# Переносимый Python 3.14.6 и библиотеки программы

Папка `data/module/Python314` — изолированная копия интерпретатора Python и только тех
библиотек, которые нужны DjVuBook. Она не зависит от Python, установленного на
компьютере: `python.exe` определяет `sys.prefix` относительно собственного
расположения, а `Lib/site-packages` находится внутри этой же папки.

## Состав

- `python.exe`, `pythonw.exe`, `python3.dll`, `python314.dll`, VC Runtime DLL;
- `DLLs` — рабочие расширения стандартной библиотеки и Tcl/Tk без отладочных
  символов и тестовых модулей;
- `Lib` — стандартная библиотека (включая `tkinter`), без `site-packages`
  исходного компьютера, тестов и инструментов разработки;
- `tcl` — данные Tcl/Tk для окна CustomTkinter;
- `Lib/site-packages` — ровно зависимости программы:
  - Pillow 12.0.0;
  - NumPy 2.3.4 и входящие в поставку `numpy.libs`;
  - CustomTkinter 5.2.2;
  - darkdetect 0.8.0;
  - packaging 25.0.
- `LICENSE.txt` — лицензия Python Software Foundation.

Исходник: установленный Python 3.14.6 (Windows x64). Пакеты взяты из его
`site-packages` без загрузки из сети. Тесты NumPy, кэши `__pycache__`, pip и
посторонние библиотеки не копировались. Точные версии зафиксированы в
`requirements-lock.txt` в корне проекта.

## Запуск

Из PyCharm: **Settings → Project → Python Interpreter → Add Existing →**
выбрать `data\module\Python314\python.exe` (не системный Python). После этого
`main.py` запускается штатно, пакеты подхватываются из изолированной папки.

Без PyCharm из корня проекта:

```bat
run_djvu_gui.cmd
```

Лаунчер обращается к `data\module\Python314\pythonw.exe` относительно своего
расположения. Системные Python, pip и установка модулей на новом компьютере
не требуются. Для переноса копируется весь проект вместе с папкой `data/module`.
