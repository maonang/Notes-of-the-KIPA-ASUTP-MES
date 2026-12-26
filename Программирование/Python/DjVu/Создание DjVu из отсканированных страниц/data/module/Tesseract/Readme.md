# Встроенный Tesseract 5.5.0 (Windows x64)

Папка содержит автономный OCR-комплект, необходимый программе `make_djvu` при
флаге `--ocr`. Расположена относительно корня проекта: `data/module/Tesseract`.

## Состав

- `tesseract.exe` — OCR-движок версии 5.5.0 (Leptonica 1.85.0);
- 34 DLL из установленного дистрибутива Tesseract: `libtesseract-5.dll`,
  `libleptonica-6.dll`, `libarchive-13.dll`, `libcrypto-3-x64.dll`,
  `libcurl-4.dll`, `libiconv-2.dll`, `libintl-8.dll`, `libstdc++-6.dll`,
  `libwinpthread-1.dll`, графические/архивные библиотеки и их зависимости —
  весь транзитивный набор импортов `tesseract.exe`;
- `tessdata/eng.traineddata`, `tessdata/rus.traineddata` — компактные
  LSTM-модели tessdata_fast (английская и русская), используются по умолчанию;
- `tessdata/configs`, `tessdata/tessconfigs` — штатные конфигурации Tesseract;
- `tessdata_best/eng.traineddata`, `tessdata_best/rus.traineddata` — более
  тяжёлые полноразмерные модели tessdata_best, необязательный режим;
- `LICENSE`, `AUTHORS`, `README_TESSERACT.md`, папка `doc` — лицензия
  (Apache License 2.0) и документация upstream.

Исходники: установленный Tesseract-OCR 5.5.0 в
`C:\Program Files\Tesseract-OCR`; языковые модели проектов
`tesseract-ocr/tessdata_fast` и `tesseract-ocr/tessdata_best`.

## Как используется

`data/ocr.py` находит только встроенный `data/module/Tesseract/tesseract.exe`
и модели `data/module/Tesseract/tessdata` относительно расположения модуля. PATH,
переменные окружения и каталоги `Program Files` по умолчанию не опрашиваются.

Если путь проекта содержит кириллицу (как этот), Tesseract не принимает его в
`--tessdata-dir`. Модуль автоматически копирует два нужных `.traineddata` в
ASCII-кэш `%LOCALAPPDATA%\DjVuBook\tessdata` (или `tessdata_best` при явном
выборе лучших моделей) и передаёт Tesseract уже этот путь. Модели при этом
остаются частью комплекта; копирование нужно только из-за ограничения Windows.

Явные override для отладки: `--tesseract путь` и `--tessdata-dir путь`.
Для тяжёлых моделей: `--tessdata-dir "data\module\Tesseract\tessdata_best"`.

DLL Microsoft Visual C++ UCRT/VC Runtime входят в стандартную поставку
Windows 10/11 и отдельно не копировались — как и в исходном установленном
Tesseract. Qt, документация IDE и тренировочные утилиты в комплект не входят.
